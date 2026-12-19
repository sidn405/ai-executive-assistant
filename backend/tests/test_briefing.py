"""The owners' morning email: once a day, at their time, from stored records only."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models import (
    Appointment,
    ApprovalRequest,
    Call,
    CallSummary,
    Membership,
    PhoneNumber,
    Task,
)
from app.services import briefing
from app.services.outbox import queue_briefings
from tests.browser import Auth
from tests.phone import Line
from tests.shop import Shop, open_shop

# A Wednesday in winter; Chicago is six hours behind.
SEVEN = datetime(2027, 1, 6, 13, tzinfo=UTC)
TODAY = SEVEN.date()


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    assert (await shop.save(briefing_at="07:00")).status_code == 200
    yield shop
    await shop.http.aclose()


class Outbox:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, **email: Any) -> None:
        self.sent.append(email)


async def add(line: Line, shop: Shop, *rows: Any) -> None:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        for row in rows:
            row.tenant_id = UUID(shop.id)
            session.add(row)
            await session.flush()


async def me(shop: Shop) -> tuple[UUID, str]:
    user = await shop.get("auth/me")
    return UUID(user["id"]), user["email"]


async def brief(line: Line, shop: Shop, now: datetime = SEVEN) -> list[dict[str, Any]]:
    outbox = Outbox()
    user_id, _ = await me(shop)
    await briefing.send(
        line.database, outbox, "https://app.example", UUID(shop.id), user_id, TODAY, now=now
    )
    return outbox.sent


async def count(owner: AsyncConnection, shop: Shop) -> int:
    found = await owner.scalar(
        text("SELECT count(*) FROM outbox_events WHERE kind = 'briefing' AND tenant_id = :id"),
        {"id": UUID(shop.id)},
    )
    return int(found or 0)


async def queued(line: Line, at: datetime) -> int:
    async with line.database.system_session() as session:
        return await queue_briefings(session, at)


def visit(title: str, starts: datetime, status: str = "confirmed", **extra: Any) -> Appointment:
    ends = starts + timedelta(hours=1)
    return Appointment(
        title=title,
        starts_at=starts,
        ends_at=ends,
        held_until=ends,
        status=status,
        source="manual",
        **extra,
    )


async def test_it_lists_the_day_in_the_business_time_zone(line: Line, shop: Shop) -> None:
    response = await shop.http.post("customers", json={"display_name": "Dana Reyes"})
    dana = UUID(response.json()["id"])
    midnight = SEVEN - timedelta(hours=7)
    await add(
        line,
        shop,
        visit("Deep clean", SEVEN + timedelta(hours=3), customer_id=dana),
        visit("Late job", midnight + timedelta(hours=23)),  # tomorrow already, in UTC
        visit("First thing", midnight),
        visit("Yesterday", midnight - timedelta(hours=1)),
        visit("Tomorrow", midnight + timedelta(hours=24)),
        visit("Called off", SEVEN + timedelta(hours=6), "cancelled"),
        visit("Held", SEVEN + timedelta(hours=30), "pending"),
        visit("Held, past", SEVEN - timedelta(hours=30), "pending"),
        Task(title="Order\nsupplies", source="manual", due_at=SEVEN - timedelta(days=1)),
        Task(
            title="Call Dana", source="manual", due_at=SEVEN + timedelta(hours=2), customer_id=dana
        ),
        Task(title="Done", source="manual", due_at=SEVEN, done_at=SEVEN),
        Task(title="Next day", source="manual", due_at=midnight + timedelta(hours=24)),
        Task(title="Some time", source="manual"),
        ApprovalRequest(kind="other", details="Discount?"),
        ApprovalRequest(kind="other", details="Old", status="declined"),
    )
    [email] = await brief(line, shop)
    assert email["to"] == (await me(shop))[1]
    assert email["subject"] == "Your briefing for Wednesday, January 6"
    body = email["text"]
    assert (
        "Today's appointments (3):\n"
        "- 12:00 AM: First thing\n"
        "- 10:00 AM: Deep clean (Dana Reyes)\n"
        "- 11:00 PM: Late job\n"
    ) in body
    assert "Overdue tasks (1):\n- was due Tue Jan 5, 7:00 AM: Order supplies\n" in body
    assert "Tasks due today (1):\n- 9:00 AM: Call Dana (Dana Reyes)\n" in body
    assert "- 1 appointment time held for a caller: https://app.example/calendar" in body
    assert "- 1 request from a call: https://app.example/messages" in body
    assert "quote" not in body
    for absent in ("Yesterday", "Tomorrow", "Called off", "Done", "Next day", "Some time"):
        assert absent not in body


async def test_an_empty_day_says_so(line: Line, shop: Shop) -> None:
    [email] = await brief(line, shop)
    for said in (
        "No confirmed appointments today.",
        "No tasks are due today or overdue.",
        "Nothing is waiting for your decision.",
        "No calls in the last 24 hours.",
    ):
        assert said in email["text"]


async def test_calls_are_counted_over_the_last_day(line: Line, shop: Shop) -> None:
    number = PhoneNumber(e164=f"+1888{UUID(shop.id).int % 10**7:07d}")
    await add(line, shop, number)

    def call(hours: int, **extra: Any) -> Call:
        return Call(
            provider_call_id=f"CA{shop.id}{hours}",
            phone_number_id=number.id,
            transcript_expires_at=SEVEN + timedelta(days=90),
            status="completed",
            created_at=SEVEN - timedelta(hours=hours),
            **extra,
        )

    calls = [call(1), call(2), call(3, screened_as_spam=True), call(23), call(25)]
    await add(line, shop, *calls)
    await add(
        line,
        shop,
        CallSummary(call_id=calls[0].id, source="mock", summary="Asked.", message="Ring me"),
        CallSummary(call_id=calls[1].id, source="silent", summary="Nothing said."),
        CallSummary(call_id=calls[2].id, source="silent", summary="Nothing said."),
        CallSummary(call_id=calls[4].id, source="mock", summary="Asked.", message="Ring me"),
    )
    [email] = await brief(line, shop)
    assert (
        "Calls in the last 24 hours: 4\n"
        "- 1 caller left a message\n"
        "- 1 caller said nothing\n"
        "- 1 screened as spam\n"
    ) in email["text"]


async def test_a_long_list_is_cut_and_counted(line: Line, shop: Shop) -> None:
    await add(
        line, shop, *(Task(title=f"Job {n}", source="manual", due_at=SEVEN) for n in range(23))
    )
    [email] = await brief(line, shop)
    assert "Tasks due today (23):" in email["text"]
    assert email["text"].count("Job ") == 20
    assert "- and 3 more: https://app.example/tasks" in email["text"]


async def test_it_is_queued_once_a_day_from_the_chosen_time(
    line: Line, shop: Shop, owner: AsyncConnection
) -> None:
    async def mine(at: datetime) -> int:
        await queued(line, at)
        return await count(owner, shop)

    minute = timedelta(minutes=1)
    assert await mine(SEVEN - minute) == 0
    assert await mine(SEVEN + timedelta(hours=3)) == 0  # too late for a morning
    assert await mine(SEVEN) == 1
    assert await mine(SEVEN + minute) == 1
    # A time changed later the same day doesn't send a second one.
    assert (await shop.save(briefing_at="08:00")).status_code == 200
    assert await mine(SEVEN + timedelta(hours=1)) == 1
    assert await mine(SEVEN + timedelta(days=1, hours=1)) == 2


async def test_it_is_off_until_a_time_is_chosen(
    auth: Auth, line: Line, owner: AsyncConnection
) -> None:
    shop = await open_shop(auth)
    try:
        assert (await shop.get("business-profile"))["briefing_at"] is None
        await queued(line, SEVEN)
        assert await count(owner, shop) == 0
    finally:
        await shop.http.aclose()


async def test_summer_time_keeps_the_same_clock_time(
    line: Line, shop: Shop, owner: AsyncConnection
) -> None:
    noon = datetime(2027, 7, 6, 12, tzinfo=UTC)  # 7:00 in Chicago, five hours behind
    await queued(line, noon - timedelta(minutes=1))
    assert await count(owner, shop) == 0
    await queued(line, noon)
    assert await count(owner, shop) == 1


async def test_the_worker_sends_it_to_the_owners_once(auth: Auth, line: Line, shop: Shop) -> None:
    """In a time zone where it is now between 7 and 8 in the morning."""
    now = datetime.now(UTC)
    ahead = (7 - now.hour + 11) % 24 - 11  # from -11 to 12
    zone = f"Etc/GMT{-ahead:+d}" if ahead else "Etc/GMT"  # these names have the sign reversed
    assert (await shop.save(timezone=zone)).status_code == 200
    _, email = await me(shop)

    async def briefings() -> list[dict[str, Any]]:
        await auth.worker.queue_briefings()
        return [m for m in await auth.emails(email) if "briefing" in m["subject"]]

    [sent] = await briefings()
    assert sent["subject"].startswith("[MOCK] Your briefing for ")
    assert len(await briefings()) == 1


async def test_it_is_not_sent_late_or_once_turned_off(line: Line, shop: Shop) -> None:
    assert await brief(line, shop, SEVEN + timedelta(days=1)) == []
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Membership).values(role="admin"))
    assert await brief(line, shop) == []  # not an owner any more
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Membership).values(role="owner"))
    assert len(await brief(line, shop)) == 1
    assert (await shop.save(briefing_at=None)).status_code == 200
    assert await brief(line, shop) == []


async def test_a_repeat_carries_the_same_key(line: Line, shop: Shop) -> None:
    [first], [second] = await brief(line, shop), await brief(line, shop, SEVEN + timedelta(hours=1))
    user_id, _ = await me(shop)
    assert first["idempotency_key"] == second["idempotency_key"]
    assert first["idempotency_key"] == f"briefing-{shop.id}-{TODAY}-{user_id}"


async def test_it_holds_nothing_from_another_business(auth: Auth, line: Line, shop: Shop) -> None:
    other = await open_shop(auth)
    try:
        await add(line, other, visit("Theirs", SEVEN + timedelta(hours=1)))
    finally:
        await other.http.aclose()
    [email] = await brief(line, shop)
    assert "Theirs" not in email["text"]
