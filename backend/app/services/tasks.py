"""Tasks and their email reminders.

A reminder is sent once: the job locks the task, sends only while the task is open, its
reminder time is the one the job was made for and `reminded_at` is unset, and the mail
provider gets a key that makes a repeat of the same send do nothing.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import TransactionalMailer
from app.models import BusinessProfile, Call, Customer, Membership, Task, User
from app.services import audit
from app.services.automation_events import happened
from app.services.calls import CallerLine
from app.services.customers import changeable
from app.services.outbox import enqueue_reminder

log = structlog.get_logger()

Status = Literal["open", "done", "all"]
LIMIT = 500
# A reminder a moment in the past is a slow form, not a mistake; further back is refused.
LATE = timedelta(minutes=5)


@dataclass(frozen=True)
class TaskRow:
    task: Task
    customer_name: str | None


async def list_tasks(
    access: Access, status: Status = "open", customer_id: UUID | None = None
) -> list[TaskRow]:
    """Open ones by due time, those without one last; done ones most recent first."""
    query = _query()
    if status == "open":
        query = query.where(Task.done_at.is_(None))
    elif status == "done":
        query = query.where(Task.done_at.is_not(None))
    if customer_id is not None:
        query = query.where(Task.customer_id == customer_id)
    query = query.order_by(
        Task.done_at.is_not(None),
        Task.done_at.desc(),
        Task.due_at.asc().nulls_last(),
        Task.created_at.desc(),
        Task.id,
    ).limit(LIMIT)
    return [TaskRow(t, name) for t, name in (await access.session.execute(query)).all()]


async def get_task(access: Access, task_id: UUID) -> TaskRow:
    row = (await access.session.execute(_query().where(Task.id == task_id))).first()
    if row is None:
        raise AppError(404, "not_found", "There is no such task.")
    return TaskRow(row[0], row[1])


def _query() -> Any:
    return select(Task, Customer.display_name).outerjoin(Customer, Customer.id == Task.customer_id)


def _check_reminder(remind_at: datetime | None, now: datetime) -> None:
    if remind_at is not None and remind_at < now - LATE:
        raise AppError(422, "reminder_in_past", "Choose a reminder time that hasn't passed.")


async def create(
    access: Access,
    *,
    title: str,
    notes: str | None,
    due_at: datetime | None,
    remind_at: datetime | None,
    customer_id: UUID | None,
    now: datetime,
    source: Literal["manual", "automation"] = "manual",
) -> UUID:
    _check_reminder(remind_at, now)
    if customer_id is not None:
        await changeable(access, customer_id)
    task = Task(
        tenant_id=access.tenant_id,
        title=title,
        notes=notes,
        due_at=due_at,
        remind_at=remind_at,
        customer_id=customer_id,
        source=source,
        created_by=access.user_id,
    )
    access.session.add(task)
    await access.session.flush()
    if remind_at is not None:
        await enqueue_reminder(access.session, access.tenant_id, task.id, remind_at)
    actor: Literal["user", "system"] = "system" if source == "automation" else "user"
    audit.record(access, "task.create", target=task.id, actor_type=actor)
    await happened(access.session, access.tenant_id, "task_added", task.id)
    return task.id


async def update(access: Access, task_id: UUID, changes: dict[str, Any], now: datetime) -> None:
    task = await access.session.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if task is None:
        raise AppError(404, "not_found", "There is no such task.")
    done = changes.pop("done", None)
    changes = {k: v for k, v in changes.items() if getattr(task, k) != v}
    if "remind_at" in changes:
        _check_reminder(changes["remind_at"], now)
        task.reminded_at = None  # the new time gets its own reminder
        if changes["remind_at"] is not None:
            await enqueue_reminder(access.session, access.tenant_id, task_id, changes["remind_at"])
    if done is not None and done != (task.done_at is not None):
        task.done_at = func.now() if done else None
        changes["done"] = done
    for name, value in changes.items():
        if name != "done":
            setattr(task, name, value)
    if changes:
        audit.record(access, "task.update", target=task_id, changes={"fields": sorted(changes)})
    if changes.get("done"):
        await happened(access.session, access.tenant_id, "task_done", task_id)


async def delete(access: Access, task_id: UUID) -> None:
    task = await access.session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise AppError(404, "not_found", "There is no such task.")
    await access.session.delete(task)  # its pending reminder finds no task and does nothing
    audit.record(access, "task.delete", target=task_id)


async def from_call(
    session: AsyncSession, tenant_id: UUID, call: Call, requests: Sequence[tuple[str, str]]
) -> None:
    """A "call back" task when the caller asked for one. No due time: nobody promised one."""
    wanted = [details for kind, details in requests if kind == "callback"]
    if not wanted:
        return
    who = " ".join((call.from_number or "the caller").split())
    notes = re.sub(r"\s+", " ", wanted[0]).strip()[:2000] or None
    added = await session.scalar(
        insert(Task)
        .values(
            tenant_id=tenant_id,
            title=f"Call back {who}"[:200],
            notes=notes,
            customer_id=call.customer_id,
            call_id=call.id,
            source="call",
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "call_id"])
        .returning(Task.id)
    )
    if added is not None:
        await happened(session, tenant_id, "task_added", added)


async def send_reminder(
    database: Database,
    mailer: TransactionalMailer,
    origin: str,
    tenant_id: UUID,
    task_id: UUID,
    remind_at: datetime,
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        task = await session.scalar(select(Task).where(Task.id == task_id).with_for_update())
        if (
            task is None
            or task.done_at is not None
            or task.remind_at != remind_at
            or task.reminded_at is not None
        ):
            return  # deleted, done, moved to another time, or already sent
        profile = (await session.scalars(select(BusinessProfile))).one()
        customer = (
            await session.scalar(
                select(Customer.display_name).where(Customer.id == task.customer_id)
            )
            if task.customer_id
            else None
        )
        people = (
            select(User.id, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(User.status == "active", Membership.status == "active")
        )
        # Whoever made it, or the owners: for a caller's task, or after its maker has left.
        recipients = (await session.execute(people.where(User.id == task.created_by))).all() or (
            await session.execute(people.where(Membership.role == "owner"))
        ).all()
        subject, text = _email(task, customer, profile.display_name, profile.timezone, origin)
        key = f"task-{task_id}-{remind_at.isoformat()}"
        for user_id, email in recipients:
            await mailer.send(
                to=email, subject=subject, text=text, idempotency_key=f"{key}-{user_id}"
            )
        task.reminded_at = func.now()
    log.info("task_reminder_sent", recipients=len(recipients))


def _email(
    task: Task, customer: str | None, business: str, timezone: str, origin: str
) -> tuple[str, str]:
    title = " ".join(task.title.split())  # may hold a caller's words: one line, never a header
    lines = [f"A reminder from {business}'s assistant:", "", title]
    if task.due_at is not None:
        due = task.due_at.astimezone(ZoneInfo(timezone))
        lines.append(f"Due: {due:%A %B} {due.day}, {due:%I:%M %p}".replace(" 0", " "))
    if customer:
        lines.append(f"Customer: {' '.join(customer.split())}")
    if task.notes:
        lines += ["", task.notes]
    lines += ["", f"Your tasks: {origin}/tasks"]
    return f"Reminder: {title[:100]}", "\n".join(lines)
