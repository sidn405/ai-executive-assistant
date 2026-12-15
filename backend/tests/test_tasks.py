"""Tasks and their reminders, which are sent once."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.models import AuditEntry, Task
from app.services import outbox
from app.services.tasks import send_reminder
from tests.browser import Auth
from tests.chat import says, use_model
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import CALLER, Counting, call, summarised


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


async def send(shop: Shop, method: str, path: str, status: int, **body: Any) -> Any:
    response = await shop.http.request(method, path, json=body or None)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def at(**delta: float) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


async def owner(shop: Shop) -> str:
    return (await shop.get("auth/me"))["email"]  # type: ignore[no-any-return]


async def reminders(auth: Auth, to: str) -> list[dict[str, str]]:
    return [m for m in await auth.emails(to) if m["subject"].startswith("[MOCK] Reminder:")]


async def test_a_reminder_is_emailed_once_when_its_time_comes(auth: Auth, demo: Shop) -> None:
    sam = (await send(demo, "POST", "customers", 201, display_name="Sam Okafor"))["id"]
    later = await send(demo, "POST", "tasks", 201, title="Send the quote", remind_at=at(hours=2))
    due = await send(
        demo,
        "POST",
        "tasks",
        201,
        title="Call Sam about the keys",
        notes="Spare set in the lockbox.",
        customer_id=sam,
        due_at="2027-01-08T15:00:00Z",
        remind_at=at(seconds=-1),
    )
    assert (due["customer_name"], due["source"], due["reminded_at"]) == (
        "Sam Okafor",
        "manual",
        None,
    )
    [email] = await reminders(auth, await owner(demo))
    assert email["subject"] == "[MOCK] Reminder: Call Sam about the keys"
    assert "Due: Friday January 8, 9:00 AM" in email["text"]  # the business's time zone
    assert "Customer: Sam Okafor" in email["text"] and "lockbox" in email["text"]
    assert (await demo.get("tasks?status=open"))[0]["id"] == due["id"]  # due ones first
    assert [t["reminded_at"] is not None for t in await demo.get("tasks")] == [True, False]
    assert len(await reminders(auth, await owner(demo))) == 1  # the worker ran again: still one
    assert later["reminded_at"] is None


async def test_a_reminder_is_not_sent_twice_when_the_worker_runs_it_again(
    auth: Auth, line: Line, demo: Shop
) -> None:
    """A second run, as after a worker restarts, finds it sent. And if the mark was lost after
    the provider sent it, the same key stops a second copy."""
    when = datetime.now(UTC) - timedelta(seconds=1)
    task = await send(
        demo, "POST", "tasks", 201, title="Order supplies", remind_at=when.isoformat()
    )
    assert len(await reminders(auth, await owner(demo))) == 1
    sent: list[str] = []
    await send_reminder(line.database, Counting(sent), "", UUID(demo.id), UUID(task["id"]), when)
    assert sent == []
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Task).values(reminded_at=None))  # the mark was lost
    await send_reminder(
        line.database, auth.worker._mailer, "", UUID(demo.id), UUID(task["id"]), when
    )
    assert len(await reminders(auth, await owner(demo))) == 1


async def test_a_moved_reminder_is_sent_at_the_new_time_only(auth: Auth, demo: Shop) -> None:
    task = await send(demo, "POST", "tasks", 201, title="Order supplies", remind_at=at(hours=3))
    path = f"tasks/{task['id']}"
    await send(demo, "PATCH", path, 200, remind_at=at(seconds=-1))
    assert len(await reminders(auth, await owner(demo))) == 1
    # Moved again after it was sent: a new reminder for the new time, and the old job is spent.
    moved = await send(demo, "PATCH", path, 200, remind_at=at(seconds=-1))
    assert moved["reminded_at"] is None
    assert len(await reminders(auth, await owner(demo))) == 2
    # A stopped reminder, a done task and a deleted one send nothing, though their time has
    # come: the worker only runs when the emails are read.
    changes: list[dict[str, Any]] = [{"remind_at": None}, {"done": True}]
    for change in changes:
        t = await send(demo, "POST", "tasks", 201, title="Quiet", remind_at=at(seconds=-1))
        await send(demo, "PATCH", f"tasks/{t['id']}", 200, **change)
    gone = await send(demo, "POST", "tasks", 201, title="Quiet", remind_at=at(seconds=-1))
    await send(demo, "DELETE", f"tasks/{gone['id']}", 204)
    assert len(await reminders(auth, await owner(demo))) == 2


async def test_tasks_are_done_and_reopened_and_audited(line: Line, demo: Shop) -> None:
    task = await send(demo, "POST", "tasks", 201, title="Order supplies")
    path = f"tasks/{task['id']}"
    done = await send(demo, "PATCH", path, 200, done=True)
    assert done["done_at"] and await demo.get("tasks") == []
    assert [t["id"] for t in await demo.get("tasks?status=done")] == [task["id"]]
    assert (await send(demo, "PATCH", path, 200, done=False))["done_at"] is None
    await send(demo, "PATCH", path, 200, title="Order supplies")  # no change, nothing logged
    async with line.database.tenant_session(UUID(demo.id)) as session:
        logged = (
            await session.execute(
                select(AuditEntry.action, AuditEntry.changes)
                .where(AuditEntry.target_type == "task")
                .order_by(AuditEntry.id)
            )
        ).all()
    assert [(a, c) for a, c in logged] == [
        ("task.create", None),
        ("task.update", {"fields": ["done"]}),
        ("task.update", {"fields": ["done"]}),
    ]


async def test_bad_tasks_are_refused(demo: Shop) -> None:
    for body in (
        {"title": ""},
        {"title": "x" * 201},
        {"title": "A", "due_at": "2027-01-08T15:00:00"},  # no time zone
        {"title": "A", "due_at": "next friday"},
        {"title": "A", "notes": "x" * 2001},
        {"title": "A", "source": "call"},
    ):
        refused(await demo.http.post("tasks", json=body), 422, "validation_failed")
    refused(
        await demo.http.post("tasks", json={"title": "A", "remind_at": at(hours=-1)}),
        422,
        "reminder_in_past",
    )
    task = await send(demo, "POST", "tasks", 201, title="A")
    refused(
        await demo.http.patch(f"tasks/{task['id']}", json={"remind_at": at(days=-2)}),
        422,
        "reminder_in_past",
    )
    refused(
        await demo.http.patch(f"tasks/{task['id']}", json={"done": None}), 422, "validation_failed"
    )


async def test_a_caller_asking_for_a_callback_becomes_a_task(
    auth: Auth, line: Line, demo: Shop
) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    use_model(
        auth,
        says("Of course."),
        summarised(
            owner_decisions=[
                {"kind": "callback", "details": "Wants a call back\nabout Friday."},
                {"kind": "booking", "details": "Deep clean."},
            ]
        ),
    )
    await call(line, number, "Can someone call me back?")
    await auth.emails("nobody@example.com")
    [task] = await demo.get("tasks")
    [dana] = await demo.get("customers")
    assert (task["title"], task["notes"], task["source"]) == (
        f"Call back {CALLER}",
        "Wants a call back about Friday.",
        "call",
    )
    assert (task["customer_id"], task["due_at"], task["remind_at"]) == (dana["id"], None, None)


async def test_dashboard_counts_open_overdue_and_due_today(line: Line, demo: Shop) -> None:
    for title, due in (("Late", at(hours=-1)), ("Soon", at(minutes=1)), ("Someday", None)):
        await send(demo, "POST", "tasks", 201, title=title, due_at=due)
    done = await send(demo, "POST", "tasks", 201, title="Finished", due_at=at(hours=-2))
    await send(demo, "PATCH", f"tasks/{done['id']}", 200, done=True)
    figures = (await demo.get("dashboard/summary"))["tasks"]
    assert (figures["open"], figures["overdue"]) == (3, 1)
    assert figures["due_today"] in (0, 1)  # 0 only when "Soon" falls after local midnight
    assert "pending_tasks" not in {
        i["metric"] for i in (await demo.get("dashboard/summary"))["not_available"]
    }
    await set_membership(line.database, demo, role="member")
    assert (await demo.get("dashboard/summary"))["tasks"] is None


async def test_tasks_stay_with_owners_admins_and_their_business(
    auth: Auth, line: Line, demo: Shop
) -> None:
    task = await send(demo, "POST", "tasks", 201, title="Private")
    other = await open_demo(auth)
    theirs = (await send(other, "POST", "customers", 201, display_name="Theirs"))["id"]
    try:
        assert await other.get("tasks") == []
        for method, path, body in (
            ("PATCH", f"tasks/{task['id']}", {"done": True}),
            ("DELETE", f"tasks/{task['id']}", None),
        ):
            refused(await other.http.request(method, path, json=body), 404, "not_found")
        refused(
            await demo.http.post("tasks", json={"title": "A", "customer_id": theirs}),
            404,
            "not_found",
        )
    finally:
        await other.http.aclose()
    await set_membership(line.database, demo, role="member")
    requests: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "tasks", None),
        ("POST", "tasks", {"title": "A"}),
        ("PATCH", f"tasks/{task['id']}", {"done": True}),
        ("DELETE", f"tasks/{task['id']}", None),
    ]
    for method, path, body in requests:
        refused(await demo.http.request(method, path, json=body), 403, "not_allowed")


async def test_a_reminder_goes_to_whoever_made_the_task(auth: Auth, line: Line, demo: Shop) -> None:
    """Here an admin, in a business with no other owner: the owners get nothing."""
    await set_membership(line.database, demo, role="admin")
    await send(demo, "POST", "tasks", 201, title="Admin's task", remind_at=at(seconds=-1))
    [email] = await reminders(auth, await owner(demo))
    assert email["subject"] == "[MOCK] Reminder: Admin's task"
