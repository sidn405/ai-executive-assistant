"""Customers paying invoices by card: paid once, into the right account, with nothing leaked."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.integrations.mock.card_payments import SIGNATURE, MockCardPayments
from app.integrations.ports import AccountState
from app.models import (
    AuditEntry,
    BillingDocument,
    InvoicePayment,
    Message,
    OutboxEvent,
    PaymentAccount,
    Tenant,
)
from app.services import card_payments, outbox
from app.services.calls import CallerLine
from app.utils.cards import REMOVED, hide_card_numbers
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_appointments import told
from tests.test_call_summaries import call, summarised
from tests.test_documents import customer, draft, send

CARD = "4242 4242 4242 4242"  # the provider's published test number


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
def provider(auth: Auth) -> MockCardPayments:
    """Switched on for the API and its worker, and paid only when the test says so."""
    made = MockCardPayments(pays_at_once=False)
    auth.app.state.resources.card_payments = made
    auth.worker._card_payments = made
    return made


@pytest.fixture
async def visitor(auth: Auth) -> AsyncIterator[AsyncClient]:
    """A customer with a link and no account here."""
    async with auth.browser() as http:
        http.base_url = "http://localhost/api/v1/"
        yield http


async def connect(shop: Shop) -> None:
    await send(shop, "POST", "online-payments/connect", 200)
    assert (await send(shop, "POST", "online-payments/refresh", 200))["state"] == "ready"


async def issued(shop: Shop, **extra: Any) -> tuple[str, str]:
    """An invoice for $240.00 and its link's token."""
    made = await draft(shop, "invoice", **extra)
    await send(shop, "POST", f"documents/{made['id']}/issue", 200)
    url = (await shop.get(f"documents/{made['id']}/payments"))["pay_url"]
    assert url.startswith("http://localhost:5173/pay#")
    return made["id"], url.split("#")[1]


async def owner_email(shop: Shop) -> str:
    return str((await shop.get("auth/me"))["email"])


async def pay(visitor: AsyncClient, path: str, token: str, status: int = 200, **more: Any) -> Any:
    response = await visitor.post(f"pay/{path}", json={"token": token, **more})
    assert response.status_code == status, response.text
    return response.json()


async def notice(line: Line, provider: MockCardPayments, status: int = 204, **about: Any) -> None:
    [account] = provider.accounts
    body = {"id": f"evt_{uuid4().hex}", "account_id": account} | about
    response = await line.http.post(
        "/api/v1/webhooks/stripe/connect",
        content=json.dumps(body),
        headers={"stripe-signature": SIGNATURE},
    )
    assert response.status_code == status, response.text


async def rows(line: Line, shop: Shop) -> list[InvoicePayment]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        found = await session.scalars(select(InvoicePayment).order_by(InvoicePayment.created_at))
        return list(found.all())


async def test_a_customer_pays_and_the_invoice_is_marked_paid_once(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    bill = await pay(visitor, "view", token)
    # The amount and who is asking. Nothing about the customer.
    assert set(bill) == {
        "business",
        "number",
        "total_cents",
        "currency",
        "due_on",
        "state",
        "mode",
    }
    assert (bill["business"], bill["total_cents"], bill["state"], bill["mode"]) == (
        "Bright Harbor Cleaning",
        24000,
        "payable",
        "mock",
    )
    url = (await pay(visitor, "start", token))["url"]
    assert url == f"http://localhost:5173/pay?done=1#{token}"
    [started] = provider.started
    [account] = provider.accounts
    assert (started["account"], started["amount"], started["fee"]) == (account, 24000, 240)
    # Pressing pay again returns to the same page, so there is never a second one to pay.
    assert (await pay(visitor, "start", token))["url"] == url
    assert len(provider.started) == 1
    assert (await pay(visitor, "view", token, check=True))["state"] == "payable"

    [session_id] = provider.payments
    payment_id = provider.pay(session_id)
    same = f"evt_{uuid4().hex}"
    await notice(line, provider, id=same, session_id=session_id)
    await notice(line, provider, id=same, session_id=session_id)
    await notice(line, provider, session_id=session_id)
    await notice(line, provider, payment_id=payment_id)
    [told_owner] = [
        m for m in await auth.emails(await owner_email(demo)) if "was paid" in m["subject"]
    ]
    assert "$240.00" in told_owner["text"] and "No real money moved" in told_owner["text"]
    assert (await pay(visitor, "view", token, check=True))["state"] == "paid"
    assert (await pay(visitor, "start", token))["url"] is None

    document = await demo.get(f"documents/{invoice}")
    assert (document["status"], document["paid_online"]) == ("paid", True)
    assert document["paid_on"]
    found = await demo.get(f"documents/{invoice}/payments")
    assert found["pay_url"] is None
    [payment] = found["payments"]
    assert (payment["amount_cents"], payment["fee_cents"], payment["unexpected"]) == (
        24000,
        240,
        False,
    )
    async with line.database.tenant_session(UUID(demo.id)) as session:
        logged = await session.scalars(
            select(AuditEntry.actor_type).where(AuditEntry.action == "invoice.paid")
        )
        assert logged.all() == ["system"]
    figures = (await demo.get("dashboard/summary"))["invoices"]
    assert figures["received_last_30_days"] == [{"currency": "USD", "cents": 24000}]
    assert figures["paid_last_30_days"] == []  # never counted twice


async def test_many_at_once_open_one_page_and_mark_paid_once(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    _, token = await issued(demo)
    urls = await asyncio.gather(*(pay(visitor, "start", token) for _ in range(5)))
    assert len({u["url"] for u in urls}) == 1 and len(provider.started) == 1
    provider.pay(next(iter(provider.payments)))
    await asyncio.gather(*(pay(visitor, "view", token, check=True) for _ in range(5)))
    assert (
        len([m for m in await auth.emails(await owner_email(demo)) if "was paid" in m["subject"]])
        == 1
    )


async def test_refunds_and_disputes_leave_revenue(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    payment_id = provider.pay(session_id)
    await pay(visitor, "view", token, check=True)

    async def received(**now: Any) -> Any:
        provider.change(session_id, **now)
        await notice(line, provider, payment_id=payment_id)
        await auth.emails("nobody@example.com")
        return (await demo.get("dashboard/summary"))["invoices"]["received_last_30_days"]

    assert await received(refunded_cents=4000) == [{"currency": "USD", "cents": 20000}]
    assert await received(disputed=True) == []
    [payment] = (await demo.get(f"documents/{invoice}/payments"))["payments"]
    assert (payment["refunded_cents"], payment["disputed"]) == (4000, True)
    assert await received(disputed=False) == [{"currency": "USD", "cents": 20000}]
    assert await received(refunded_cents=24000) == []
    # Money that came in stays on record, and the invoice stays paid.
    provider.change(session_id, status="expired")
    about = {"session_id": session_id}
    await card_payments.sync(line.database, provider, UUID(demo.id), about)
    assert (await demo.get(f"documents/{invoice}"))["status"] == "paid"
    assert [r.status for r in await rows(line, demo)] == ["paid"]


async def test_owners_are_told_about_disputes_and_failed_refunds(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    payment_id = provider.pay(session_id)
    await pay(visitor, "view", token, check=True)
    owner = await owner_email(demo)
    seen = len(await auth.emails(owner))

    async def news(**now: Any) -> list[tuple[str, str]]:
        """Said twice, as Stripe may: an owner hears it once."""
        nonlocal seen
        provider.change(session_id, **now)
        await notice(line, provider, payment_id=payment_id)
        await notice(line, provider, payment_id=payment_id)
        every = await auth.emails(owner)
        fresh, seen = every[seen:], len(every)
        return [(m["subject"], m["text"]) for m in fresh]

    due = datetime(2027, 1, 9, 5, 30, tzinfo=UTC)  # still the 8th in Chicago
    [(subject, text)] = await news(dispute="asked", answer_by=due)
    assert "asking about invoice" in subject and "No money has been taken back" in text
    assert "Friday, January 8, 2027" in text and "No real money moved" in text
    assert await news(answer_by=None) == []  # answered

    [(subject, text)] = await news(dispute="open", disputed=True, answer_by=due)
    assert "is disputing invoice" in subject and "$240.00" in text
    assert "Friday, January 8, 2027" in text and f"/quotes/{invoice}" in text
    [shown] = (await demo.get(f"documents/{invoice}/payments"))["payments"]
    assert (shown["dispute"], shown["disputed"]) == ("open", True)
    assert datetime.fromisoformat(shown["answer_by"]) == due

    assert await news(dispute="waiting", answer_by=None) == []
    [(subject, _)] = await news(dispute="lost")
    assert "was lost" in subject
    [(subject, _)] = await news(dispute="won", disputed=False)
    assert "You won" in subject

    assert await news(refunded_cents=9000) == []  # the owner's own doing
    [(subject, text)] = await news(refunded_cents=4000)
    assert "refund" in subject and "failed" in subject and "$50.00" in text


async def test_an_email_about_a_dispute_that_moved_on_is_not_sent(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    _, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    provider.pay(session_id)
    about = {"session_id": session_id}
    for now in ("open", "waiting"):  # answered before the first email went out
        provider.change(session_id, dispute=now, disputed=True)
        await card_payments.sync(line.database, provider, UUID(demo.id), about)
    subjects = [m["subject"] for m in await auth.emails(await owner_email(demo))]
    assert any("was paid" in s for s in subjects)
    assert not any("disput" in s for s in subjects)


async def test_closing_an_invoice_closes_the_customers_page(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    provider.down = True
    closing = await demo.http.post(f"documents/{invoice}/close", json={"outcome": "void"})
    refused(closing, 503, "payments_unavailable")
    provider.down = False
    await send(demo, "POST", f"documents/{invoice}/close", 200, outcome="void")
    assert provider.payments[session_id].status == "expired"
    assert (await pay(visitor, "view", token))["state"] == "void"
    assert (await pay(visitor, "start", token))["url"] is None

    # Paid in the same moment: the payment is kept, and the owner's change is refused.
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    provider.pay(list(provider.payments)[-1])
    closing = await demo.http.post(f"documents/{invoice}/close", json={"outcome": "void"})
    refused(closing, 409, "not_issued")
    assert (await demo.get(f"documents/{invoice}"))["paid_online"] is True


async def test_a_payment_after_closing_is_recorded_and_the_owner_told(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            update(BillingDocument)
            .where(BillingDocument.id == UUID(invoice))
            .values(status="void", closed_at=func.now())
        )
    [session_id] = provider.payments
    provider.pay(session_id)
    await notice(line, provider, session_id=session_id)
    [email] = [m for m in await auth.emails(await owner_email(demo)) if "was paid" in m["subject"]]
    assert "already marked void" in email["text"] and "refund" in email["text"]
    assert (await demo.get(f"documents/{invoice}"))["status"] == "void"
    [payment] = (await demo.get(f"documents/{invoice}/payments"))["payments"]
    assert payment["unexpected"] is True


async def test_a_payment_that_does_not_match_is_not_accepted(
    line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    provider.pay(session_id)
    real = provider.payments[session_id]
    for wrong in ({"amount_cents": 100}, {"currency": "CAD"}, {"document_id": str(uuid4())}):
        provider.payments[session_id] = real
        provider.change(session_id, **wrong)
        with pytest.raises(LookupError):
            await card_payments.sync(
                line.database, provider, UUID(demo.id), {"session_id": session_id}
            )
    assert (await demo.get(f"documents/{invoice}"))["status"] == "issued"


async def test_a_missed_notice_is_made_up_for_later(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    invoice, token = await issued(demo)
    await pay(visitor, "start", token)
    [session_id] = provider.payments
    async with line.database.tenant_session(UUID(demo.id)) as session:
        [event] = (
            await session.scalars(select(OutboxEvent).where(OutboxEvent.kind == "payment_sync"))
        ).all()
        waits = event.available_at - event.created_at
    assert timedelta(minutes=64) < waits < timedelta(minutes=66)
    provider.pay(session_id)
    await card_payments.sync(line.database, provider, UUID(demo.id), event.payload)
    assert (await demo.get(f"documents/{invoice}"))["status"] == "paid"


async def test_an_expired_page_is_replaced(
    demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    await connect(demo)
    _, token = await issued(demo)
    await pay(visitor, "start", token)
    provider.change(next(iter(provider.payments)), status="expired", url=None)
    assert (await pay(visitor, "start", token))["url"]
    assert len(provider.started) == 2
    provider.change(list(provider.payments)[-1], status="processing", url=None)
    assert (await pay(visitor, "start", token))["url"] is None  # wait, don't pay twice
    assert (await pay(visitor, "view", token))["state"] == "processing"
    assert len(provider.started) == 2


async def test_notices_must_be_signed_and_known(
    line: Line, demo: Shop, provider: MockCardPayments
) -> None:
    await connect(demo)
    path = "/api/v1/webhooks/stripe/connect"
    for headers in ({}, {"stripe-signature": "forged"}):
        response = await line.http.post(path, content=b"{}", headers=headers)
        refused(response, 403, "invalid_signature")
    big = await line.http.post(path, content=b"x" * 300_000)
    refused(big, 413, "too_large")
    await notice(line, provider, account_id="acct_of_nobody", session_id="cs_x")
    await notice(line, provider, session_id="a payment made some other way")
    async with line.database.tenant_session(UUID(demo.id)) as session:
        queued = await session.scalars(
            select(OutboxEvent.payload).where(OutboxEvent.kind == "payment_sync")
        )
        [payload] = queued.all()  # only the one about a known account
    await card_payments.sync(line.database, provider, UUID(demo.id), payload)
    assert await rows(line, demo) == []


async def test_only_a_ready_account_that_is_switched_on_takes_payments(
    auth: Auth, line: Line, demo: Shop, visitor: AsyncClient, provider: MockCardPayments
) -> None:
    provider.joins_at_once = False
    made = await draft(demo, "invoice")
    await send(demo, "POST", f"documents/{made['id']}/issue", 200)

    async def url() -> Any:
        return (await demo.get(f"documents/{made['id']}/payments"))["pay_url"]

    assert (await demo.get("online-payments"))["state"] == "none"
    refused(
        await demo.http.put("online-payments/enabled", json={"enabled": True}), 409, "not_connected"
    )
    link = (await send(demo, "POST", "online-payments/connect", 200))["url"]
    assert link == "http://localhost:5173/settings/payments?back=1"
    assert (await demo.get("online-payments"))["state"] == "unfinished" and await url() is None
    [account] = provider.accounts
    provider.accounts[account] = AccountState(submitted=True, ready=False)
    checking = await send(demo, "POST", "online-payments/refresh", 200)
    assert checking["state"] == "checking" and await url() is None
    # The provider says when it is ready, without the owner coming back.
    provider.accounts[account] = AccountState(submitted=True, ready=True)
    await notice(line, provider)
    await auth.emails("nobody@example.com")
    ready = await demo.get("online-payments")
    assert (ready["state"], ready["enabled"], ready["fee_bp"]) == ("ready", True, 100)
    token = str(await url()).split("#")[1]
    assert await url() == f"http://localhost:5173/pay#{token}"  # always the same link

    # Switched off with a page open: the page is closed when the customer comes back to it.
    await pay(visitor, "start", token)
    off = await send(demo, "PUT", "online-payments/enabled", 200, enabled=False)
    assert off["enabled"] is False and await url() is None
    assert (await pay(visitor, "view", token))["state"] == "unavailable"
    assert (await pay(visitor, "start", token))["url"] is None
    assert [p.status for p in provider.payments.values()] == ["expired"]
    await send(demo, "PUT", "online-payments/enabled", 200, enabled=True)

    # The account is closed to us: no more payments, the invoice can still be closed, and
    # connecting again makes a new account.
    await pay(visitor, "start", token)
    provider.payments.clear()
    provider.accounts[account] = None
    await send(demo, "POST", f"documents/{made['id']}/close", 200, outcome="paid")
    await notice(line, provider)
    await auth.emails("nobody@example.com")
    assert (await demo.get("online-payments"))["state"] == "unfinished"
    await send(demo, "POST", "online-payments/connect", 200)
    assert len(provider.accounts) == 2
    async with line.database.tenant_session(UUID(demo.id)) as session:
        [stored] = (await session.scalars(select(PaymentAccount.account_id))).all()
    assert stored != account


async def test_what_cannot_be_paid_online(
    demo: Shop, line: Line, provider: MockCardPayments, visitor: AsyncClient
) -> None:
    await connect(demo)
    small = [{"description": "Key", "unit_price_cents": 49, "quantity": "1"}]
    for kind, extra, issue in (
        ("invoice", {}, False),
        ("quote", {}, True),
        ("invoice", {"lines": small}, True),
    ):
        made = await draft(demo, kind, **extra)
        if issue:
            await send(
                demo, "POST", f"documents/{made['id']}/issue", 200, confirm_exceptions=bool(extra)
            )
        found = await demo.get(f"documents/{made['id']}/payments")
        assert found == {"pay_url": None, "payments": []}
    # A made-up link says nothing, and neither does one that is too short to be a link.
    await pay(visitor, "view", "x" * 43, 404)
    await pay(visitor, "start", "x" * 43, 404)
    await pay(visitor, "view", "short", 422)
    # A currency without cents, or one the provider may read otherwise.
    invoice, token = await issued(demo)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            update(BillingDocument)
            .where(BillingDocument.id == UUID(invoice))
            .values(currency="JPY")
        )
    assert (await pay(visitor, "view", token))["state"] == "unavailable"
    assert (await pay(visitor, "start", token))["url"] is None


async def test_only_owners_connect_and_businesses_stay_apart(
    auth: Auth, line: Line, demo: Shop, provider: MockCardPayments
) -> None:
    other = await open_demo(auth)
    invoice, _ = await _connected_invoice(demo)
    refused(await other.http.get(f"documents/{invoice}/payments"), 404, "not_found")
    assert (await other.get("online-payments"))["state"] == "none"
    await other.http.aclose()

    await set_membership(line.database, demo, role="admin")
    assert (await demo.get("online-payments"))["state"] == "ready"
    for method, path, body in (
        ("POST", "online-payments/connect", None),
        ("PUT", "online-payments/enabled", {"enabled": False}),
    ):
        assert (await demo.http.request(method, path, json=body)).status_code == 403
    await set_membership(line.database, demo, role="member")
    for path in ("online-payments", f"documents/{invoice}/payments"):
        assert (await demo.http.get(path)).status_code == 403


async def _connected_invoice(shop: Shop) -> tuple[str, str]:
    await connect(shop)
    return await issued(shop)


async def test_a_demo_business_never_takes_real_money(
    line: Line, demo: Shop, provider: MockCardPayments, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider, "mode", "live")
    refused(await demo.http.post("online-payments/connect"), 409, "demo_business")
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Tenant).values(is_demo=False))
    await send(demo, "POST", "online-payments/connect", 200)
    # An account from testing is never used for real money.
    monkeypatch.setattr(provider, "mode", "mock")
    assert (await demo.get("online-payments"))["state"] == "none"


async def test_without_the_provider_everything_says_so(
    auth: Auth, demo: Shop, visitor: AsyncClient
) -> None:
    auth.app.state.resources.card_payments = None
    assert (await demo.get("online-payments"))["mode"] == "off"
    refused(await demo.http.post("online-payments/connect"), 409, "payments_off")
    refused(await visitor.post("pay/view", json={"token": "x" * 43}), 409, "payments_off")
    figures = (await demo.get("dashboard/summary"))["invoices"]
    assert (figures["received_last_30_days"], figures["card_payments"]) == (None, "off")
    made = await draft(demo, "invoice")
    await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    await send(demo, "POST", f"documents/{made['id']}/close", 200, outcome="paid")


async def test_an_emailed_invoice_has_its_link(
    auth: Auth, demo: Shop, provider: MockCardPayments
) -> None:
    to = f"{uuid4().hex}@example.org"
    made = await draft(demo, "invoice")
    await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    await send(demo, "POST", f"documents/{made['id']}/send", 202, to=to)
    assert "/pay#" not in (await auth.emails(to))[0]["text"]
    await connect(demo)
    invoice, token = await issued(demo)
    await send(demo, "POST", f"documents/{invoice}/send", 202, to=to)
    assert f"http://localhost:5173/pay#{token}" in (await auth.emails(to))[1]["text"]


# The assistant


async def by_phone(
    auth: Auth, line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """A connected number, and the caller's customer record with an email address."""
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))
    number = new_number()
    await give_number(line.database, demo.id, number)
    use_model(auth, says("Hello."), summarised(owner_decisions=[]))
    await call(line, number, "Hello.")
    [caller] = [c for c in await demo.get("customers") if c["source"] == "phone"]
    contact = {"kind": "email", "value": "dana@example.org"}
    await send(demo, "POST", f"customers/{caller['id']}/contacts", 201, **contact)
    return number, caller["id"]


async def test_the_assistant_drafts_a_payment_link_for_the_owner_to_send(
    auth: Auth,
    line: Line,
    demo: Shop,
    provider: MockCardPayments,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    number, caller = await by_phone(auth, line, demo, monkeypatch)
    await connect(demo)
    _, token = await issued(demo, customer_id=caller)
    other, _ = await issued(demo, customer_id=await customer(demo, "Somebody Else"))
    theirs = (await demo.get(f"documents/{other}"))["number"]
    model = use_model(
        auth,
        uses("draft_payment_link", invoice=str(theirs)),
        uses("draft_payment_link"),
        uses("draft_payment_link"),
        says("The owner will email you the link."),
        summarised(owner_decisions=[]),
    )
    await call(line, number, "I'd like to pay my invoice.")
    assert told(model, 0)["drafted"] is False  # someone else's invoice, said to be not found
    drafted = told(model, 1)
    assert drafted["drafted"] is True and "Nothing is sent" in drafted["status"]
    assert "240" not in json.dumps(drafted) and token not in json.dumps(drafted)
    assert told(model, 2)["drafted"] is False  # one a call
    [email] = await demo.get("emails")
    assert (email["category"], email["to_email"], email["address_from_caller"]) == (
        "payment_link",
        "dana@example.org",
        False,
    )
    assert f"/pay#{token}" in email["body"] and "240" not in email["body"]
    assert await auth.emails("dana@example.org") == []
    rule = await demo.http.put("emails/rules", json={"category": "payment_link", "mode": "send"})
    assert rule.status_code == 422  # no rule can send these
    await send(demo, "POST", f"emails/{email['id']}/send", 200)
    assert len(await auth.emails("dana@example.org")) == 1


async def test_the_assistant_drafts_no_link_when_it_should_not(
    auth: Auth,
    line: Line,
    demo: Shop,
    provider: MockCardPayments,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    number, caller = await by_phone(auth, line, demo, monkeypatch)

    async def answer() -> str:
        model = use_model(
            auth, uses("draft_payment_link"), says("Ok."), summarised(owner_decisions=[])
        )
        await call(line, number, "I want to pay.")
        found = told(model, 0)
        assert found["drafted"] is False
        return str(found["note"])

    assert "doesn't take card payments" in await answer()
    await connect(demo)
    assert "No unpaid invoice" in await answer()
    await issued(demo, customer_id=caller)
    await issued(demo, customer_id=caller)
    assert "more than one" in await answer()
    assert [e for e in await demo.get("emails") if e["category"] == "payment_link"] == []
    chat = use_model(auth, uses("draft_payment_link"), says("Ok."))
    await ask(demo, await new_chat(demo), "I want to pay.")
    assert "nothing was drafted" in told(chat, 0)["test_only"]
    allow = {"permissions": {"draft_payment_link": "allow"}}
    assert (await demo.http.put("assistant/permissions", json=allow)).status_code == 422
    # Not offered at all on a site that takes no card payments.
    auth.app.state.resources.card_payments = None
    chat = use_model(auth, says("Ok."))
    await ask(demo, await new_chat(demo), "I want to pay.")
    assert "draft_payment_link" not in [t.name for t in chat.requests[0].tools]


# Card numbers


def test_card_numbers_are_hidden_and_other_numbers_kept() -> None:
    for typed in (CARD, "4242424242424242", "4242-4242-4242-4242", "3782 822463 10005"):
        assert hide_card_numbers(f"It's {typed}, ok?") == f"It's {REMOVED}, ok?"
    for kept in (
        "4242 4242 4242 4241",  # fails the check
        "Call +1 312 555 0100 or 312-555-0199",
        "Invoice 1042 for $240.00 on 2027-01-04",
        "12345678901234567890123",
        "Ring 504 555 0142, 504 555 0177 or 504 555 0199",
        "one or two rooms, three or four windows, five six seven or eight doors",
    ):
        assert hide_card_numbers(kept) == kept


@pytest.mark.parametrize(
    ("said", "left"),
    [
        (f"{CARD}, 12/29, 123", f"{REMOVED}, 12/29, 123"),
        (f"{CARD} 12 29 123", f"{REMOVED} 12 29 123"),
        ("3782 822463 10005 12 29", f"{REMOVED} 12 29"),
        ("3 7 8 2 8 2 2 4 6 3 1 0 0 0 5 1 2 2 9", f"{REMOVED} 1 2 2 9"),
        ("Four two " + "four two " * 7 + "expires", f"{REMOVED} expires"),
        ("four, two, " * 8 + "one two", f"{REMOVED}, one two"),
        ("Es cuatro dos " + "cuatro dos " * 7 + "vence", f"Es {REMOVED} vence"),
        ("4242 four two four two 4242 4242", REMOVED),
    ],
)
def test_a_card_number_said_aloud_is_hidden(said: str, left: str) -> None:
    assert hide_card_numbers(said) == left


async def test_a_card_number_is_neither_stored_nor_sent_to_the_model(
    auth: Auth, line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    number, _ = await by_phone(auth, line, demo, monkeypatch)
    spoken = use_model(auth, says("Please don't."), summarised(owner_decisions=[]))
    await call(line, number, f"My card is {CARD}.")
    typed = use_model(auth, says("Please don't."))
    await ask(demo, await new_chat(demo), f"My card is {CARD}.")
    for model in (spoken, typed):
        for request in model.requests:
            assert "4242" not in repr(request.messages)
        assert REMOVED in repr(model.requests[0].messages)
    # And when speech recognition took the message.
    async with CallerLine(line.database, UUID(demo.id)).open("member") as access:
        conversation = await access.session.scalar(select(Message.conversation_id).limit(1))
        assert conversation
        from app.services import calls

        await calls.add_words(access, conversation, [("user", f"It's {CARD}")])
        stored = (await access.session.scalars(select(Message.content))).all()
    assert "4242" not in repr(stored)
