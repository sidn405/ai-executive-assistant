"""Supplies: no order leaves without the owner's approval, and never one they didn't see."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.integrations.mock.billing import MockBilling
from app.models import AuditEntry, Supply, SupplyOrder
from app.services import outbox, plans, supplies
from app.services.outbox import enqueue_supply_order, queue_supplies
from app.services.supplies import next_day
from app.workers import outbox as worker_module
from tests.browser import Auth
from tests.phone import Line
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_documents import send

ADDRESS = {"street": "1 Example Way", "city": "Chicago", "region": "IL", "postal_code": "60601"}


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    saved = await shop.save(
        email="hello@example.com", phone="+13125550142", address=ADDRESS, display_name="Bright Co"
    )
    assert saved.status_code == 200, saved.text
    yield shop
    await shop.http.aclose()


def today() -> date:
    return datetime.now(ZoneInfo("America/Chicago")).date()


def new_address() -> str:
    return f"orders-{uuid4().hex[:10]}@example.com"


async def supplier(shop: Shop, by: str = "email", **more: Any) -> dict[str, Any]:
    contact = {
        "email": {"email": new_address()},
        "phone": {"phone": "312 555 0177"},
        "online": {"website": "shop.example.com"},
    }[by]
    body = {"name": f"Harbor {by}", "order_by": by, **contact, **more}
    made: dict[str, Any] = await send(shop, "POST", "supplies/suppliers", 201, **body)
    return made


async def supply(shop: Shop, of: dict[str, Any], name: str = "Towels", **more: Any) -> Any:
    body = {"supplier_id": of["id"], "name": name, "quantity": "2", **more}
    return await send(shop, "POST", "supplies/items", 201, **body)


async def order(shop: Shop, of: dict[str, Any], **more: Any) -> dict[str, Any]:
    body = {
        "supplier_id": of["id"],
        "lines": [{"name": "Towels", "quantity": "2.50", "unit": "cases"}],
        **more,
    }
    made: dict[str, Any] = await send(shop, "POST", "supplies/orders", 201, **body)
    return made


async def approve(shop: Shop, found: dict[str, Any], status: int = 200) -> Any:
    path = f"supplies/orders/{found['id']}/approve"
    return await send(shop, "POST", path, status, seen=found["seen"])


async def work(auth: Auth) -> None:
    while await auth.worker.run_once():
        pass


async def due_now(auth: Auth, line: Line, shop: Shop, day: date | None = None) -> None:
    """As if the day had come: the schedule is counted from `day`."""
    day = day or today()
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(
            update(Supply).where(Supply.every.is_not(None)).values(next_on=day, starts_on=day)
        )
    await supplies.prepare_due(
        line.database, UUID(shop.id), plans_on=auth.worker._billing is not None
    )


class Mailer:
    """Counts, where the development outbox would hide a repeat."""

    sent = 0

    async def send(self, **_: Any) -> None:
        self.sent += 1


def slowly(monkeypatch: pytest.MonkeyPatch, module: Any, name: str) -> None:
    """Gives something else the time to get in between."""
    original = getattr(module, name)

    async def slow(*args: Any, **more: Any) -> Any:
        await asyncio.sleep(0.2)
        return await original(*args, **more)

    monkeypatch.setattr(module, name, slow)


WEEKLY = {"every": "week", "every_count": 1}


def weekly() -> dict[str, Any]:
    return {**WEEKLY, "next_on": str(today() + timedelta(days=1))}


# Approval


async def test_an_email_order_goes_once_as_the_owner_saw_it(
    auth: Auth, line: Line, shop: Shop
) -> None:
    of = await supplier(shop, account_number="A-17", notes="Ask for a discount")
    found = await order(shop, of, note="Leave it at the back door.")
    assert (found["status"], found["source"], found["contact"]) == ("draft", "manual", of["email"])
    assert await auth.emails(of["email"]) == []  # nothing leaves while it waits
    approved = await approve(shop, found)
    assert (approved["status"], approved["seen"]) == ("queued", None)
    refused(
        await shop.http.post(f"supplies/orders/{found['id']}/approve", json={"seen": "x"}),
        409,
        "already_decided",
    )
    await work(auth)
    # The job again, as after a crash.
    again = Mailer()
    await supplies.send(line.database, again, UUID(shop.id), UUID(found["id"]), last_try=False)
    assert again.sent == 0
    [email] = await auth.emails(of["email"])
    assert (email["subject"], email["text"]) == (
        f"[MOCK] {found['email_subject']}",
        found["email_text"],
    )
    assert found["email_subject"] == "Order from Bright Co"
    for words in (
        "- Towels: 2.5 cases",
        "Leave it at the back door.",
        "Our account number with you: A-17",
        "Our address: 1 Example Way, Chicago, IL, 60601",
        "Our phone: (312) 555-0142",
    ):
        assert words in email["text"]
    assert "discount" not in email["text"]  # notes are for the business only
    [now] = await shop.get("supplies/orders")
    assert now["status"] == "ordered" and now["ordered_at"]
    assert now["email_text"] == found["email_text"]


@pytest.mark.parametrize("by", ["phone", "online"])
async def test_the_owner_places_other_orders_and_says_so(auth: Auth, shop: Shop, by: str) -> None:
    of = await supplier(shop, by, email=new_address())
    found = await order(shop, of)
    assert found["contact"] == {"phone": "+13125550177", "online": "https://shop.example.com"}[by]
    assert found["email_text"] is None
    done = await approve(shop, found)
    assert done["status"] == "ordered" and done["ordered_at"]
    assert await auth.emails(of["email"]) == []


async def test_only_an_owner_approves(auth: Auth, line: Line, shop: Shop) -> None:
    of = await supplier(shop)
    await set_membership(line.database, shop, role="admin")
    found = await order(shop, of)  # an admin prepares
    path = f"supplies/orders/{found['id']}"
    refused(
        await shop.http.post(f"{path}/approve", json={"seen": found["seen"]}), 403, "not_allowed"
    )
    assert await auth.emails(of["email"]) == []
    await send(shop, "POST", f"{path}/discard", 204)
    await set_membership(line.database, shop, role="member")
    for method, where in (("GET", "supplies"), ("GET", "supplies/orders"), ("POST", path)):
        assert (await shop.http.request(method, where)).status_code in (403, 405)


async def test_an_order_changed_since_it_was_read_is_not_approved(auth: Auth, shop: Shop) -> None:
    of = await supplier(shop)
    found = await order(shop, of)
    path = f"supplies/orders/{found['id']}"
    more = [{"name": "Towels", "quantity": "250"}]
    newer = await send(shop, "PUT", path, 200, lines=more)
    assert (await approve(shop, found, 409))["code"] == "order_changed"
    # The supplier's address counts too.
    moved = {"name": of["name"], "order_by": "email", "email": new_address()}
    await send(shop, "PUT", f"supplies/suppliers/{of['id']}", 200, **moved)
    assert (await approve(shop, newer, 409))["code"] == "order_changed"
    [latest] = await shop.get("supplies/orders")
    await approve(shop, latest)
    # Once approved, a later change of address moves nothing.
    await send(
        shop, "PUT", f"supplies/suppliers/{of['id']}", 200, **{**moved, "email": of["email"]}
    )
    assert len(await auth.emails(moved["email"])) == 1
    assert await auth.emails(of["email"]) == []
    refused(await shop.http.put(path, json={"lines": more}), 409, "already_decided")


async def test_a_link_is_part_of_what_was_seen(shop: Shop) -> None:
    of = await supplier(shop, "online")
    found = await order(shop, of)
    lines = [{**found["lines"][0], "link": "https://elsewhere.example.com"}]
    await send(shop, "PUT", f"supplies/orders/{found['id']}", 200, lines=lines)
    assert (await approve(shop, found, 409))["code"] == "order_changed"


async def test_a_discarded_order_is_never_sent(auth: Auth, line: Line, shop: Shop) -> None:
    of = await supplier(shop)
    found = await order(shop, of)
    await send(shop, "POST", f"supplies/orders/{found['id']}/discard", 204)
    assert (await approve(shop, found, 409))["code"] == "already_decided"
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await enqueue_supply_order(session, UUID(shop.id), UUID(found["id"]))
    assert await auth.emails(of["email"]) == []


async def test_the_database_refuses_an_order_nobody_approved(line: Line, shop: Shop) -> None:
    found = await order(shop, await supplier(shop))
    for values in (
        {"status": "queued"},
        {"status": "queued", "order_by": "email", "contact": "a@b.co", "subject": "x", "body": "x"},
        {"status": "ordered", "ordered_at": datetime.now(UTC)},
    ):
        with pytest.raises(IntegrityError):
            async with line.database.tenant_session(UUID(shop.id)) as session:
                await session.execute(
                    update(SupplyOrder).where(SupplyOrder.id == UUID(found["id"])).values(**values)
                )


async def test_two_approvals_at_once_send_one_order(auth: Auth, shop: Shop) -> None:
    of = await supplier(shop)
    found = await order(shop, of)
    path = f"supplies/orders/{found['id']}/approve"
    answers = await asyncio.gather(
        *(shop.http.post(path, json={"seen": found["seen"]}) for _ in range(3))
    )
    assert sorted(a.status_code for a in answers) == [200, 409, 409]
    assert len(await auth.emails(of["email"])) == 1


async def test_orders_by_email_have_a_daily_limit(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supplies, "EMAILS_PER_DAY", 1)
    slowly(monkeypatch, outbox, "enqueue_supply_order")
    of, calls = await supplier(shop), await supplier(shop, "phone")
    first, second = await order(shop, of), await order(shop, of)
    answers = await asyncio.gather(
        *(
            shop.http.post(f"supplies/orders/{o['id']}/approve", json={"seen": o["seen"]})
            for o in (first, second)
        )
    )
    assert sorted(a.status_code for a in answers) == [200, 429]
    await approve(shop, await order(shop, calls))  # the owner's own calls don't count


async def test_the_supplier_must_be_able_to_answer(shop: Shop) -> None:
    assert (await shop.save(email=None)).status_code == 200
    assert (await shop.get("supplies"))["can_email"] is False
    found = await order(shop, await supplier(shop))
    assert (await approve(shop, found, 409))["code"] == "email_needed"
    await approve(shop, await order(shop, await supplier(shop, "phone")))


async def test_one_that_cannot_be_sent_says_so(
    auth: Auth, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        async def send(self, **_: Any) -> None:
            raise RuntimeError("no")

    monkeypatch.setattr(worker_module, "MAX_ATTEMPTS", 1)
    monkeypatch.setattr(auth.worker, "_mailer", Broken())
    await approve(shop, await order(shop, await supplier(shop)))
    await work(auth)
    assert [o["status"] for o in await shop.get("supplies/orders")] == ["failed"]


# On a schedule


@pytest.mark.parametrize(
    ("every", "count", "start", "after", "expected"),
    [
        ("week", 2, "2027-01-04", "2027-01-04", "2027-01-18"),
        ("week", 2, "2027-01-04", "2027-02-01", "2027-02-15"),  # after a gap, still in step
        ("week", 1, "2027-01-04", "2027-01-01", "2027-01-04"),
        ("month", 1, "2027-01-31", "2027-01-31", "2027-02-28"),
        ("month", 1, "2027-01-31", "2027-02-28", "2027-03-31"),  # back to the 31st
        ("month", 3, "2027-11-15", "2027-11-15", "2028-02-15"),
    ],
)
def test_when_a_supply_comes_round(
    every: str, count: int, start: str, after: str, expected: str
) -> None:
    found = next_day(every, count, date.fromisoformat(start), date.fromisoformat(after))
    assert found == date.fromisoformat(expected)


async def test_what_is_due_is_prepared_and_waits(auth: Auth, line: Line, shop: Shop) -> None:
    paper, calls = await supplier(shop), await supplier(shop, "phone")
    await supply(shop, paper, "Towels", unit="cases", **weekly())
    await supply(shop, paper, "Soap", **weekly())
    await supply(shop, paper, "Buckets")  # only when asked for
    await supply(shop, calls, "Window cleaning", **weekly())
    await due_now(auth, line, shop)
    found = {o["supplier_name"]: o for o in await shop.get("supplies/orders")}
    assert {n: [x["name"] for x in o["lines"]] for n, o in found.items()} == {
        "Harbor email": ["Soap", "Towels"],
        "Harbor phone": ["Window cleaning"],
    }
    assert {(o["status"], o["source"]) for o in found.values()} == {("draft", "schedule")}
    assert await auth.emails(paper["email"]) == []  # prepared, not sent
    after = str(today() + timedelta(weeks=1))
    listed = (await shop.get("supplies"))["supplies"]
    assert {s["name"]: s["next_on"] for s in listed} == {
        "Soap": after, "Towels": after, "Window cleaning": after, "Buckets": None,
    }  # fmt: skip
    briefing = (await shop.get("dashboard/summary"))["briefing"]
    assert briefing["orders"] == 2
    # The job again, and then a week later with the first still undecided: nothing is doubled.
    await supplies.prepare_due(line.database, UUID(shop.id), plans_on=False)
    await due_now(auth, line, shop)
    assert len(await shop.get("supplies/orders")) == 2
    await approve(shop, found["Harbor email"])
    await due_now(auth, line, shop)
    waiting = [o for o in await shop.get("supplies/orders") if o["status"] == "draft"]
    assert sorted(o["supplier_name"] for o in waiting) == ["Harbor email", "Harbor phone"]


async def test_two_jobs_at_once_prepare_one_order(
    line: Line, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await supply(shop, await supplier(shop), **weekly())
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Supply).values(next_on=today(), starts_on=today()))
    slowly(monkeypatch, supplies, "suppliers")
    await asyncio.gather(
        *(supplies.prepare_due(line.database, UUID(shop.id), plans_on=False) for _ in range(3))
    )
    assert len(await shop.get("supplies/orders")) == 1


async def test_the_sweep_goes_by_each_business_s_own_day(
    line: Line, shop: Shop, owner: AsyncConnection
) -> None:
    await supply(shop, await supplier(shop), **weekly())
    day = date(2027, 1, 6)
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Supply).values(next_on=day, starts_on=day))

    async def swept(at: datetime) -> int:
        async with line.database.system_session() as session:
            await queue_supplies(session, at)
        query = "SELECT count(*) FROM outbox_events WHERE kind = 'supplies_due' AND tenant_id = :id"
        return int(await owner.scalar(text(query), {"id": UUID(shop.id)}) or 0)

    assert await swept(datetime(2027, 1, 6, 5, 59, tzinfo=UTC)) == 0  # still the 5th in Chicago
    assert await swept(datetime(2027, 1, 6, 6, 0, tzinfo=UTC)) == 1
    assert await swept(datetime(2027, 1, 6, 20, 0, tzinfo=UTC)) == 1  # once a day
    assert await swept(datetime(2027, 1, 7, 6, 0, tzinfo=UTC)) == 2  # if it is still due


async def test_the_worker_prepares_them(auth: Auth, line: Line, shop: Shop) -> None:
    await supply(shop, await supplier(shop), **weekly())
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Supply).values(next_on=today(), starts_on=today()))
    await auth.worker.queue_supplies()
    await work(auth)
    assert len(await shop.get("supplies/orders")) == 1


# The list


async def test_what_cannot_work_is_refused(shop: Shop) -> None:
    for by in ("email", "phone", "online"):
        answer = await shop.http.post("supplies/suppliers", json={"name": "X", "order_by": by})
        assert answer.status_code == 422
    of = await supplier(shop)
    base = {"supplier_id": of["id"], "name": "Soap"}
    for bad in (
        {"every": "week"},
        {**WEEKLY},
        {"next_on": "2030-01-01"},
        {**weekly(), "every_count": 0},
        {"quantity": "0"},
        {"link": "javascript:alert(1)"},
    ):
        assert (await shop.http.post("supplies/items", json=base | bad)).status_code == 422, bad
    late = {**weekly(), "next_on": str(today())}
    refused(await shop.http.post("supplies/items", json=base | late), 422, "day_passed")
    empty = {"supplier_id": of["id"], "lines": []}
    assert (await shop.http.post("supplies/orders", json=empty)).status_code == 422


async def test_changing_a_supply_keeps_its_days(auth: Auth, line: Line, shop: Shop) -> None:
    of = await supplier(shop)
    made = await supply(shop, of, every="month", every_count=1, next_on="2099-02-28")
    start = date(2099, 1, 31)
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Supply).values(starts_on=start))
    body = {k: v for k, v in made.items() if k != "id"}
    path = f"supplies/items/{made['id']}"

    async def starts() -> date | None:
        async with line.database.tenant_session(UUID(shop.id)) as session:
            return await session.scalar(select(Supply.starts_on))

    await send(shop, "PUT", path, 200, **{**body, "name": "Better soap"})
    assert await starts() == start  # still on the 31st
    await send(shop, "PUT", path, 200, **{**body, "next_on": "2099-03-10"})
    assert await starts() == date(2099, 3, 10)
    off = {**body, "every": None, "every_count": None, "next_on": None}
    assert (await send(shop, "PUT", path, 200, **off))["next_on"] is None
    assert await starts() is None


async def test_deleting_keeps_past_orders(shop: Shop) -> None:
    of = await supplier(shop, "phone")
    item = await supply(shop, of)
    lines = [{"supply_id": item["id"], "name": "Towels", "quantity": "1"}]
    found = await order(shop, of, lines=lines)
    path = f"supplies/suppliers/{of['id']}"
    refused(await shop.http.delete(path), 409, "order_waiting")
    await approve(shop, found)
    await send(shop, "DELETE", path, 204)
    [kept] = await shop.get("supplies/orders")
    assert (kept["supplier_id"], kept["supplier_name"]) == (None, "Harbor phone")
    assert [(x["supply_id"], x["name"]) for x in kept["lines"]] == [(None, "Towels")]
    assert (await shop.get("supplies"))["supplies"] == []


async def test_there_are_limits(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    of = await supplier(shop)
    await supply(shop, of)
    await order(shop, of)
    for name in ("MOST_SUPPLIERS", "MOST_SUPPLIES", "WAITING_MOST"):
        monkeypatch.setattr(supplies, name, 1)
    lines = [{"name": "Soap", "quantity": "1"}]
    for path, body in (
        ("suppliers", {"name": "X", "order_by": "phone", "phone": "3125550100"}),
        ("items", {"supplier_id": of["id"], "name": "Soap"}),
        ("orders", {"supplier_id": of["id"], "lines": lines}),
    ):
        refused(await shop.http.post(f"supplies/{path}", json=body), 409, "too_many")


async def test_another_business_sees_and_uses_none_of_it(auth: Auth, shop: Shop) -> None:
    other = await open_shop(auth)
    of = await supplier(shop)
    item, found = await supply(shop, of), await order(shop, of)
    seen = await other.get("supplies")
    assert (seen["suppliers"], seen["supplies"], await other.get("supplies/orders")) == ([], [], [])
    lines = [{"name": "Soap", "quantity": "1"}]
    for method, path, body in (
        ("DELETE", f"suppliers/{of['id']}", None),
        ("DELETE", f"items/{item['id']}", None),
        ("POST", "items", {"supplier_id": of["id"], "name": "Soap"}),
        ("POST", "orders", {"supplier_id": of["id"], "lines": lines}),
        ("PUT", f"orders/{found['id']}", {"lines": lines}),
        ("POST", f"orders/{found['id']}/discard", None),
        ("POST", f"orders/{found['id']}/approve", {"seen": found["seen"]}),
    ):
        answer = await other.http.request(method, f"supplies/{path}", json=body)
        refused(answer, 404, "not_found")
    # A supply of another business, named on an order, is kept as words only.
    theirs = await supplier(other, "phone")
    named = [{"supply_id": item["id"], "name": "Soap", "quantity": "1"}]
    assert (await order(other, theirs, lines=named))["lines"][0]["supply_id"] is None
    await other.http.aclose()


async def test_only_executive_and_premier_have_them(auth: Auth, line: Line, shop: Shop) -> None:
    auth.app.state.resources.billing = auth.worker._billing = MockBilling()

    async def put_on(plan: str) -> None:
        await plans.set_plan(line.database, tenant_id=UUID(shop.id), plan_key=plan, reason="A test")

    await put_on("professional")
    found = await shop.get("supplies")
    assert (found["included"], found["plans"]) == (False, ["Executive", "Premier"])
    body = {"name": "X", "order_by": "phone", "phone": "3125550100"}
    refused(await shop.http.post("supplies/suppliers", json=body), 402, "plan_no_supplies")
    for plan in ("executive", "premier"):
        await put_on(plan)
        of = await supplier(shop)
    item, waiting = await supply(shop, of, **weekly()), await order(shop, of)
    # A smaller plan later: it all stays, but nothing is prepared or sent.
    await put_on("professional")
    await due_now(auth, line, shop)
    assert len(await shop.get("supplies/orders")) == 1
    assert (await approve(shop, waiting, 402))["code"] == "plan_no_supplies"
    for method, path, more in (
        ("PUT", f"suppliers/{of['id']}", body),
        ("POST", "items", {"supplier_id": of["id"], "name": "Soap"}),
        ("PUT", f"items/{item['id']}", {"supplier_id": of["id"], "name": "Soap"}),
        ("POST", "orders", {"supplier_id": of["id"], "lines": [{"name": "S", "quantity": "1"}]}),
        ("PUT", f"orders/{waiting['id']}", {"lines": [{"name": "S", "quantity": "1"}]}),
    ):
        answer = await shop.http.request(method, f"supplies/{path}", json=more)
        refused(answer, 402, "plan_no_supplies")
    await send(shop, "POST", f"supplies/orders/{waiting['id']}/discard", 204)
    await put_on("premier")
    await supplies.prepare_due(line.database, UUID(shop.id), plans_on=True)
    assert [o["status"] for o in await shop.get("supplies/orders")] == ["draft", "discarded"]


async def test_the_log_holds_no_names_or_addresses(line: Line, shop: Shop) -> None:
    of = await supplier(shop, name="Secret Paper", notes="Secret")
    await supply(shop, of, "Secret soap")
    await approve(shop, await order(shop, of, note="Secret"))
    async with line.database.tenant_session(UUID(shop.id)) as session:
        entries = (
            await session.scalars(
                select(AuditEntry).where(
                    AuditEntry.target_type.in_(("supplier", "supply", "supply_order"))
                )
            )
        ).all()
    assert {e.action for e in entries} == {
        "supplier.create", "supply.create", "supply_order.create", "supply_order.approve",
    }  # fmt: skip
    written = str([e.changes for e in entries])
    assert "Secret" not in written and of["email"] not in written
