"""Invoices copied to QuickBooks: once each, whatever goes wrong, and for one business only."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.auth.sealed import Sealer, decode_key, new_key
from app.integrations.mock.billing import MockBilling
from app.integrations.mock.books import MockBooks, PretendCompany
from app.integrations.ports import BooksError
from app.models import AuditEntry, QuickBooksConnection, QuickBooksInvoice
from app.services import plans, quickbooks
from app.services.quickbooks import Busy, QuickBooksAccess
from tests.browser import ORIGIN, Auth
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_calendars import tampered
from tests.test_documents import send

HOME = "integrations"
DOWN = BooksError("unavailable")


@pytest.fixture
def books(auth: Auth) -> MockBooks:
    made = MockBooks()
    access = QuickBooksAccess(made, Sealer(decode_key(new_key())))
    auth.app.state.resources.quickbooks = access
    auth.worker._quickbooks = access
    return made


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    yield shop
    await shop.http.aclose()


async def connect(shop: Shop, company: str | None = None) -> str:
    """Follows the pretend sign-in straight back. Returns where the browser lands."""
    url = (await send(shop, "POST", f"{HOME}/quickbooks/sign-in", 200))["url"]
    assert url.startswith(f"{ORIGIN}/api/v1/integrations/quickbooks/callback?")
    found = parse_qs(urlsplit(url).query)
    return await back(shop, **{k: v[0] for k, v in found.items()} | _company(company))


def _company(company: str | None) -> dict[str, str]:
    return {"realmId": company} if company else {}


async def back(shop: Shop, **query: str) -> str:
    response = await shop.http.get(f"{HOME}/quickbooks/callback", params=query)
    assert response.status_code == 303, response.text
    return response.headers["location"].removeprefix(f"{ORIGIN}/integrations?")


async def state(shop: Shop) -> dict[str, Any]:
    found: dict[str, Any] = (await shop.get(HOME))["quickbooks"]
    return found


async def customer(shop: Shop, name: str = "Avery Example", **more: Any) -> str:
    more = more or {"email": f"{uuid4().hex[:10]}@example.com", "phone": None}
    return str((await send(shop, "POST", "customers", 201, display_name=name, **more))["id"])


async def invoice(shop: Shop, *, issue: bool = True, tax: int = 0, **extra: Any) -> dict[str, Any]:
    body = {
        "kind": "invoice",
        "customer_id": extra.pop("customer_id", None) or await customer(shop),
        "lines": [
            {"description": "Window cleaning", "quantity": "1.5", "unit_price_cents": 3333},
            {"description": "Travel", "quantity": "1", "unit_price_cents": 1000},
        ],
        "tax_rate_bp": tax,
        **extra,
    }
    made: dict[str, Any] = await send(shop, "POST", "documents", 201, **body)
    if issue:
        await do_issue(shop, made)
    return made


async def do_issue(shop: Shop, made: dict[str, Any]) -> None:
    await send(shop, "POST", f"documents/{made['id']}/issue", 200, confirm_exceptions=True)


async def close(shop: Shop, made: dict[str, Any], outcome: str) -> None:
    await send(shop, "POST", f"documents/{made['id']}/close", 200, outcome=outcome)


async def work(auth: Auth) -> None:
    while await auth.worker.run_once():
        pass


async def job(auth: Auth, shop: Shop, made: dict[str, Any], *, last_try: bool = False) -> None:
    resources = auth.app.state.resources
    await quickbooks.send_invoice(
        resources.database,
        resources.quickbooks,
        UUID(shop.id),
        UUID(made["id"]),
        plans_on=resources.billing is not None,
        last_try=last_try,
    )


def company(books: MockBooks) -> PretendCompany:
    (only,) = books.companies.values()
    return only


async def row(auth: Auth, shop: Shop, made: dict[str, Any]) -> QuickBooksInvoice | None:
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        found: QuickBooksInvoice | None = await session.scalar(
            select(QuickBooksInvoice).where(QuickBooksInvoice.document_id == UUID(made["id"]))
        )
        return found


# Connecting


async def test_the_owner_connects_sees_it_and_disconnects(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    before = await state(shop)
    assert (before["mode"], before["connected"], before["included"]) == ("mock", False, True)
    assert await connect(shop) == "connected=quickbooks"
    found = await state(shop)
    assert found["connected"] and found["company_name"] == "Practice company (not real)"
    assert found["problem"] is None and found["last_sent_at"] is None
    refused(await shop.http.post(f"{HOME}/quickbooks/sign-in"), 409, "quickbooks_connected")

    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        stored = (await session.scalars(select(QuickBooksConnection))).one()
        assert stored.credentials and b"mock-" not in stored.credentials  # sealed
        actions = (await session.scalars(select(AuditEntry.action))).all()
    assert "quickbooks.connect" in actions

    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)
    assert not (await state(shop))["connected"]
    assert len(books.revoked) == 1  # ended at QuickBooks too
    refused(await shop.http.delete(f"{HOME}/quickbooks"), 404, "not_connected")


async def test_disconnecting_works_while_quickbooks_is_down(shop: Shop, books: MockBooks) -> None:
    await connect(shop)
    books.fails = DOWN
    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)
    assert not (await state(shop))["connected"]


async def test_only_an_owner_connects_and_only_owners_and_admins_look(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    database = auth.app.state.resources.database
    await set_membership(database, shop, role="admin")
    assert (await state(shop))["connected"]
    refused(await shop.http.post(f"{HOME}/quickbooks/sign-in"), 403, "not_allowed")
    refused(await shop.http.delete(f"{HOME}/quickbooks"), 403, "not_allowed")
    await set_membership(database, shop, role="member")
    refused(await shop.http.get(HOME), 403, "not_allowed")
    refused(await shop.http.post(f"{HOME}/quickbooks/send"), 403, "not_allowed")


async def test_a_sign_in_belongs_to_one_browser_person_and_business(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    url = (await send(shop, "POST", f"{HOME}/quickbooks/sign-in", 200))["url"]
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    cookie = shop.http.cookies["vea_quickbooks_sign_in"]
    expired = "quickbooks_error=sign_in_expired"

    other = await open_shop(auth)  # someone else, even with the cookie
    other.http.cookies.set("vea_quickbooks_sign_in", cookie)
    assert await back(other, **query) == expired
    await other.http.aclose()

    assert await back(shop, **query | {"state": tampered(query["state"])}) == expired
    shop.http.cookies.delete("vea_quickbooks_sign_in")
    assert await back(shop, **query) == expired  # another browser of theirs
    assert not (await state(shop))["connected"]


async def test_a_calendar_sign_in_cannot_be_used_for_quickbooks(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    from app.auth.sealed import SignInState

    me = await shop.get("auth/me")
    signed = SignInState.new("google", UUID(shop.id), UUID(me["id"]))
    text = auth.app.state.resources.quickbooks.sealer.sign_state(signed)
    shop.http.cookies.set("vea_quickbooks_sign_in", signed.nonce)
    found = await back(shop, state=text, code="mock", realmId="1")
    assert found == "quickbooks_error=sign_in_expired"


@pytest.mark.parametrize("bad", ["../1", "1?x=1", "", "1" * 31, "\u0661"])
async def test_the_company_must_be_a_plain_number(shop: Shop, books: MockBooks, bad: str) -> None:
    url = (await send(shop, "POST", f"{HOME}/quickbooks/sign-in", 200))["url"]
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()} | {"realmId": bad}
    assert await back(shop, **query) == "quickbooks_error=sign_in_expired"
    assert not (await state(shop))["connected"] and books.companies == {}


async def test_a_cancelled_or_failed_sign_in_says_so(shop: Shop, books: MockBooks) -> None:
    async def again(**change: str) -> str:
        url = (await send(shop, "POST", f"{HOME}/quickbooks/sign-in", 200))["url"]
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        return await back(shop, **query | change)

    assert await again(code="", error="access_denied") == "quickbooks_error=sign_in_cancelled"
    assert await again(code="wrong") == "quickbooks_error=quickbooks_unavailable"
    books.fails = DOWN
    assert await again() == "quickbooks_error=quickbooks_unavailable"
    assert not (await state(shop))["connected"]


async def test_a_site_without_it_says_so(shop: Shop) -> None:
    assert (await state(shop))["mode"] == "off"
    refused(await shop.http.post(f"{HOME}/quickbooks/sign-in"), 409, "quickbooks_not_set_up")


# Sending


async def test_an_issued_invoice_goes_once_then_its_payment(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    early = await invoice(shop)  # issued before connecting: stays out
    await connect(shop)
    who = await customer(shop, "Avery Example", email="avery@example.com", phone="312 555 0123")
    made = await invoice(shop, issue=False, tax=825, customer_id=who)
    await work(auth)
    there = company(books)
    assert there.sent == {}  # a draft is nobody's business
    await do_issue(shop, made)
    assert (await state(shop))["waiting"] == 1
    await work(auth)
    ((there_id, sent),) = there.sent.items()
    assert sent.number == "INV-0002"
    assert [(x.description, x.unit_price_cents, x.total_cents) for x in sent.lines] == [
        ("Window cleaning", 3333, 5000),
        ("Travel", 1000, 1000),
    ]
    assert sent.tax_cents == 495 and there.invoices[there_id].total_cents == 6495
    assert there.customers == {
        "1": {"name": "Avery Example", "email": "avery@example.com", "phone": "+13125550123"}
    }
    found = await state(shop)
    assert (found["waiting"], found["failures"]) == (0, 0) and found["last_sent_at"]

    await close(shop, made, "paid")
    await work(auth)
    assert [(p["invoice"], p["cents"]) for p in there.payments] == [(there_id, 6495)]
    assert there.invoices[there_id].balance_cents == 0

    await close(shop, early, "paid")  # never sent, so neither is its payment
    await invoice(shop, customer_id=who)
    await work(auth)
    assert len(there.payments) == 1 and len(there.sent) == 2
    assert len(there.customers) == 1  # the same customer again


async def test_an_invoice_paid_by_card_is_paid_there(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    from app.services import billing
    from app.services.calls import CallerLine

    await connect(shop)
    made = await invoice(shop)
    await work(auth)
    line = CallerLine(auth.app.state.resources.database, UUID(shop.id))
    async with line.open("member") as access:
        document = (await billing.get_document(access, UUID(made["id"]), lock=True)).document
        await billing.paid_by_card(access, document)
    await work(auth)
    assert [p["cents"] for p in company(books).payments] == [6000]


async def test_a_quote_never_goes(auth: Auth, shop: Shop, books: MockBooks) -> None:
    await connect(shop)
    await invoice(shop, kind="quote")
    await work(auth)
    assert company(books).sent == {}


async def test_voiding_here_voids_there(auth: Auth, shop: Shop, books: MockBooks) -> None:
    await connect(shop)
    made = await invoice(shop)
    await work(auth)
    await close(shop, made, "void")
    await work(auth)
    assert len(company(books).voided) == 1
    await job(auth, shop, made)
    assert len(company(books).voided) == 1

    never = await invoice(shop)  # voided before it was sent: it needn't go at all
    await close(shop, never, "void")
    await work(auth)
    assert len(company(books).sent) == 1 and await row(auth, shop, never) is None


async def test_an_invoice_paid_there_is_not_voided(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    made = await invoice(shop)
    await work(auth)
    there = company(books)
    ((key, there_state),) = there.invoices.items()
    there.invoices[key] = replace(there_state, balance_cents=100)
    await close(shop, made, "void")
    await work(auth)
    assert there.voided == []
    assert [f["problem"] for f in (await state(shop))["failed"]] == ["paid_there"]


async def test_a_payment_already_recorded_there_is_not_doubled(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    whole, part = await invoice(shop), await invoice(shop)
    await work(auth)
    there = company(books)
    a, b = there.invoices
    there.invoices[a] = replace(there.invoices[a], balance_cents=0)
    there.invoices[b] = replace(there.invoices[b], balance_cents=2500)
    await close(shop, whole, "paid")
    await close(shop, part, "paid")
    await work(auth)
    assert [(p["invoice"], p["cents"]) for p in there.payments] == [(b, 2500)]
    assert (await state(shop))["failures"] == 0


@pytest.mark.parametrize("lost", ["customer", "invoice", "payment"])
async def test_a_lost_answer_adds_nothing_twice(
    auth: Auth, shop: Shop, books: MockBooks, lost: str
) -> None:
    await connect(shop)
    who = await customer(shop)
    if lost != "customer":
        await invoice(shop, customer_id=who)
        await work(auth)
    made = await invoice(shop, customer_id=who)
    if lost == "payment":
        await work(auth)
        await close(shop, made, "paid")
    books.lost_answer = True
    with pytest.raises(BooksError):
        await job(auth, shop, made)
    company(books).answers.clear()  # even if QuickBooks forgets the request itself
    if lost == "customer":
        company(books).customers.clear()  # the real one finds a customer by name
    await job(auth, shop, made)
    there = company(books)
    assert len(there.customers) == 1
    assert sorted(s.number for s in there.sent.values()) == sorted(
        {s.number for s in there.sent.values()}
    )
    assert len(there.payments) == (1 if lost == "payment" else 0)
    found = await row(auth, shop, made)
    assert found and found.status == "sent"


async def test_it_tries_again_and_in_the_end_says_so(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    made = await invoice(shop)
    books.fails = DOWN
    with pytest.raises(BooksError):
        await job(auth, shop, made)
    assert (await state(shop))["waiting"] == 1
    await job(auth, shop, made, last_try=True)
    found = await state(shop)
    assert [(f["number"], f["problem"]) for f in found["failed"]] == [("INV-0001", "unavailable")]
    books.fails = None
    assert (await send(shop, "POST", f"{HOME}/quickbooks/send", 202))["quickbooks"]["waiting"] == 1
    await work(auth)
    assert len(company(books).sent) == 1 and (await state(shop))["failures"] == 0


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"currency": "CAD"}, "currency"),
        ({"charges_sales_tax": False}, "sales_tax_off"),
    ],
)
async def test_an_invoice_that_would_be_wrong_there_is_not_added(
    auth: Auth, shop: Shop, books: MockBooks, change: dict[str, Any], problem: str
) -> None:
    await connect(shop)
    for name, value in change.items():
        setattr(company(books), name, value)
    await invoice(shop, tax=825)
    await work(auth)
    assert company(books).sent == {} and company(books).customers == {}
    assert [f["problem"] for f in (await state(shop))["failed"]] == [problem]


async def test_without_tax_the_tax_setting_does_not_matter(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    company(books).charges_sales_tax = False
    company(books).currency = None  # not said: nothing to compare
    await invoice(shop)
    await work(auth)
    assert len(company(books).sent) == 1


async def test_a_number_used_there_by_hand_is_left_alone(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    first = await invoice(shop)
    await work(auth)
    there = company(books)
    ((key, found),) = there.invoices.items()
    there.invoices[key] = replace(found, note="Typed in by hand")
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(
            update(QuickBooksInvoice).values(status="waiting", quickbooks_id=None)
        )
    await job(auth, shop, first)
    assert [f["problem"] for f in (await state(shop))["failed"]] == ["number_taken"]
    assert len(there.sent) == 1


async def test_another_total_there_is_pointed_out(
    auth: Auth, shop: Shop, books: MockBooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.integrations.mock.books import MockCompany

    real = MockCompany.add_invoice

    async def dearer(self: MockCompany, *args: Any, **more: Any) -> Any:
        return replace(await real(self, *args, **more), total_cents=9999)

    monkeypatch.setattr(MockCompany, "add_invoice", dearer)
    await connect(shop)
    await invoice(shop)
    await work(auth)
    assert [f["problem"] for f in (await state(shop))["failed"]] == ["total_differs"]
    await send(shop, "POST", f"{HOME}/quickbooks/send", 202)  # they put it right, and say so
    await work(auth)
    assert (await state(shop))["failures"] == 0 and len(company(books).sent) == 1


async def test_a_refusal_says_why_and_the_next_request_is_a_new_one(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    made = await invoice(shop)
    books.fails = BooksError("refused", "6240")
    await work(auth)
    failed = (await state(shop))["failed"]
    assert [(f["problem"], f["code"]) for f in failed] == [("name_taken", "6240")]
    books.fails = BooksError("refused", "2020")
    await send(shop, "POST", f"{HOME}/quickbooks/send", 202)
    await work(auth)
    assert [f["problem"] for f in (await state(shop))["failed"]] == ["refused"]
    books.fails = None
    await send(shop, "POST", f"{HOME}/quickbooks/send", 202)
    await work(auth)
    assert f"invoice-{UUID(made['id']).hex}-2" in company(books).answers
    assert max(map(len, company(books).answers)) <= 50  # all QuickBooks takes


# Signing in again, and other companies


async def test_a_refused_sign_in_waits_for_the_owner(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    first = await invoice(shop)
    books.fails = BooksError("signed_out")
    await work(auth)
    found = await state(shop)
    assert (found["connected"], found["problem"], found["waiting"]) == (True, "signed_out", 1)
    books.fails = None
    await job(auth, shop, first)
    second = await invoice(shop)  # meanwhile
    await work(auth)
    assert company(books).sent == {}  # nothing is tried until they connect again
    refused(await shop.http.post(f"{HOME}/quickbooks/send"), 409, "not_connected")
    await connect(shop)
    await work(auth)
    assert len(company(books).sent) == 2 and (await state(shop))["problem"] is None
    assert all([await row(auth, shop, first), await row(auth, shop, second)])


async def test_the_same_company_again_repeats_nothing_and_catches_up(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    made = await invoice(shop)
    await work(auth)
    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)
    await close(shop, made, "paid")
    missed = await invoice(shop)
    await work(auth)
    there = company(books)
    assert there.payments == [] and await row(auth, shop, missed) is None
    await connect(shop)
    await work(auth)
    assert len(there.sent) == 1 and len(there.payments) == 1


async def test_another_company_starts_afresh(auth: Auth, shop: Shop, books: MockBooks) -> None:
    await connect(shop, "111")
    who = await customer(shop)
    made = await invoice(shop, customer_id=who)
    await work(auth)
    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)
    await connect(shop, "222")
    await close(shop, made, "paid")  # known only to the first
    await invoice(shop, customer_id=who)
    await work(auth)
    first, second = books.companies["111"], books.companies["222"]
    assert (len(first.sent), len(first.payments)) == (1, 0)
    assert (len(second.sent), len(second.customers), len(second.payments)) == (1, 1, 0)


async def test_a_job_for_the_last_company_saves_nothing_in_the_next(
    auth: Auth, shop: Shop, books: MockBooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.integrations.mock.books import MockCompany

    await connect(shop, "111")
    made = await invoice(shop)
    real, reached, go = MockCompany.customer, asyncio.Event(), asyncio.Event()

    async def slow(self: MockCompany, **more: Any) -> str:
        reached.set()
        await go.wait()
        return await real(self, **more)

    monkeypatch.setattr(MockCompany, "customer", slow)
    running = asyncio.create_task(job(auth, shop, made))
    await asyncio.wait_for(reached.wait(), 5)
    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)
    await connect(shop, "222")
    database = auth.app.state.resources.database
    async with database.tenant_session(UUID(shop.id)) as session:
        signed_in = await session.scalar(select(QuickBooksConnection.credentials))
    go.set()
    with pytest.raises(Busy):
        await running
    monkeypatch.undo()
    async with database.tenant_session(UUID(shop.id)) as session:
        stored = (await session.scalars(select(QuickBooksConnection))).one()
        assert stored.company_id == "222" and stored.lease_until is None
        assert stored.credentials == signed_in


async def test_two_jobs_of_one_business_never_run_together(
    auth: Auth, shop: Shop, books: MockBooks
) -> None:
    await connect(shop)
    made = await invoice(shop)
    database = auth.app.state.resources.database

    async def lease(until: datetime) -> None:
        async with database.tenant_session(UUID(shop.id)) as session:
            await session.execute(update(QuickBooksConnection).values(lease_until=until))

    await lease(datetime.now(UTC) + timedelta(minutes=1))
    with pytest.raises(Busy):
        await job(auth, shop, made)
    await lease(datetime.now(UTC) - timedelta(seconds=1))  # that one died
    await job(auth, shop, made)
    assert len(company(books).sent) == 1


async def test_a_payment_during_the_job_is_not_lost(
    auth: Auth, shop: Shop, books: MockBooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.integrations.mock.books import MockCompany

    await connect(shop)
    made = await invoice(shop)
    real = MockCompany.add_invoice

    async def meanwhile(self: MockCompany, *args: Any, **more: Any) -> Any:
        await close(shop, made, "paid")
        return await real(self, *args, **more)

    monkeypatch.setattr(MockCompany, "add_invoice", meanwhile)
    await job(auth, shop, made)
    found = await row(auth, shop, made)
    assert found and found.status == "waiting"
    await work(auth)
    assert len(company(books).payments) == 1


# Whose, and which plans


async def test_businesses_do_not_mix(auth: Auth, shop: Shop, books: MockBooks) -> None:
    other = await open_shop(auth)
    await connect(shop, "111")
    await invoice(other)
    await work(auth)
    assert books.companies["111"].sent == {} and not (await state(other))["connected"]
    await connect(other, "222")
    mine, theirs = await invoice(shop), await invoice(other)
    await work(auth)
    assert next(s.note for s in books.companies["111"].sent.values()).endswith(mine["id"])
    assert next(s.note for s in books.companies["222"].sent.values()).endswith(theirs["id"])
    # One's sealed sign-in can't be opened as another's.
    database = auth.app.state.resources.database
    async with database.tenant_session(UUID(shop.id)) as session:
        sealed = await session.scalar(select(QuickBooksConnection.credentials))
    async with database.tenant_session(UUID(other.id)) as session:
        await session.execute(update(QuickBooksConnection).values(credentials=sealed))
    await invoice(other)
    await work(auth)
    assert (await state(other))["problem"] == "signed_out"
    assert len(books.companies["111"].sent) == len(books.companies["222"].sent) == 1
    await other.http.aclose()


async def test_only_with_a_plan_that_has_it(auth: Auth, shop: Shop, books: MockBooks) -> None:
    auth.app.state.resources.billing = auth.worker._billing = MockBilling()
    database = auth.app.state.resources.database

    async def plan(key: str) -> None:
        await plans.set_plan(database, tenant_id=UUID(shop.id), plan_key=key, reason="A test")

    await plan("professional")
    found = await state(shop)
    assert (found["included"], found["plans"]) == (
        False,
        ["Executive", "Premier"],
    )
    refused(await shop.http.post(f"{HOME}/quickbooks/sign-in"), 402, "plan_no_quickbooks")
    await plan("executive")
    await connect(shop)
    await plan("professional")
    await invoice(shop)
    await work(auth)
    assert company(books).sent == {} and (await state(shop))["waiting"] == 1
    refused(await shop.http.post(f"{HOME}/quickbooks/send"), 402, "plan_no_quickbooks")
    await plan("premier")
    await send(shop, "POST", f"{HOME}/quickbooks/send", 202)
    await work(auth)
    assert len(company(books).sent) == 1
    await plan("professional")
    await send(shop, "DELETE", f"{HOME}/quickbooks", 204)  # always possible
