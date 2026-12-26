"""Noting that something happened which an automation may be waiting for.

Called inside the change itself, so the event is kept exactly when the change is. It only saves a
run for each automation that is on and a job to carry it out; `app.services.automations` does
the work later. The same event noted again finds its run and adds nothing.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Automation, AutomationRun
from app.services import outbox
from app.services.integration_events import tell_zapier

Trigger = Literal[
    "customer_added",
    "lead_added",
    "lead_won",
    "appointment_finished",
    "quote_unanswered",
    "quote_accepted",
    "invoice_unpaid",
    "invoice_paid",
    "caller_message",
    "task_added",
    "task_done",
    "schedule",
]

# How many automations in a row may set each other off. The database refuses more, too.
MAX_DEPTH = 3
STOPPED = (
    f"Stopped: {MAX_DEPTH} automations in a row had already set each other off, so this one "
    "didn't run. Check that they don't go round in a circle."
)
_DEPTH = "automation_depth"


def acting(session: AsyncSession, run: AutomationRun) -> None:
    """From here on, what happens in this transaction was done by `run`."""
    session.info[_DEPTH] = run.depth


def finish_key(appointment_id: UUID, ends_at: datetime) -> str:
    """A new end is a new event, so a moved appointment is followed up once, after the real one."""
    return f"{appointment_id}:{ends_at.astimezone(UTC).isoformat()}"


async def happened(
    session: AsyncSession,
    tenant_id: UUID,
    trigger: Trigger,
    subject_id: UUID,
    *,
    key: str | None = None,
    at: datetime | None = None,
) -> None:
    """`at` is when the automation's wait starts from, if that isn't now."""
    await tell_zapier(session, tenant_id, trigger, subject_id)
    waiting = (
        await session.scalars(
            select(Automation)
            .where(Automation.trigger == trigger, Automation.enabled)
            .order_by(Automation.id)
            # Deleting one waits, or its run could not be saved and the change itself would fail.
            .with_for_update(read=True, key_share=True)
        )
    ).all()
    for automation in waiting:
        await start(
            session,
            tenant_id,
            automation.id,
            key=key or str(subject_id),
            subject_id=subject_id,
            due_at=(at or datetime.now(UTC)) + timedelta(hours=automation.wait_hours),
        )


async def start(
    session: AsyncSession,
    tenant_id: UUID,
    automation_id: UUID,
    *,
    key: str,
    subject_id: UUID | None,
    due_at: datetime,
) -> None:
    depth = session.info.get(_DEPTH, 0) + 1
    stopped = depth > MAX_DEPTH
    run_id = await session.scalar(
        insert(AutomationRun)
        .values(
            tenant_id=tenant_id,
            automation_id=automation_id,
            event_key=key,
            subject_id=subject_id,
            depth=depth,
            due_at=due_at,
            status="stopped" if stopped else "waiting",
            note=STOPPED if stopped else None,
            finished_at=func.now() if stopped else None,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "automation_id", "event_key"])
        .returning(AutomationRun.id)
    )
    if run_id is not None and not stopped:
        await outbox.enqueue_automation_run(session, tenant_id, run_id, due_at)
