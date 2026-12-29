"""Appointments: free times from stored records, and one booking per time, however many ask."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from app.database import Database
from app.errors import AppError
from app.integrations.ports import ModelReply
from app.models import Appointment, AuditEntry, BusinessClosure, BusinessHours
from app.services import appointments, outbox
from app.services.calls import CallerLine, lock_times
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.database import TestDatabaseSettings
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import call, call_emails, summarised

CHICAGO = ZoneInfo("America/Chicago")
# A Monday when the demo business is open 08:00 to 18:00, far enough ahead to be bookable.
MONDAY = date(2027, 1, 4)
NOW = datetime(2027, 1, 1, 12, tzinfo=CHICAGO)
TWO_HOURS = timedelta(hours=2)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def number(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
async def wide(migrated: TestDatabaseSettings) -> AsyncIterator[Database]:
    """Enough connections for fifty callers at once."""
    database = Database(migrated.app_url, pool_size=50, max_overflow=0)
    yield database
    await database.close()


def at(hour: int, minute: int = 0, day: date = MONDAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=CHICAGO)


async def hold(database: Database, tenant: str, start: datetime, **extra: Any) -> str:
    try:
        async with CallerLine(database, UUID(tenant)).open("member") as access:
            await appointments.book(
                access,
                title="Standard home clean",
                starts_at=start,
                length=TWO_HOURS,
                status="pending",
                source="assistant",
                **extra,
            )
    except AppError as refused:
        return refused.code
    return "held"


async def test_fifty_callers_asking_for_one_time_get_one_booking(
    wide: Database, demo: Shop
) -> None:
    results = await asyncio.gather(*(hold(wide, demo.id, at(10)) for _ in range(50)))
    assert sorted(set(results)) == ["held", "time_taken"]
    assert results.count("held") == 1
    # Again where earlier ones were cancelled, as the table looks after a while.
    for _ in range(3):
        async with wide.tenant_session(UUID(demo.id)) as session:
            await session.execute(update(Appointment).values(status="cancelled"))
        results = await asyncio.gather(*(hold(wide, demo.id, at(10)) for _ in range(50)))
        assert (results.count("held"), results.count("time_taken")) == (1, 49)
    # Times that only overlap are refused too; the next free one is not.
    starts = [at(9), at(11, 30), at(8, 30), at(11, 59)]
    assert await asyncio.gather(*(hold(wide, demo.id, s) for s in starts)) == ["time_taken"] * 4
    assert await hold(wide, demo.id, at(12)) == "held"


async def test_whatever_changes_appointments_waits_its_turn(wide: Database, demo: Shop) -> None:
    for hour in (8, 12, 16):
        assert await hold(wide, demo.id, at(hour)) == "held"
    async with wide.tenant_session(UUID(demo.id)) as session:
        ids = list(await session.scalars(select(Appointment.id).order_by(Appointment.starts_at)))

    async def change(what: Callable[..., Awaitable[None]], *given: Any) -> None:
        async with CallerLine(wide, UUID(demo.id)).open("member") as access:
            await what(access, *given)

    async with wide.tenant_session(UUID(demo.id)) as session:
        await lock_times(session, UUID(demo.id))
        waiting = [
            asyncio.create_task(work)
            for work in (
                hold(wide, demo.id, at(20)),
                change(appointments.update, ids[0], {"starts_at": at(6)}),
                change(appointments.decide, ids[1], "approved"),
                change(appointments.cancel, ids[2]),
            )
        ]
        done, _ = await asyncio.wait(waiting, timeout=0.5)
        assert not done
    await asyncio.gather(*waiting)


async def free(database: Database, shop: Shop, day: date, now: datetime = NOW) -> list[datetime]:
    async with CallerLine(database, UUID(shop.id)).open("member") as access:
        return await appointments.free_times(access, TWO_HOURS, day, 1, now)


async def settings(shop: Shop, buffer: int = 0, ahead: int = 30) -> None:
    body = {"buffer_minutes": buffer, "booking_days_ahead": ahead}
    response = await shop.http.put("appointments/settings", json=body)
    assert response.status_code == 200, response.text


async def test_free_times_come_from_hours_lengths_buffers_and_held_times(
    wide: Database, demo: Shop
) -> None:
    every_half_hour = [at(8) + timedelta(minutes=30 * i) for i in range(17)]
    assert await free(wide, demo, MONDAY) == every_half_hour  # 08:00 to 16:00, ending by 18:00
    assert await hold(wide, demo.id, at(10)) == "held"
    taken = await free(wide, demo, MONDAY)
    assert at(8) in taken and at(12) in taken
    assert not {at(8, 30), at(10), at(11, 30)} & set(taken)
    # A buffer keeps time free after each appointment, for those booked from now on.
    await settings(demo, buffer=30)
    assert at(8) not in await free(wide, demo, MONDAY)  # it would run into 10:00 with its buffer
    assert await hold(wide, demo.id, at(12)) == "held"  # 10:00 kept its own: none
    after = await free(wide, demo, MONDAY)
    assert (at(14) in after, at(14, 30) in after) == (False, True)
    # Saturday's shorter hours, Sunday closed, a closure, notice and the booking window.
    saturday, sunday, tuesday = (MONDAY + timedelta(days=d) for d in (5, 6, 1))
    assert len(await free(wide, demo, saturday)) == 7  # 09:00 to 12:00
    assert await free(wide, demo, sunday) == []
    assert (await free(wide, demo, tuesday, at(9, 10, tuesday)))[0] == at(10, 30, tuesday)
    async with wide.tenant_session(UUID(demo.id)) as session:
        session.add(BusinessClosure(tenant_id=UUID(demo.id), starts_on=tuesday, ends_on=tuesday))
    assert await free(wide, demo, tuesday) == []
    await settings(demo, ahead=2)
    assert await free(wide, demo, MONDAY) == []  # 3 days after NOW


async def test_hours_past_midnight_give_times_after_midnight(wide: Database, demo: Shop) -> None:
    friday = MONDAY + timedelta(days=4)
    async with wide.tenant_session(UUID(demo.id)) as session:
        session.add(
            BusinessHours(
                tenant_id=UUID(demo.id), weekday=4, opens_at=at(20).time(), closes_at=at(2).time()
            )
        )
    late = await free(wide, demo, friday)
    assert late[-1] == at(0, day=friday + timedelta(days=1))  # ends at 02:00
    async with CallerLine(wide, UUID(demo.id)).open("member") as access:
        assert await appointments.is_free(access, late[-1], TWO_HOURS, NOW)
        assert not await appointments.is_free(
            access, late[-1] + timedelta(minutes=30), TWO_HOURS, NOW
        )


def next_monday() -> date:
    """Soon enough to be bookable by the real clock, late enough to be free all day."""
    today = datetime.now(CHICAGO).date()
    days = (0 - today.weekday()) % 7
    return today + timedelta(days=days if days >= 2 else days + 7)


def told(model: Any, step: int) -> dict[str, Any]:
    """What the model was told after its tool call at `step`."""
    result = model.requests[step + 1].messages[-1]["content"][-1]
    told: dict[str, Any] = {"error": result["is_error"]} | json.loads(result["content"])
    return told


def holding(day: date, hour: int, service: str = "Standard home clean") -> ModelReply:
    return uses("hold_appointment", service=service, start=f"Monday {day} {hour:02}:00")


async def test_the_assistant_offers_free_times_and_holds_one_for_the_owner(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    day = next_monday()
    model = use_model(
        auth,
        uses("find_free_times", service="standard home clean", from_date=str(day)),
        holding(day, 10),
        says("I've held Monday at ten. The owner will confirm it."),
        summarised(owner_decisions=[{"kind": "booking", "details": "A clean on Monday at ten."}]),
    )
    await call(line, number, "Can I book a clean on Monday at ten?")
    offered = told(model, 0)
    assert offered["free_start_times"][0] == {"day": f"Monday {day}", "starts": ["08:00 to 16:00"]}
    assert told(model, 1)["held"] is True and "not confirmed" in told(model, 1)["status"]
    [email] = await call_emails(auth, line, demo)
    when = f"{at(10, day=day):%A %B %-d}, 10:00 AM"
    assert f"- Standard home clean, {when}" in email["text"]
    assert "/calendar" in email["text"]
    # The held time is the decision: no second "booking" request for the same thing.
    assert await demo.get("approvals?status=pending") == []
    [held] = await demo.get("appointments")
    [dana] = await demo.get("customers")
    assert (held["status"], held["source"], held["customer_id"]) == (
        "pending",
        "assistant",
        dana["id"],
    )
    assert (held["title"], held["service_name"]) == ("Standard home clean",) * 2
    assert datetime.fromisoformat(held["starts_at"]) == at(10, day=day)
    assert datetime.fromisoformat(held["ends_at"]) == at(12, day=day)
    assert held["call_id"]
    path = f"appointments/{held['id']}/decision"
    confirmed = await demo.http.post(path, json={"decision": "approved"})
    assert confirmed.json()["status"] == "confirmed"
    refused(await demo.http.post(path, json={"decision": "declined"}), 409, "already_decided")
    async with line.database.tenant_session(UUID(demo.id)) as session:
        logged = (
            await session.execute(
                select(AuditEntry.action, AuditEntry.actor_type)
                .where(AuditEntry.target_type == "appointment")
                .order_by(AuditEntry.id)
            )
        ).all()
    assert [tuple(r) for r in logged] == [
        ("appointment.create", "assistant"),
        ("appointment.decide", "user"),
    ]


async def test_the_assistant_holds_only_free_times_and_two_a_call(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    day = next_monday()
    model = use_model(
        auth,
        holding(day, 10),
        holding(day, 11),  # overlaps the first
        holding(day, 7),  # before opening
        holding(day, 12, service="Office cleaning"),  # no length on record
        says("Ten is held."),
        holding(day, 12),
        holding(day, 14),  # a third
        says("Twelve is held."),
        summarised(owner_decisions=[]),
    )
    await call(line, number, "Book me in.", "And another, please.")
    results = [told(model, step) for step in (0, 1, 2, 3, 5, 6)]
    assert [r["held"] for r in results] == [True, False, False, False, True, False]
    assert "not free" in results[1]["note"] and "not free" in results[2]["note"]
    assert "length is not on record" in results[3]["note"]
    assert "already holds 2" in results[5]["note"]
    assert len(await demo.get("appointments")) == 2


async def test_a_test_conversation_holds_nothing(auth: Auth, demo: Shop) -> None:
    day = next_monday()
    model = use_model(auth, holding(day, 10), says("That time is free."))
    await ask(demo, await new_chat(demo), "Book me Monday at ten")
    assert told(model, 0)["held"] is False and "nothing was held" in told(model, 0)["test_only"]
    assert await demo.get("appointments") == []


async def test_holding_can_be_switched_off(auth: Auth, line: Line, demo: Shop, number: str) -> None:
    body = {"permissions": {"hold_appointment": "deny"}}
    assert (await demo.http.put("assistant/permissions", json=body)).status_code == 200
    model = use_model(auth, holding(next_monday(), 10), says("I'll ask."), summarised())
    await call(line, number, "Book me in.")
    assert "hold_appointment" not in [t.name for t in model.requests[0].tools]
    assert "find_free_times" in [t.name for t in model.requests[0].tools]
    assert "not allowed" in model.requests[1].messages[-1]["content"][-1]["content"]
    assert await demo.get("appointments") == []


async def send(shop: Shop, method: str, path: str, status: int, **body: Any) -> Any:
    response = await shop.http.request(method, path, json=body or None)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


async def standard(shop: Shop) -> str:
    services = await shop.get("services")
    return next(s["id"] for s in services if s["name"] == "Standard home clean")  # type: ignore[no-any-return]


async def test_the_owner_books_moves_and_cancels_appointments(demo: Shop) -> None:
    day = next_monday()
    clean = await standard(demo)
    made = await send(
        demo,
        "POST",
        "appointments",
        201,
        service_id=clean,
        starts_at=at(13, day=day).isoformat(),
        notes="Gate code 0000",
    )
    assert (made["title"], made["status"], made["source"]) == (
        "Standard home clean",
        "confirmed",
        "manual",
    )
    assert datetime.fromisoformat(made["ends_at"]) == at(15, day=day)  # the service's length
    # An owner may book outside opening hours, but never on top of another appointment.
    late = await send(
        demo,
        "POST",
        "appointments",
        201,
        title="Key drop-off",
        minutes=15,
        starts_at=at(19, day=day).isoformat(),
    )
    overlapping = {"title": "Quote visit", "minutes": 60, "starts_at": at(14, 30, day).isoformat()}
    refused(await demo.http.post("appointments", json=overlapping), 409, "time_taken")
    path = f"appointments/{made['id']}"
    refused(
        await demo.http.patch(path, json={"starts_at": at(18, 30, day).isoformat()}),
        409,
        "time_taken",
    )  # would run into the drop-off
    moved = await send(demo, "PATCH", path, 200, starts_at=at(9, day=day).isoformat())
    assert datetime.fromisoformat(moved["ends_at"]) == at(11, day=day)
    await send(demo, "POST", "appointments", 201, **overlapping)  # 14:30 is free now
    cancelled = await send(demo, "POST", f"appointments/{late['id']}/cancel", 200)
    assert cancelled["status"] == "cancelled"
    refused(await demo.http.post(f"appointments/{late['id']}/cancel"), 409, "not_active")
    again = {"title": "Key drop-off", "minutes": 15, "starts_at": at(19, day=day).isoformat()}
    await send(demo, "POST", "appointments", 201, **again)  # the cancelled one's time is free
    refused(
        await demo.http.patch(f"appointments/{late['id']}", json={"title": "Back"}),
        409,
        "not_active",
    )
    refused(
        await demo.http.post(f"{path}/decision", json={"decision": "declined"}),
        409,
        "already_decided",
    )  # only held ones wait for a decision
    since = at(0, day=day).isoformat().replace("+", "%2B")
    listed = await demo.get(f"appointments?status=confirmed&starts_from={since}")
    assert [a["title"] for a in listed] == ["Standard home clean", "Quote visit", "Key drop-off"]


async def test_declining_a_held_time_frees_it(wide: Database, demo: Shop) -> None:
    day = next_monday()
    assert await hold(wide, demo.id, at(10, day=day)) == "held"
    [held] = await demo.get("appointments")
    taken = {"title": "Other", "minutes": 30, "starts_at": at(11, day=day).isoformat()}
    refused(await demo.http.post("appointments", json=taken), 409, "time_taken")
    declined = await send(
        demo, "POST", f"appointments/{held['id']}/decision", 200, decision="declined"
    )
    assert declined["status"] == "declined" and declined["decided_at"]
    await send(demo, "POST", "appointments", 201, **taken)


async def test_bad_appointments_are_refused(demo: Shop) -> None:
    start = at(10, day=next_monday()).isoformat()
    office = next(s["id"] for s in await demo.get("services") if s["name"] == "Office cleaning")
    for body, code in (
        ({"title": "A", "minutes": 30, "starts_at": "2027-01-04T10:00:00"}, "validation_failed"),
        ({"title": "A", "minutes": 4, "starts_at": start}, "validation_failed"),
        ({"title": "A", "minutes": 1441, "starts_at": start}, "validation_failed"),
        ({"title": "", "minutes": 30, "starts_at": start}, "validation_failed"),
        (
            {"title": "A", "minutes": 30, "starts_at": start, "status": "pending"},
            "validation_failed",
        ),
        ({"title": "A", "starts_at": start}, "length_needed"),
        ({"minutes": 30, "starts_at": start}, "title_needed"),
        ({"service_id": office, "starts_at": start}, "length_needed"),
    ):
        refused(await demo.http.post("appointments", json=body), 422, code)
    for body in (
        {"buffer_minutes": 241, "booking_days_ahead": 30},
        {"buffer_minutes": 0, "booking_days_ahead": 0},
        {"buffer_minutes": 0},
    ):
        refused(await demo.http.put("appointments/settings", json=body), 422, "validation_failed")


async def test_appointments_stay_with_owners_admins_and_their_business(
    auth: Auth, line: Line, demo: Shop
) -> None:
    start = at(10, day=next_monday()).isoformat()
    made = await send(
        demo, "POST", "appointments", 201, title="Private", minutes=30, starts_at=start
    )
    other = await open_demo(auth)
    theirs = (await send(other, "POST", "customers", 201, display_name="Theirs"))["id"]
    try:
        assert await other.get("appointments") == []
        for method, path, body in (
            ("PATCH", f"appointments/{made['id']}", {"title": "Mine"}),
            ("POST", f"appointments/{made['id']}/cancel", None),
            ("POST", f"appointments/{made['id']}/decision", {"decision": "approved"}),
        ):
            refused(await other.http.request(method, path, json=body), 404, "not_found")
        # Their business has its own diary: the same time is free there.
        await send(other, "POST", "appointments", 201, title="Theirs", minutes=30, starts_at=start)
        mine = {"title": "A", "minutes": 30, "starts_at": at(15).isoformat(), "customer_id": theirs}
        refused(await demo.http.post("appointments", json=mine), 404, "not_found")
    finally:
        await other.http.aclose()
    await set_membership(line.database, demo, role="member")
    for method, path in (
        ("GET", "appointments"),
        ("GET", "appointments/settings"),
        ("POST", f"appointments/{made['id']}/cancel"),
    ):
        refused(await demo.http.request(method, path), 403, "not_allowed")
    assert (await demo.get("dashboard/summary"))["appointments"] is None


async def test_settings_are_saved_and_audited(line: Line, demo: Shop) -> None:
    assert await demo.get("appointments/settings") == {
        "buffer_minutes": 0,
        "booking_days_ahead": 30,
    }
    await settings(demo, buffer=15, ahead=60)
    await settings(demo, buffer=15, ahead=60)  # no change, nothing logged
    assert await demo.get("appointments/settings") == {
        "buffer_minutes": 15,
        "booking_days_ahead": 60,
    }
    async with line.database.tenant_session(UUID(demo.id)) as session:
        logged = (
            await session.scalars(
                select(AuditEntry.changes).where(AuditEntry.action == "business.booking_settings")
            )
        ).all()
    assert logged == [{"buffer_minutes": 15, "booking_days_ahead": 60}]


async def test_a_merge_moves_appointments(demo: Shop) -> None:
    keep, other = [
        (await send(demo, "POST", "customers", 201, display_name=n))["id"]
        for n in ("Sam", "Samuel")
    ]
    made = await send(
        demo,
        "POST",
        "appointments",
        201,
        title="Visit",
        minutes=30,
        starts_at=at(10, day=next_monday()).isoformat(),
        customer_id=other,
    )
    await send(demo, "POST", f"customers/{keep}/merge", 200, other_id=other)
    assert [a["id"] for a in await demo.get(f"appointments?customer_id={keep}")] == [made["id"]]


async def test_the_dashboard_counts_waiting_and_confirmed_appointments(
    wide: Database, demo: Shop
) -> None:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    for hours, minutes in ((1, 30), (2, 30), (24 * 10, 30)):  # soon, soon, and beyond a week
        start = now + timedelta(hours=hours)
        await send(
            demo,
            "POST",
            "appointments",
            201,
            title="Visit",
            minutes=minutes,
            starts_at=start.isoformat(),
        )
    past = now - timedelta(hours=3)
    await send(
        demo, "POST", "appointments", 201, title="Done", minutes=30, starts_at=past.isoformat()
    )
    assert await hold(wide, demo.id, now + timedelta(days=2)) == "held"
    assert await hold(wide, demo.id, now - timedelta(days=2)) == "held"  # gone by, not waiting
    figures = (await demo.get("dashboard/summary"))["appointments"]
    assert (figures["waiting"], figures["next_7_days"]) == (1, 2)
    assert figures["today"] in (0, 1, 2)  # depends on how close it is to midnight in Chicago
