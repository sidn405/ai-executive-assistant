"""Automations: once per event, a limit on loops, and nothing an owner didn't ask for."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.errors import AppError
from app.integrations.mock.billing import MockBilling
from app.integrations.mock.card_payments import MockCardPayments
from app.models import (
    AuditEntry,
    Automation,
    AutomationRun,
    BusinessProfile,
    Service,
    Subscription,
)
from app.services import automation_events, automations, customer_emails, outbox, plans
from app.services.automations import Schedule, next_time
from app.services.calls import CallerLine
from tests.browser import Auth
from tests.chat import says, use_model
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_appointments import at, next_monday, standard
from tests.test_call_summaries import call, summarised
from tests.test_customer_emails import DANA, book
from tests.test_customer_emails import customer as with_email
from tests.test_documents import send

TASK = {"action": "add_task", "title": "Ring {customer_name}"}
EMAIL = {
    "action": "email_customer",
    "subject": "Thank you from {business_name}",
    "body": "Hello {customer_name}, thank you.",
}


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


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


async def customer(shop: Shop, name: str = "Dana Whitfield", email: str | None = "") -> str:
    """With an address of their own, as no two customers share one."""
    return await with_email(shop, name, f"{uuid4().hex[:10]}@example.org" if email == "" else email)


async def rule(shop: Shop, trigger: str, do: dict[str, Any], status: int = 201, **more: Any) -> Any:
    body = {"name": f"On {trigger}", "trigger": trigger, "do": do, **more}
    return await send(shop, "POST", "automations", status, **body)


async def work(auth: Auth) -> None:
    while await auth.worker.run_once():
        pass


async def runs(shop: Shop) -> list[dict[str, Any]]:
    """Oldest first."""
    return list(reversed(await shop.get("automations/runs")))


async def hurry(auth: Auth, line: Line, shop: Shop) -> None:
    """Carries out what is waiting for its time, as if the time had come."""
    for run in await runs(shop):
        if run["status"] == "waiting":
            await automations.carry_out(
                line.database,
                UUID(shop.id),
                UUID(run["id"]),
                auth.worker._pay_links(),
                plans_on=auth.worker._billing is not None,
                last_try=False,
            )
    await work(auth)


async def all_of(line: Line, shop: Shop, model: Any, *where: Any) -> list[Any]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        found = await session.scalars(select(model).where(*where).order_by(model.id))
        return list(found.all())


async def change(line: Line, shop: Shop, statement: Any) -> None:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(statement)


# Once per event


async def test_a_new_customer_gets_one_task_however_often_it_is_reported(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await rule(demo, "customer_added", {**TASK, "due_in_days": 2, "remind": True})
    assert (made["enabled"], made["wait_hours"], made["next_run_at"]) == (True, 0, None)
    dana = await customer(demo)
    # The same event again before it ran, and again after, and the job itself again.
    async with CallerLine(line.database, UUID(demo.id)).open("member") as access:
        await automation_events.happened(
            access.session, access.tenant_id, "customer_added", UUID(dana)
        )
    await work(auth)
    async with CallerLine(line.database, UUID(demo.id)).open("member") as access:
        await automation_events.happened(
            access.session, access.tenant_id, "customer_added", UUID(dana)
        )
    [run] = await runs(demo)
    await automations.carry_out(
        line.database, UUID(demo.id), UUID(run["id"]), None, plans_on=False, last_try=False
    )
    await work(auth)
    [task] = await demo.get("tasks")
    assert (task["title"], task["source"], task["customer_id"]) == (
        "Ring Dana Whitfield",
        "automation",
        dana,
    )
    due = datetime.fromisoformat(task["due_at"]).astimezone(ZoneInfo("America/Chicago"))
    today = datetime.now(ZoneInfo("America/Chicago")).date()
    assert (due.date(), due.hour) == (today + timedelta(days=2), 17)
    remind = datetime.fromisoformat(task["remind_at"]).astimezone(ZoneInfo("America/Chicago"))
    assert (remind.date(), remind.hour) == (due.date(), 9)
    [run] = await runs(demo)
    assert (run["status"], run["made_id"], run["customer_name"]) == (
        "done",
        task["id"],
        "Dana Whitfield",
    )


async def test_two_workers_on_one_run_do_it_once(auth: Auth, line: Line, demo: Shop) -> None:
    await rule(demo, "customer_added", TASK)
    await customer(demo)
    [run] = await runs(demo)

    async def carry_out() -> None:
        await automations.carry_out(
            line.database, UUID(demo.id), UUID(run["id"]), None, plans_on=False, last_try=False
        )

    await asyncio.gather(carry_out(), carry_out(), carry_out())
    assert len(await demo.get("tasks")) == 1


async def test_an_event_is_kept_only_if_the_change_is(line: Line, demo: Shop) -> None:
    await rule(demo, "customer_added", TASK)
    with pytest.raises(RuntimeError):
        async with CallerLine(line.database, UUID(demo.id)).open("member") as access:
            await automation_events.happened(
                access.session, access.tenant_id, "customer_added", uuid4()
            )
            raise RuntimeError("the change failed")
    assert await runs(demo) == []


async def test_a_run_that_breaks_halfway_leaves_nothing_and_can_be_tried_again(
    auth: Auth, line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rule(demo, "customer_added", TASK)
    await customer(demo)
    [run] = await runs(demo)
    whole = automations._finish

    def broken(*_: Any) -> None:
        raise ConnectionError("lost")

    async def carry_out(last_try: bool) -> None:
        await automations.carry_out(
            line.database, UUID(demo.id), UUID(run["id"]), None, plans_on=False, last_try=last_try
        )

    monkeypatch.setattr(automations, "_finish", broken)
    with pytest.raises(ConnectionError):
        await carry_out(False)
    monkeypatch.setattr(automations, "_finish", whole)
    assert await demo.get("tasks") == []
    assert (await runs(demo))[0]["status"] == "waiting"

    async def breaks(*_: Any, **__: Any) -> None:
        raise ConnectionError("lost")

    act = automations._act
    monkeypatch.setattr(automations, "_act", breaks)
    with pytest.raises(ConnectionError):
        await carry_out(True)  # the last try: the owner is told, not left waiting
    monkeypatch.setattr(automations, "_act", act)
    assert ((await runs(demo))[0]["status"], await demo.get("tasks")) == ("failed", [])


# Loops


async def test_an_automation_that_sets_itself_off_stops_at_the_limit(
    auth: Auth, line: Line, demo: Shop
) -> None:
    await rule(demo, "task_added", {"action": "add_task", "title": "Again"})
    await send(demo, "POST", "tasks", 201, title="By hand")
    await work(auth)
    assert len(await demo.get("tasks")) == 1 + automation_events.MAX_DEPTH
    kept = await all_of(line, demo, AutomationRun)
    assert [(r.depth, r.status) for r in kept] == [
        (1, "done"),
        (2, "done"),
        (3, "done"),
        (4, "stopped"),
    ]
    assert "go round in a circle" in (await runs(demo))[-1]["note"]
    # A person's next task starts afresh.
    await send(demo, "POST", "tasks", 201, title="By hand again")
    await work(auth)
    assert len(await demo.get("tasks")) == 2 * (1 + automation_events.MAX_DEPTH)


async def test_a_loop_stops_even_with_waits_between_and_two_automations(
    auth: Auth, line: Line, demo: Shop
) -> None:
    for title in ("One", "Two"):
        await rule(demo, "task_added", {"action": "add_task", "title": title}, wait_hours=1)
    await send(demo, "POST", "tasks", 201, title="By hand")
    for _ in range(6):
        await hurry(auth, line, demo)
    assert len(await demo.get("tasks")) == 1 + 2 + 4 + 8
    assert {r["status"] for r in await runs(demo)} == {"done", "stopped"}


async def test_the_database_refuses_a_run_past_the_limit(line: Line, demo: Shop) -> None:
    made = await rule(demo, "customer_added", TASK)
    for depth, status in ((4, "waiting"), (5, "stopped"), (0, "waiting")):
        with pytest.raises(IntegrityError, match="ck_automation_runs_depth"):
            async with line.database.tenant_session(UUID(demo.id)) as session:
                session.add(
                    AutomationRun(
                        tenant_id=UUID(demo.id),
                        automation_id=UUID(made["id"]),
                        event_key="x",
                        depth=depth,
                        status=status,
                        finished_at=None if status == "waiting" else datetime.now(UTC),
                        due_at=datetime.now(UTC),
                    )
                )


async def test_a_business_can_run_only_so_many_a_day(
    auth: Auth, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(automations, "RUNS_PER_DAY", 2)
    await rule(demo, "customer_added", TASK)
    for name in ("Ann", "Ben", "Cal"):
        await customer(demo, name)
    await work(auth)
    assert sorted(r["status"] for r in await runs(demo)) == ["done", "done", "skipped"]
    assert len(await demo.get("tasks")) == 2


# Emails


async def test_an_email_waits_as_a_draft_unless_the_owner_lets_it_go(
    auth: Auth, demo: Shop
) -> None:
    await rule(demo, "customer_added", EMAIL)
    await customer(demo, email=DANA)
    assert await auth.emails(DANA) == []
    [draft] = await demo.get("emails")
    assert (draft["category"], draft["subject"], draft["body"]) == (
        "automation",
        "Thank you from Bright Harbor Cleaning",
        "Hello Dana Whitfield, thank you.",
    )
    sending = await rule(demo, "customer_added", {**EMAIL, "mode": "send"})
    assert sending["do"]["mode"] == "send"
    to = f"{uuid4().hex[:8]}@example.org"
    await customer(demo, "Sam", to)
    [email] = await auth.emails(to)
    assert email["text"] == "Hello Sam, thank you."
    [sent] = await demo.get("emails?status=sent")
    assert (sent["sent_by_rule"], sent["status"]) == (True, "sent")


async def test_automatic_emails_share_one_hourly_limit(
    auth: Auth, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(customer_emails, "AUTOMATIC_PER_HOUR", 1)
    await rule(demo, "customer_added", {**EMAIL, "mode": "send"})
    await customer(demo, "Ann", DANA)
    await work(auth)
    to = f"{uuid4().hex[:8]}@example.org"
    await customer(demo, "Ben", to)
    assert (len(await auth.emails(DANA)), await auth.emails(to)) == (1, [])
    [held] = await demo.get("emails")
    assert "waits for you" in held["held_reason"]


async def test_a_missing_value_holds_the_email_back(auth: Auth, line: Line, demo: Shop) -> None:
    await change(line, demo, update(BusinessProfile).values(phone=None))
    body = "Hello {customer_name}, ring {business_phone}."
    await rule(demo, "customer_added", {**EMAIL, "body": body, "mode": "send"})
    await customer(demo, email=DANA)
    assert await auth.emails(DANA) == []
    [held] = await demo.get("emails")
    assert held["body"] == "Hello Dana Whitfield, ring {business_phone}."
    assert "could not be filled in" in held["held_reason"]


async def test_a_name_cannot_smuggle_in_values_or_lines() -> None:
    values = {"customer_name": "{business_phone}\nBcc: x@example.com", "business_phone": "555"}
    assert automations.fill("Hi {customer_name}", values) == (
        "Hi {business_phone} Bcc: x@example.com",
        False,
    )


async def test_nobody_to_write_to_is_said_not_guessed(auth: Auth, demo: Shop) -> None:
    await rule(demo, "customer_added", EMAIL)
    await rule(demo, "task_added", EMAIL)
    await customer(demo, email=None)
    await send(demo, "POST", "tasks", 201, title="No customer")
    await work(auth)
    assert [(r["status"], r["note"]) for r in await runs(demo)] == [
        ("skipped", "There is no email address on the customer's record."),
        ("skipped", "There is no customer on record for this."),
    ]


async def test_words_that_cannot_be_filled_in_are_refused_at_once(demo: Shop) -> None:
    for bad in ("{total}", "{Customer_name}", "{}", "{customer name}"):
        found = await rule(demo, "customer_added", {**EMAIL, "body": f"Hi {bad}"}, 422)
        assert found["code"] == "unknown_mention"
    found = await rule(demo, "invoice_paid", {**TASK, "title": "{payment_link}"}, 422)
    assert found["code"] == "unknown_mention"
    await rule(demo, "invoice_unpaid", {**EMAIL, "body": "{number} {total} {payment_link}"})


# What sets one off, and when its reason has gone


async def test_an_appointment_is_followed_up_after_its_real_end(
    auth: Auth, line: Line, demo: Shop
) -> None:
    body = "Hello {customer_name}, thank you for {service} on {appointment_date}."
    await rule(demo, "appointment_finished", {**EMAIL, "body": body}, wait_hours=24)
    dana, day = await customer(demo), next_monday()
    visit = await book(demo, dana, day)
    [first] = await runs(demo)
    ends = datetime.fromisoformat(visit["ends_at"])
    assert datetime.fromisoformat(first["due_at"]) == ends + timedelta(hours=24)
    later = day + timedelta(days=1)
    path = f"appointments/{visit['id']}"
    await send(demo, "PATCH", path, 200, starts_at=at(13, day=later).isoformat())
    await hurry(auth, line, demo)
    [moved, real] = await runs(demo)
    assert (moved["status"], moved["note"]) == (
        "skipped",
        "The appointment was cancelled or moved.",
    )
    assert real["status"] == "done"
    [email] = await demo.get("emails")
    assert email["body"] == (
        f"Hello Dana Whitfield, thank you for Standard home clean on {later:%A, %B} {later.day}."
    )
    # A cancelled one is never followed up, nor one put in the calendar after it ended.
    second = await book(demo, dana, day)
    await send(demo, "POST", f"appointments/{second['id']}/cancel", 200)
    await hurry(auth, line, demo)
    assert (await runs(demo))[-1]["status"] == "skipped"
    before = len(await runs(demo))
    await book(demo, dana, day - timedelta(days=60))
    assert len(await runs(demo)) == before


async def quote(shop: Shop, kind: str = "quote") -> str:
    made = await send(
        shop,
        "POST",
        "documents",
        201,
        kind=kind,
        customer_id=await customer(shop),
        lines=[{"service_id": await standard(shop), "quantity": "2"}],
    )
    await send(shop, "POST", f"documents/{made['id']}/issue", 200)
    return str(made["id"])


async def test_a_quote_is_chased_only_while_it_waits_for_an_answer(
    auth: Auth, line: Line, demo: Shop
) -> None:
    await rule(
        demo,
        "quote_unanswered",
        {**EMAIL, "subject": "Quote {number}", "body": "{total}, good until {valid_until}."},
        wait_hours=72,
    )
    await quote(demo)
    answered = await quote(demo)
    waits = [datetime.fromisoformat(r["due_at"]) - datetime.now(UTC) for r in await runs(demo)]
    assert all(timedelta(hours=71) < w <= timedelta(hours=72) for w in waits)
    await work(auth)
    assert await demo.get("emails") == []  # not before its time
    await send(demo, "POST", f"documents/{answered}/close", 200, outcome="declined")
    await hurry(auth, line, demo)
    assert [(r["status"], r["note"]) for r in await runs(demo)] == [
        ("done", None),
        ("skipped", "The quote was declined first."),
    ]
    [email] = await demo.get("emails")
    assert email["subject"] == "Quote Q-0001"
    assert email["body"].startswith("$") and ", good until " in email["body"]


async def test_an_unpaid_invoice_is_chased_after_its_due_date_with_its_link(
    auth: Auth, line: Line, demo: Shop
) -> None:
    provider = MockCardPayments(pays_at_once=False)
    auth.app.state.resources.card_payments = auth.worker._card_payments = provider
    await send(demo, "POST", "online-payments/connect", 200)
    await send(demo, "POST", "online-payments/refresh", 200)
    body = {**EMAIL, "subject": "{number}", "body": "Due {due_date}: {payment_link}"}
    await rule(demo, "invoice_unpaid", body, wait_hours=72)
    unpaid, paid = await quote(demo, "invoice"), await quote(demo, "invoice")
    due_on = date.fromisoformat((await demo.get(f"documents/{unpaid}"))["due_on"])
    morning = datetime.combine(due_on, time(9), ZoneInfo("America/Chicago"))
    assert datetime.fromisoformat((await runs(demo))[0]["due_at"]) == morning + timedelta(days=3)
    await send(demo, "POST", f"documents/{paid}/close", 200, outcome="paid")
    await hurry(auth, line, demo)
    assert [r["status"] for r in await runs(demo)] == ["done", "skipped"]
    [email] = await demo.get("emails")
    link = (await demo.get(f"documents/{unpaid}/payments"))["pay_url"]
    assert email["body"].endswith(link) and link


async def test_an_accepted_quote_becomes_a_draft_invoice_once(auth: Auth, demo: Shop) -> None:
    copy = {"action": "prepare_document", "kind": "invoice", "copy_quote": True}
    await rule(demo, "quote_accepted", copy)
    accepted = await quote(demo)
    await send(demo, "POST", f"documents/{accepted}/close", 200, outcome="accepted")
    await work(auth)
    [made] = await demo.get("documents?kind=invoice")
    found = await demo.get(f"documents/{made['id']}")
    assert (found["status"], found["quote_id"], found["source"]) == (
        "draft",  # never issued or sent by itself
        accepted,
        "automation",
    )
    assert found["total_cents"] == (await demo.get(f"documents/{accepted}"))["total_cents"]
    for trigger, do in (("invoice_paid", copy), ("quote_accepted", {**copy, "kind": "quote"})):
        assert (await rule(demo, trigger, do, 422))["code"] == "copy_quote"


async def test_leads_tasks_and_payments_set_automations_off(auth: Auth, demo: Shop) -> None:
    for trigger in ("lead_added", "lead_won", "task_done", "invoice_paid"):
        await rule(demo, trigger, {"action": "add_task", "title": trigger})
    dana = await customer(demo)
    lead = await send(demo, "POST", "leads", 201, customer_id=dana, title="Deep clean")
    await work(auth)
    assert [t["title"] for t in await demo.get("tasks")] == ["lead_added"]
    path = f"leads/{lead['id']}"
    await send(demo, "PATCH", path, 200, stage="won")
    await send(demo, "PATCH", path, 200, title="Deep clean, twice")  # not won again
    invoice = await quote(demo, "invoice")
    await send(demo, "POST", f"documents/{invoice}/close", 200, outcome="paid")
    [task] = [t for t in await demo.get("tasks") if t["title"] == "lead_added"]
    await send(demo, "PATCH", f"tasks/{task['id']}", 200, done=True)
    await work(auth)
    titles = sorted(t["title"] for t in await demo.get("tasks?status=open"))
    assert titles == ["invoice_paid", "lead_won", "task_done"]


async def test_a_message_from_a_caller_sets_one_off(auth: Auth, line: Line, demo: Shop) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    await rule(demo, "caller_message", {"action": "add_task", "title": "Listen"})
    use_model(auth, says("Noted."), summarised(message="Please ring me", owner_decisions=[]))
    await call(line, number, "Please ring me")
    await work(auth)
    assert "Listen" in [t["title"] for t in await demo.get("tasks")]


# Schedules

CHICAGO = ZoneInfo("America/Chicago")


@pytest.mark.parametrize(
    ("schedule", "after", "expected"),
    [
        (Schedule("day", time(9)), datetime(2027, 1, 4, 8), datetime(2027, 1, 4, 9)),
        (Schedule("day", time(9)), datetime(2027, 1, 4, 9), datetime(2027, 1, 5, 9)),
        (Schedule("week", time(9), weekday=0), datetime(2027, 1, 4, 10), datetime(2027, 1, 11, 9)),
        (Schedule("month", time(9), month_day=31), datetime(2027, 2, 1), datetime(2027, 2, 28, 9)),
        (Schedule("month", time(9), month_day=31), datetime(2027, 3, 1), datetime(2027, 3, 31, 9)),
        # The clocks change on 14 March and 7 November 2027: still nine o'clock, once.
        (Schedule("day", time(9)), datetime(2027, 3, 13, 9), datetime(2027, 3, 14, 9)),
        (Schedule("day", time(9)), datetime(2027, 11, 6, 9), datetime(2027, 11, 7, 9)),
    ],
)  # fmt: skip
def test_the_next_time(schedule: Schedule, after: datetime, expected: datetime) -> None:
    found = next_time(schedule, CHICAGO, after.replace(tzinfo=CHICAGO))
    assert found == expected.replace(tzinfo=CHICAGO)


def test_an_hour_that_happens_twice_or_never_runs_once() -> None:
    for day, clock in ((date(2027, 11, 7), time(1, 30)), (date(2027, 3, 14), time(2, 30))):
        schedule = Schedule("day", clock)
        start = datetime.combine(day, time(0), CHICAGO).astimezone(UTC)
        first = next_time(schedule, CHICAGO, start)
        second = next_time(schedule, CHICAGO, first)
        assert first.astimezone(CHICAGO).date() == day
        assert second.astimezone(CHICAGO).date() == day + timedelta(days=1)


async def test_a_schedule_runs_once_at_its_time_and_sets_the_next(
    auth: Auth, line: Line, demo: Shop
) -> None:
    dana = await customer(demo)
    lines = [{"service_id": await standard(demo), "quantity": "1"}]
    made = await rule(
        demo,
        "schedule",
        {"action": "prepare_document", "kind": "invoice", "lines": lines},
        schedule={"every": "week", "at": "08:00", "weekday": 0},
        customer_id=dana,
    )
    planned = datetime.fromisoformat(made["next_run_at"])
    assert planned.astimezone(CHICAGO).strftime("%a %H:%M") == "Mon 08:00"
    await auth.worker.queue_automations()
    await work(auth)
    assert await runs(demo) == []  # not yet
    # Three weeks pass with no worker running: one run, not three.
    late = datetime.now(UTC).replace(microsecond=0) - timedelta(days=21)
    await change(line, demo, update(Automation).values(next_run_at=late))
    for _ in range(3):
        await auth.worker.queue_automations()
    await work(auth)
    await auth.worker.queue_automations()
    await work(auth)
    await automations.come_due(line.database, UUID(demo.id), UUID(made["id"]), late)
    await work(auth)
    [run] = await runs(demo)
    assert run["status"] == "done"
    [invoice] = await demo.get("documents?kind=invoice")
    assert (invoice["status"], invoice["customer_id"], invoice["id"]) == (
        "draft",
        dana,
        run["made_id"],
    )
    [now] = (await demo.get("automations"))["items"]
    assert datetime.fromisoformat(now["next_run_at"]) == planned


async def test_a_new_time_zone_moves_the_next_time(demo: Shop) -> None:
    await rule(demo, "schedule", {"action": "add_task", "title": "Order supplies"},
               schedule={"every": "day", "at": "09:00"})  # fmt: skip
    assert (await demo.save(timezone="Asia/Tokyo")).status_code == 200
    [item] = (await demo.get("automations"))["items"]
    moment = datetime.fromisoformat(item["next_run_at"]).astimezone(ZoneInfo("Asia/Tokyo"))
    assert (moment.hour, moment.minute) == (9, 0)


async def test_a_schedule_is_checked_when_it_is_saved(demo: Shop) -> None:
    daily = {"every": "day", "at": "09:00"}
    task = {"action": "add_task", "title": "Order supplies"}
    assert (await rule(demo, "schedule", task, 422))["code"] == "schedule"
    assert (await rule(demo, "schedule", EMAIL, 422, schedule=daily))["code"] == "customer_needed"
    assert (await rule(demo, "schedule", task, 422, schedule=daily, wait_hours=1))["code"] == (
        "schedule"
    )
    assert (await rule(demo, "customer_added", task, 422, schedule=daily))["code"] == "schedule"
    for bad in ({"every": "week"}, {"every": "month"}, {"every": "day", "weekday": 1}):
        await rule(demo, "schedule", task, 422, schedule={"at": "09:00", **bad})
    dana = await customer(demo)
    assert (await rule(demo, "lead_added", task, 422, customer_id=dana))["code"] == "customer"
    await rule(demo, "schedule", EMAIL, 404, schedule=daily, customer_id=str(uuid4()))


# Prices


async def test_a_document_uses_only_prices_stored_at_the_time(
    auth: Auth, line: Line, demo: Shop
) -> None:
    clean = await standard(demo)
    do = {
        "action": "prepare_document",
        "kind": "invoice",
        "lines": [{"service_id": clean, "quantity": "2"}],
    }
    await rule(demo, "customer_added", do)
    await change(
        line, demo, update(Service).where(Service.id == UUID(clean)).values(price_minor=15100)
    )
    await customer(demo)
    await work(auth)
    [made] = await demo.get("documents?kind=invoice")
    assert made["subtotal_cents"] == 30200
    await change(line, demo, update(Service).where(Service.id == UUID(clean)).values(active=False))
    await customer(demo)
    await work(auth)
    assert (await runs(demo))[-1]["note"] == "A service it uses is no longer offered."
    assert len(await demo.get("documents")) == 1
    unpriced = next(
        s["id"] for s in await demo.get("services") if s["price_type"] in ("quote_only", "tiered")
    )
    do["lines"] = [{"service_id": unpriced, "quantity": "1"}]
    assert (await rule(demo, "customer_added", do, 422))["code"] == "price_needed"
    assert (await rule(demo, "customer_added", {**do, "lines": []}, 422))["code"] == "lines_needed"


# Who may, and on which plan


async def test_only_an_owner_sets_them_up(auth: Auth, line: Line, demo: Shop) -> None:
    made = await rule(demo, "customer_added", TASK)
    body = {"name": "x", "trigger": "customer_added", "do": TASK}
    path = f"automations/{made['id']}"
    await set_membership(line.database, demo, role="admin")
    assert len((await demo.get("automations"))["items"]) == 1
    refused(await demo.http.post("automations", json=body), 403, "not_allowed")
    refused(await demo.http.put(path, json=body), 403, "not_allowed")
    refused(await demo.http.delete(path), 403, "not_allowed")
    await set_membership(line.database, demo, role="member")
    refused(await demo.http.get("automations"), 403, "not_allowed")
    refused(await demo.http.get("automations/runs"), 403, "not_allowed")


async def test_another_business_neither_sees_nor_sets_them_off(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await rule(demo, "customer_added", TASK)
    other = await open_shop(auth)
    await customer(other)
    await work(auth)
    assert (await other.get("automations"))["items"] == []
    assert await runs(demo) == await runs(other) == []
    body = {"name": "x", "trigger": "customer_added", "do": TASK}
    path = f"automations/{made['id']}"
    refused(await other.http.put(path, json=body), 404, "not_found")
    refused(await other.http.delete(path), 404, "not_found")
    await rule(other, "schedule", EMAIL, 404, schedule={"every": "day", "at": "09:00"},
               customer_id=await customer(demo))  # fmt: skip
    await other.http.aclose()


async def test_only_executive_and_premier_run_them(auth: Auth, line: Line, demo: Shop) -> None:
    auth.app.state.resources.billing = auth.worker._billing = MockBilling()

    async def put_on(plan: str | None) -> None:
        await plans.set_plan(line.database, tenant_id=UUID(demo.id), plan_key=plan, reason="A test")

    for plan in (None, "essential", "professional"):
        await put_on(plan)
        found = await demo.get("automations")
        assert (found["included"], found["plans"]) == (False, ["Executive", "Premier"])
        assert (await rule(demo, "customer_added", TASK, 402))["code"] == "plan_no_automations"
    for plan in ("executive", "premier"):
        await put_on(plan)
        made = await rule(demo, "customer_added", TASK)
    # A smaller plan later: they stay, do nothing and say why; and can still be turned off.
    await put_on("professional")
    await customer(demo)
    await work(auth)
    assert await demo.get("tasks") == []
    assert {(r["status"], r["note"]) for r in await runs(demo)} == {
        ("skipped", "Your plan doesn't include automations, or isn't active.")
    }
    body = {"name": "x", "trigger": "customer_added", "do": TASK}
    path = f"automations/{made['id']}"
    refused(await demo.http.put(path, json=body), 402, "plan_no_automations")
    assert (await send(demo, "PUT", path, 200, **body, enabled=False))["enabled"] is False
    await send(demo, "DELETE", path, 204)


async def test_there_is_a_limit_to_how_many(demo: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(automations, "MOST", 1)
    await rule(demo, "customer_added", TASK)
    assert (await rule(demo, "customer_added", TASK, 409))["code"] == "too_many"


# Changing one


async def test_one_that_is_off_or_deleted_does_nothing(auth: Auth, line: Line, demo: Shop) -> None:
    made = await rule(demo, "customer_added", TASK, wait_hours=1)
    path = f"automations/{made['id']}"
    body = {"name": "Mine", "trigger": "customer_added", "do": TASK, "wait_hours": 1}
    await customer(demo, "Ann")
    await send(demo, "PUT", path, 200, **body, enabled=False)
    await customer(demo, "Ben")  # off: not even noted
    await hurry(auth, line, demo)
    [run] = await runs(demo)
    assert (run["status"], run["note"]) == ("skipped", "The automation was turned off.")
    new = {**body, "do": {"action": "add_task", "title": "New words"}}
    await send(demo, "PUT", path, 200, **new)
    await customer(demo, "Cal")
    fixed = await send(demo, "PUT", path, 422, **{**body, "trigger": "lead_added"})
    assert fixed["code"] == "trigger_fixed"
    await send(demo, "DELETE", path, 204)
    await work(auth)
    assert (await runs(demo), await demo.get("tasks")) == ([], [])


async def test_deleting_one_never_breaks_the_change_that_sets_it_off(
    line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await rule(demo, "customer_added", TASK)
    start = automation_events.start
    deleting: list[asyncio.Task[Any]] = []

    async def deleted_first(*args: Any, **more: Any) -> None:
        """The owner deletes it after it was found and before its run is saved."""
        delete = demo.http.delete(f"automations/{made['id']}")
        deleting.append(asyncio.create_task(delete))
        await asyncio.sleep(0.3)
        await start(*args, **more)

    monkeypatch.setattr(automation_events, "start", deleted_first)
    await customer(demo)
    assert (await deleting[0]).status_code == 204
    assert await runs(demo) == []


async def test_a_refusal_undoes_what_the_run_had_begun(
    auth: Auth, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rule(demo, "customer_added", TASK)
    act = automations._act

    async def refused_late(*args: Any) -> UUID:
        await act(*args)
        raise AppError(422, "refused", "Refused at the end.")

    monkeypatch.setattr(automations, "_act", refused_late)
    await customer(demo)
    await work(auth)
    [run] = await runs(demo)
    assert (run["status"], run["note"], await demo.get("tasks")) == (
        "failed",
        "Refused at the end.",
        [],
    )


async def test_a_time_changed_after_its_job_was_queued_is_not_kept(
    auth: Auth, line: Line, demo: Shop
) -> None:
    body = {
        "name": "Weekly",
        "trigger": "schedule",
        "do": {"action": "add_task", "title": "Order supplies"},
        "schedule": {"every": "day", "at": "09:00"},
    }
    made = await send(demo, "POST", "automations", 201, **body)
    late = datetime.now(UTC) - timedelta(minutes=1)
    await change(line, demo, update(Automation).values(next_run_at=late))
    await auth.worker.queue_automations()
    body["schedule"] = {"every": "day", "at": "10:00"}
    await send(demo, "PUT", f"automations/{made['id']}", 200, **body)
    await work(auth)
    assert await runs(demo) == []


async def test_a_plan_unpaid_too_long_stops_them(auth: Auth, line: Line, demo: Shop) -> None:
    auth.app.state.resources.billing = auth.worker._billing = MockBilling()
    await plans.set_plan(
        line.database, tenant_id=UUID(demo.id), plan_key="premier", reason="A test"
    )
    await rule(demo, "customer_added", TASK)
    for days, status in ((4, "done"), (6, "skipped")):  # five days of grace
        since = datetime.now(UTC) - timedelta(days=days)
        await change(
            line, demo, update(Subscription).values(status="past_due", past_due_since=since)
        )
        await customer(demo)
        await work(auth)
        assert (await runs(demo))[-1]["status"] == status


async def test_a_merged_customer_keeps_their_automations(
    auth: Auth, line: Line, demo: Shop
) -> None:
    keep, other = await customer(demo, "Dana"), await customer(demo, "Dana W", None)
    await rule(demo, "schedule", EMAIL, schedule={"every": "day", "at": "09:00"}, customer_id=other)
    await send(demo, "POST", f"customers/{keep}/merge", 200, other_id=other)
    [item] = (await demo.get("automations"))["items"]
    assert (item["customer_id"], item["customer_name"]) == (keep, "Dana")


async def test_what_is_logged_holds_no_words_of_the_email(
    auth: Auth, line: Line, demo: Shop
) -> None:
    await rule(demo, "customer_added", {**EMAIL, "mode": "send"})
    await customer(demo)
    await work(auth)
    entries = await all_of(line, demo, AuditEntry, AuditEntry.action.like("automation.%"))
    assert [(e.action, e.actor_type) for e in entries] == [
        ("automation.create", "user"),
        ("automation.run", "system"),
    ]
    assert entries[0].changes == {
        "trigger": "customer_added",
        "action": "email_customer",
        "enabled": True,
        "mode": "send",
    }
    assert "thank you" not in str([e.changes for e in entries]).lower()
