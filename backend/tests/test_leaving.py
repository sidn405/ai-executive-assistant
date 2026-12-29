"""Suspending a business, deleting one, erasing it, downloading it, and deleting an account."""

import csv
import io
import re
import zipfile
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.database import Database
from app.integrations.mock.billing import MockBilling
from app.integrations.mock.books import MockBooks
from app.integrations.mock.card_payments import MockCardPayments
from app.integrations.ports import BillingError
from app.models import (
    AuditEntry,
    Base,
    Customer,
    Membership,
    OutboxEvent,
    Tenant,
    User,
)
from app.services import business_download, leaving, payments
from app.services.business_download import HIDDEN, LEFT_OUT, cell
from tests.browser import ORIGIN, PASSWORD, Auth, login, new_email
from tests.demo import open_demo
from tests.everything import NOTE, plant
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused
from tests.test_card_payments import connect as take_cards
from tests.test_card_payments import issued
from tests.test_newsletters import approve, person, ready, token_in
from tests.test_newsletters import draft as newsletter
from tests.test_payments import paid, provider, says_now, subscribe
from tests.test_people import invite, join, link
from tests.test_platform_admin import WHY, Admin, admin, locked
from tests.test_quickbooks import books
from tests.test_quickbooks import connect as connect_books
from tests.test_zapier import There, new_key, robot, there

__all__ = ["admin", "books", "locked", "provider", "there"]  # fixtures

ME = {"password": PASSWORD}


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
def cards(auth: Auth) -> MockCardPayments:
    made = MockCardPayments(pays_at_once=False)
    auth.app.state.resources.card_payments = auth.worker._card_payments = made
    return made


def base(auth: Auth) -> Database:
    database: Database = auth.app.state.resources.database
    return database


async def do(shop: Shop, path: str, status: int = 204, **body: Any) -> Any:
    response = await shop.http.post(path, json=body)
    assert response.status_code == status, response.text
    return response


async def delete(shop: Shop) -> datetime:
    return datetime.fromisoformat(
        (await do(shop, "business/delete", 200, **ME)).json()["erase_after"]
    )


async def suspend(admin: Admin, shop: Shop, action: str = "suspend", status: int = 204) -> None:
    path = f"platform-admin/businesses/{shop.id}/{action}"
    response = await admin.http.post(path, json={"reason": WHY})
    assert response.status_code == status, response.text


async def business(auth: Auth, shop: Shop) -> Tenant:
    async with base(auth).tenant_session(UUID(shop.id)) as session:
        return (await session.scalars(select(Tenant))).one()


async def make(auth: Auth, shop: Shop, statement: Any) -> None:
    async with base(auth).tenant_session(UUID(shop.id)) as session:
        await session.execute(statement)


async def over(auth: Auth, shop: Shop) -> None:
    """As if the 30 days had passed."""
    past = datetime.now(UTC) - timedelta(seconds=1)
    await make(auth, shop, update(Tenant).values(erase_after=past))


async def address(shop: Shop) -> str:
    return str((await shop.get("auth/me"))["email"])


async def subjects(auth: Auth, email: str) -> list[str]:
    return [m["subject"].removeprefix("[MOCK] ") for m in await auth.emails(email)]


async def count(owner: AsyncConnection, tenant_id: str) -> Counter[str]:
    """Rows of one business in every table that has any, straight from the catalog."""
    names = await owner.scalars(
        text(
            "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
            "WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace "
            "AND a.attname = 'tenant_id' AND NOT a.attisdropped"
        )
    )
    tables = names.all()
    await owner.execute(select(func.set_config("app.tenant_id", tenant_id, True)))
    found: Counter[str] = Counter()
    for name in tables:
        found[name] = await owner.scalar(
            text(f"SELECT count(*) FROM {name} WHERE tenant_id = :id"),  # noqa: S608
            {"id": UUID(tenant_id)},
        )
    found["tenants"] = await owner.scalar(
        text("SELECT count(*) FROM tenants WHERE id = :id"), {"id": UUID(tenant_id)}
    )
    await owner.rollback()
    return +found


# ----- Closed: suspended, or being deleted -----


@pytest.mark.parametrize("how", ["suspended", "deleting"])
async def test_nothing_works_while_a_business_is_closed(
    auth: Auth, admin: Admin, line: Line, cards: MockCardPayments, there: There, how: str
) -> None:
    demo = await open_demo(auth)
    number = new_number()
    await give_number(line.database, demo.id, number)
    await take_cards(demo)
    _, token = await issued(demo)
    zap = robot(auth, await new_key(demo))
    await zap.ask("GET", "me", 200)
    guest = new_email()
    await invite(demo, guest)
    waiting = await link(auth, guest)
    colleague, _, _ = await join(auth, demo)
    await ready(demo)
    reader = await person(demo)
    letter = await newsletter(demo)
    await approve(demo, letter, 1)
    unsubscribe = token_in((await auth.emails(reader))[-1])

    if how == "suspended":
        await suspend(admin, demo)
    else:
        await delete(demo)

    for browser in (demo.http, colleague):
        for method, path in (
            ("GET", "business-profile"),
            ("GET", "customers"),
            ("GET", "subscription"),
            ("POST", "conversations"),
        ):
            refused(await browser.request(method, path), 403, "business_closed")
    assert "not in service" in (await line.post(line.params(number))).text
    visitor = auth.browser()
    visitor.base_url = "http://localhost/api/v1/"
    for path in ("view", "start"):
        refused(await visitor.post(f"pay/{path}", json={"token": token}), 404, "no_such_link")
    refused(await visitor.post("invitations/look", json={"token": waiting}), 400, "invalid_link")
    await zap.ask("GET", "me", 403)
    # Someone who no longer wants its newsletters is still heard.
    answer = await visitor.post("unsubscribe", json={"token": unsubscribe, "subscribed": False})
    assert answer.status_code in (200, 204), answer.text
    # A colleague may still leave it.
    assert (await colleague.post("team/leave")).status_code == 204

    await (suspend(admin, demo, "reinstate") if how == "suspended" else do(demo, "business/keep"))
    assert await demo.get("business-profile")
    assert "not in service" not in (await line.post(line.params(number))).text
    await zap.ask("GET", "me", 200)
    assert (await visitor.post("pay/view", json={"token": token})).status_code == 200


async def test_waiting_jobs_wait_until_it_is_open_again(auth: Auth, shop: Shop) -> None:
    friend = await open_shop(auth)
    guests = {shop.id: new_email(), friend.id: new_email()}
    for one in (shop, friend):
        await invite(one, guests[one.id])
    await delete(shop)
    assert len(await auth.emails(guests[friend.id])) == 1
    assert await auth.emails(guests[shop.id]) == []

    async def late() -> int:
        async with base(auth).system_session() as session:
            return int(await session.scalar(text("SELECT overdue_outbox_events('0 s')")) or 0)

    waiting = await late()
    await make(auth, shop, update(Tenant).values(status="active", erase_after=None))
    assert await late() == waiting + 1  # until then it waited on purpose, so it wasn't late
    assert len(await auth.emails(guests[shop.id])) == 1


async def test_a_closed_business_gets_no_new_jobs(
    auth: Auth, shop: Shop, owner: AsyncConnection
) -> None:
    assert (await shop.save(briefing_at="07:00")).status_code == 200
    seven = datetime.now(UTC).replace(hour=13, minute=30) + timedelta(days=400)

    async def briefed() -> int:
        async with base(auth).system_session() as session:
            await session.execute(select(func.queue_briefings(seven)))
        return (await count(owner, shop.id))["outbox_events"]

    await delete(shop)
    before = (await count(owner, shop.id))["outbox_events"]
    assert await briefed() == before
    await do(shop, "business/keep")
    before = (await count(owner, shop.id))["outbox_events"]
    assert await briefed() == before + 1


# ----- Suspending -----


async def test_the_operator_suspends_and_reinstates_with_a_reason(
    auth: Auth, admin: Admin, shop: Shop
) -> None:
    path = f"platform-admin/businesses/{shop.id}/suspend"
    refused(await admin.http.post(path, json={"reason": "abc"}), 422, "reason_needed")
    refused(
        await admin.http.post(f"platform-admin/businesses/{uuid4()}/suspend", json={"reason": WHY}),
        404,
        "no_such_business",
    )
    await suspend(admin, shop, "reinstate", 409)
    await suspend(admin, shop)
    await suspend(admin, shop, status=409)
    assert (await admin.listed(shop))["status"] == "suspended"
    [mine] = (await shop.get("auth/me"))["businesses"]
    assert (mine["status"], mine["erase_after"]) == ("suspended", None)
    assert [(e["action"], e["reason"]) for e in (await admin.log())[:1]] == [("list", None)]
    [entry] = [e for e in await admin.log() if e["action"] == "suspend"][:1]
    assert (entry["business_id"], entry["reason"]) == (shop.id, WHY)

    email = await address(shop)
    told = (await auth.emails(email))[-1]
    assert told["subject"] == "[MOCK] Example Co has been suspended"
    assert WHY not in told["text"]

    await suspend(admin, shop, "reinstate")
    assert (await business(auth, shop)).status == "active"
    assert (await subjects(auth, email))[-1] == "Example Co is working again"
    async with base(auth).tenant_session(UUID(shop.id)) as session:
        noted = await session.scalars(
            select(AuditEntry.action).where(AuditEntry.actor_type == "platform_admin")
        )
        assert set(noted) == {"business.suspend", "business.reinstate"}


async def test_only_the_operator_can_suspend(auth: Auth, shop: Shop) -> None:
    for action in ("suspend", "reinstate"):
        path = f"platform-admin/businesses/{shop.id}/{action}"
        refused(await shop.http.post(path, json={"reason": WHY}), 404, "not_found")


async def test_undoing_a_deletion_does_not_end_a_suspension(
    auth: Auth, admin: Admin, shop: Shop
) -> None:
    await suspend(admin, shop)
    await delete(shop)
    await do(shop, "business/keep")
    assert (await business(auth, shop)).status == "suspended"
    await delete(shop)
    await suspend(admin, shop, "reinstate")
    assert (await business(auth, shop)).status == "deleting"
    await do(shop, "business/keep")
    assert (await business(auth, shop)).status == "active"


# ----- Deleting, and undoing it -----


async def test_an_owner_deletes_a_business_and_changes_their_mind(auth: Auth, shop: Shop) -> None:
    refused(
        await shop.http.post("business/delete", json={"password": "wrong password"}),
        403,
        "wrong_password",
    )
    refused(await shop.http.post("business/keep"), 409, "not_deleting")
    until = await delete(shop)
    assert abs(until - datetime.now(UTC) - timedelta(days=30)) < timedelta(minutes=1)
    refused(await shop.http.post("business/delete", json=ME), 409, "already_deleting")
    [mine] = (await shop.get("auth/me"))["businesses"]
    assert mine["status"] == "deleting"
    assert datetime.fromisoformat(mine["erase_after"]) == until

    email = await address(shop)
    told = (await auth.emails(email))[-1]
    assert told["subject"] == "[MOCK] Example Co is being deleted"
    assert f"{until:%B} {until.day}, {until.year}" in told["text"]
    await do(shop, "business/keep")
    assert (await subjects(auth, email))[-1] == "Example Co is no longer being deleted"
    assert await shop.get("business-profile")


async def test_owners_are_warned_again_before_the_end_unless_it_was_kept(
    auth: Auth, shop: Shop, owner: AsyncConnection
) -> None:
    email = await address(shop)
    until = await delete(shop)
    await subjects(auth, email)
    row = (
        await owner.execute(
            select(OutboxEvent.payload, OutboxEvent.available_at).where(
                OutboxEvent.tenant_id == UUID(shop.id),
                OutboxEvent.payload["letter"].astext == "erased_soon",
            )
        )
    ).one()
    assert abs(row.available_at - until + timedelta(days=5)) < timedelta(minutes=1)

    async def warn() -> list[str]:
        """As the worker does when its day comes. What the owner has been sent since."""
        before = len(await subjects(auth, email))
        mailer = auth.worker._mailer
        await leaving.send_notice(base(auth), mailer, ORIGIN, UUID(shop.id), uuid4(), row.payload)
        return (await subjects(auth, email))[before:]

    assert await warn() == [f"Example Co will be erased on {until:%B} {until.day}"]
    await do(shop, "business/keep")
    assert await warn() == []
    await delete(shop)  # with a date and a warning of its own
    assert await warn() == []


async def test_only_owners_delete_keep_or_download(auth: Auth, shop: Shop) -> None:
    colleague, _, _ = await join(auth, shop, "admin")
    for path in ("business/delete", "business/keep", "business/download"):
        refused(await colleague.post(path, json=ME), 403, "not_allowed")
    stranger = await open_shop(auth)
    stranger.http.headers["X-Tenant-Id"] = shop.id
    for path in ("business/delete", "business/keep", "business/download"):
        refused(await stranger.http.post(path, json=ME), 404, "business_not_found")
    assert (await business(auth, shop)).status == "onboarding"


async def test_it_cannot_be_kept_once_the_days_are_over(auth: Auth, shop: Shop) -> None:
    await delete(shop)
    await over(auth, shop)
    refused(await shop.http.post("business/keep"), 409, "too_late")


async def test_one_being_deleted_does_not_stop_its_owner_starting_again(
    auth: Auth, admin: Admin, provider: MockBilling, shop: Shop
) -> None:
    assert not (await shop.get("tenants/may-add"))["allowed"]
    await delete(shop)
    assert (await shop.get("tenants/may-add"))["allowed"]
    await do(shop, "business/keep")
    await subscribe(shop, "premier")
    assert (await shop.get("tenants/may-add"))["allowed"]
    await suspend(admin, shop)
    assert not (await shop.get("tenants/may-add"))["allowed"]


# ----- Its plan -----


async def test_a_closed_business_is_not_charged_again(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    await subscribe(shop)
    email = await address(shop)
    await delete(shop)
    await auth.emails(email)
    assert paid(provider, shop)[1].ends_at is not None
    await do(shop, "business/keep")
    await auth.emails(email)
    assert paid(provider, shop)[1].ends_at is None
    assert not (await business(auth, shop)).renewal_stopped


async def test_a_plan_its_owner_had_cancelled_stays_cancelled(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    await subscribe(shop)
    assert (await shop.http.post("subscription/cancel")).status_code == 200
    await delete(shop)
    await auth.emails("nobody")
    await do(shop, "business/keep")
    await auth.emails("nobody")
    assert paid(provider, shop)[1].ends_at is not None


async def test_the_hourly_check_stops_a_plan_paid_for_meanwhile(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    link = await shop.http.post("subscription/checkout", json={"plan": "professional"})
    assert link.status_code == 200
    says_now(provider, shop, ends_at=None)
    await delete(shop)
    await payments.sync(base(auth), provider, UUID(shop.id))
    assert paid(provider, shop)[1].ends_at is not None


async def test_nobody_is_told_their_plan_ended_when_the_business_is_going(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    await subscribe(shop)
    await delete(shop)
    await auth.emails("nobody")
    says_now(provider, shop, status="ended")
    await payments.sync(base(auth), provider, UUID(shop.id))
    assert "Your subscription has ended" not in await subjects(auth, await address(shop))


# ----- Erasing -----


async def fill(auth: Auth, shop: Shop, line: Line) -> None:
    """Records of many kinds, on top of what the demonstration business starts with."""
    await give_number(line.database, shop.id, new_number())
    await take_cards(shop)
    await issued(shop)
    await connect_books(shop)
    await new_key(shop)
    await invite(shop, new_email())
    await ready(shop)
    await person(shop)
    await approve(shop, await newsletter(shop), 1)
    await auth.emails("nobody")
    tenant_id = UUID(shop.id)
    async with line.database.tenant_session(tenant_id) as session:
        owner_id = await session.scalar(select(Membership.user_id))
        assert owner_id
        await plant(session, tenant_id, owner_id)


async def test_everything_is_erased_and_nothing_of_anyone_else(
    auth: Auth,
    line: Line,
    cards: MockCardPayments,
    books: MockBooks,
    there: There,
    provider: MockBilling,
    owner: AsyncConnection,
) -> None:
    going, staying = await open_demo(auth), await open_demo(auth)
    for shop in (going, staying):
        await subscribe(shop, "premier")
        await fill(auth, shop, line)
    before, others = await count(owner, going.id), await count(owner, staying.id)
    ours = {t.name for t in Base.metadata.sorted_tables if "tenant_id" in t.columns}
    # A new table needs a row in tests/everything.py, so that this shows it is erased too.
    assert sorted(ours - set(before)) == []
    await delete(going)
    await auth.worker.clean_up()
    await auth.emails("nobody")
    assert (await count(owner, going.id))["customers"] == before["customers"]  # not yet

    await over(auth, going)
    await auth.worker.clean_up()
    await auth.emails("nobody")
    assert await count(owner, going.id) == Counter()
    now = await count(owner, staying.id)
    for changing in ("outbox_events", "audit_log"):
        assert now.pop(changing) >= others.pop(changing)
    assert now == others
    assert (await going.get("auth/me"))["businesses"] == []
    refused(await going.http.get("customers"), 404, "business_not_found")
    assert books.revoked


async def test_the_database_refuses_to_erase_a_business_early(auth: Auth, shop: Shop) -> None:
    async def ask() -> bool:
        async with base(auth).system_session() as session:
            return bool(await session.scalar(select(func.erase_business(UUID(shop.id)))))

    assert not await ask()
    await delete(shop)
    assert not await ask()
    await leaving.erase(base(auth), UUID(shop.id), billing=None, calendars=None, books=None)
    assert (await business(auth, shop)).status == "deleting"


async def test_erasing_waits_until_its_plan_is_sure_to_stop(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    await subscribe(shop)
    await delete(shop)
    await over(auth, shop)
    provider.down = True
    with pytest.raises(BillingError):
        await leaving.erase(base(auth), UUID(shop.id), billing=provider, calendars=None, books=None)
    with pytest.raises(LookupError):
        await leaving.erase(base(auth), UUID(shop.id), billing=None, calendars=None, books=None)
    assert (await business(auth, shop)).status == "deleting"
    provider.down = False
    await leaving.erase(base(auth), UUID(shop.id), billing=provider, calendars=None, books=None)
    assert paid(provider, shop)[1].ends_at is not None
    assert (await shop.get("auth/me"))["businesses"] == []


# ----- Downloading -----


async def unpack(shop: Shop) -> dict[str, bytes]:
    response = await do(shop, "business/download", 200, **ME)
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        return {name: archive.read(name) for name in archive.namelist()}


def sheet(files: dict[str, bytes], name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(files[f"{name}.csv"].decode())))


async def test_an_owner_downloads_everything_and_no_secrets(
    auth: Auth,
    line: Line,
    cards: MockCardPayments,
    books: MockBooks,
    there: There,
    provider: MockBilling,
    admin: Admin,
) -> None:
    demo, other = await open_demo(auth), await open_demo(auth)
    await subscribe(demo, "premier")
    await fill(auth, demo, line)
    secret = f"Only theirs {uuid4()}"
    created = await other.http.post("customers", json={"display_name": secret})
    assert created.status_code == 201, created.text
    formula = '=HYPERLINK("https://example.com")'
    await demo.http.post("customers", json={"display_name": formula})
    await suspend(admin, demo)  # still theirs to take

    files = await unpack(demo)
    customers = sheet(files, "customers")
    assert len(customers) == (await _rows(auth, demo, Customer))
    assert f"'{formula}" in [c["display_name"] for c in customers]
    assert [p["role"] for p in sheet(files, "team")] == ["owner"]
    assert {"messages.csv", "calls.csv", "billing_documents.csv", "README.txt"} <= set(files)
    [document] = [name for name in files if name.startswith("files/documents/")]
    assert ".." not in document and files[document] == NOTE
    everything = b"\n".join(files.values())
    assert secret.encode() not in everything
    assert other.id.encode() not in everything
    for private in (WHY, "SEALED-CREDENTIALS", "HASHED-PIN", "SECRET-HOOK"):
        assert private.encode() not in everything, private
    for name, hidden in HIDDEN.items():
        first = files[f"{name}.csv"].splitlines()[0].decode().split(",")
        assert not hidden & set(first), name
    refused(
        await demo.http.post("business/download", json={"password": "wrong password"}),
        403,
        "wrong_password",
    )


async def _rows(auth: Auth, shop: Shop, model: Any) -> int:
    async with base(auth).tenant_session(UUID(shop.id)) as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


SECRET = re.compile(r"token|hash|secret|credential|password|pin|sealed|key$|url$|lease")
# Named like a secret, and isn't one.
FINE = {
    ("audit_log", "target_id"),
    ("assistant_permissions", "tool_key"),
    ("automation_runs", "event_key"),
    ("business_profiles", "industry_key"),
    ("knowledge_documents", "sha256"),
    ("newsletters", "button_url"),
    ("subscriptions", "plan_key"),
    ("subscriptions", "next_plan_key"),
}


def test_every_table_is_downloaded_or_left_out_on_purpose() -> None:
    """A new table is included. If it holds a secret, this fails until the column is hidden."""
    ours = {t.name for t in Base.metadata.sorted_tables if "tenant_id" in t.columns}
    assert set(LEFT_OUT) | set(HIDDEN) <= ours
    assert {t.name for t in business_download.tables()} == ours - set(LEFT_OUT)
    for table in business_download.tables():
        for column in business_download.columns(table):
            suspicious = SECRET.search(column.name) and (table.name, column.name) not in FINE
            assert not suspicious, f"{table.name}.{column.name}"


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("=1+1", "'=1+1"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("-2+3", "'-2+3"),
        ("\t=1", "'\t=1"),
        ("+13125550199", "+13125550199"),
        ("-5.50", "-5.50"),
        ("Dana = friend", "Dana = friend"),
        (None, ""),
        (True, "yes"),
        ({"a": "é"}, '{"a": "é"}'),
        (datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC), "2027-01-02 03:04:05"),
    ],
)
def test_cells_are_shown_and_never_run(value: object, shown: str) -> None:
    assert cell(value) == shown


# ----- Deleting an account -----


async def test_someone_deletes_their_account(auth: Auth, shop: Shop) -> None:
    colleague, user_id, email = await join(auth, shop)
    made = await colleague.post("tasks", json={"title": "Call the supplier"})
    assert made.status_code == 201, made.text
    refused(
        await colleague.post("auth/delete-account", json={"password": "wrong password"}),
        403,
        "wrong_password",
    )
    other = auth.browser()
    assert (await login(other, email)).status_code == 204
    assert (await colleague.post("auth/delete-account", json=ME)).status_code == 204
    for browser, path in ((colleague, "auth/me"), (other, "me")):
        assert (await browser.get(path)).status_code == 401
    refused(await login(auth.browser(), email), 401, "invalid_credentials")
    assert (await subjects(auth, email))[-1] == "Your account was deleted"
    assert [p["email"] for p in (await shop.get("team"))["people"]] == [await address(shop)]
    assert len(await shop.get("tasks")) == 1  # the business's, not theirs
    async with base(auth).system_session() as session:
        user = await session.get_one(User, UUID(user_id))
        assert (user.status, user.full_name) == ("deleted", "Deleted account")
        assert email not in user.email
        for table in (
            "user_sessions",
            "email_tokens",
            "second_steps",
            "recovery_codes",
            "terms_agreements",
        ):
            left = await session.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"),  # noqa: S608
                {"id": UUID(user_id)},
            )
            assert left == 0, table
    # The address is free again.
    await auth.verified(auth.browser(), email)


async def test_the_only_owner_must_first_hand_over_or_delete(auth: Auth, shop: Shop) -> None:
    refusal = await shop.http.post("auth/delete-account", json=ME)
    refused(refusal, 409, "only_owner")
    assert "Example Co" in refusal.json()["detail"]
    assert await shop.get("business-profile")
    await delete(shop)
    assert (await shop.http.post("auth/delete-account", json=ME)).status_code == 204
    await over(auth, shop)
    await leaving.erase(base(auth), UUID(shop.id), billing=None, calendars=None, books=None)
    async with base(auth).tenant_session(UUID(shop.id)) as session:
        assert await session.scalar(select(Tenant.id)) is None


async def test_the_operators_account_cannot_be_deleted(admin: Admin) -> None:
    refused(await admin.http.post("auth/delete-account", json=ME), 409, "operator_account")
