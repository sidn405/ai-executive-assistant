"""Saving background work. `app.workers.outbox` carries it out."""

from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent

ACCOUNT_EMAIL = "account_email"
CALL_SUMMARY = "call_summary"
CALL_EMAIL = "call_email"
TASK_REMINDER = "task_reminder"
DOCUMENT_EMAIL = "document_email"
CUSTOMER_EMAIL = "customer_email"
APPOINTMENT_REMINDER = "appointment_reminder"
EMBED_DOCUMENT = "embed_document"
CALENDAR_SYNC = "calendar_sync"
BRIEFING = "briefing"  # one a day per business, which makes one of these per owner:
BRIEFING_EMAIL = "briefing_email"
BILLING_CHECK = "billing_check"  # hourly, for each business with a plan
BILLING_SYNC = "billing_sync"  # after the payment provider says something changed
BILLING_EMAIL = "billing_email"
EXTRA_MINUTES = "extra_minutes"
BUSINESS_NOTICE = "business_notice"  # its owners are told it is being deleted, or suspended
ERASE_BUSINESS = "erase_business"  # once the 30 days after asking are over
PAYMENT_SYNC = "payment_sync"  # after a customer pays an invoice, or might have
PAYMENT_EMAIL = "payment_email"
AUTOMATION_DUE = "automation_due"  # a scheduled one's time has come, which makes a run:
AUTOMATION_RUN = "automation_run"
SUPPLIES_DUE = "supplies_due"  # one a day per business with something to order
SUPPLY_ORDER = "supply_order"
NEWSLETTER_BATCH = "newsletter_batch"
NEWSLETTER_TEST = "newsletter_test"
QUICKBOOKS_INVOICE = "quickbooks_invoice"  # after an invoice is issued, paid or voided
ZAPIER_EVENT = "zapier_event"
INVITATION = "invitation"
NUMBER_PURCHASE = "number_purchase"  # a phone number an owner picked
OUTBOUND_CALL = "outbound_call"  # an approved call to a customer, at its time
# The caller's last words can still be being stored when Twilio reports the end of the call.
SUMMARY_DELAY = timedelta(seconds=15)
# A finished job's record stops the same work being queued twice, so it has to outlast every way
# that can happen. The longest is a payment notice, which Stripe can send again for 30 days.
KEEP_FINISHED = timedelta(days=90)
FORGET_AT_ONCE = 10_000  # each hour
AccountEmailPurpose = Literal[
    "verify",
    "reset",
    "password_changed",
    "change_email",
    "change_email_asked",
    "email_changed",
    "two_step_on",
    "two_step_off",
    "recovery_code_used",
    "account_deleted",
]


async def enqueue_account_email(
    session: AsyncSession, email: str, purpose: AccountEmailPurpose, *, user_id: UUID | None = None
) -> None:
    """Queue an email to an address that may or may not have an account.

    The worker decides what to send. The request does the same work either way, so neither
    its answer nor its timing reveals whether the account exists. `user_id` names the account when
    the address isn't its own: one it may change to, or had before.
    """
    payload = {"email": email, "purpose": purpose}
    await _add(
        session, ACCOUNT_EMAIL, payload | ({"user_id": str(user_id)} if user_id is not None else {})
    )


async def enqueue_invitation(session: AsyncSession, tenant_id: UUID, invitation_id: UUID) -> None:
    """Each time it is asked for: sending again makes a new link."""
    await session.execute(
        insert(OutboxEvent)
        .inline()
        .values(
            tenant_id=tenant_id,
            kind=INVITATION,
            payload={"invitation_id": str(invitation_id)},
            dedupe_key=str(uuid4()),
        )
    )


async def enqueue_for_call(
    session: AsyncSession,
    tenant_id: UUID,
    kind: str,
    call_id: UUID,
    delay: timedelta = timedelta(0),
) -> None:
    """One job of this kind per call, however often it is asked for."""
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=kind,
            payload={"call_id": str(call_id)},
            dedupe_key=str(call_id),
            available_at=func.now() + delay,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_reminder(
    session: AsyncSession, tenant_id: UUID, task_id: UUID, remind_at: datetime
) -> None:
    """One job per task and reminder time. A job for a time since changed finds it changed and
    does nothing."""
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=TASK_REMINDER,
            payload={"task_id": str(task_id), "remind_at": remind_at.isoformat()},
            dedupe_key=f"{task_id}:{remind_at.isoformat()}",
            available_at=remind_at,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_document_email(session: AsyncSession, tenant_id: UUID, send_id: UUID) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=DOCUMENT_EMAIL,
            payload={"send_id": str(send_id)},
            dedupe_key=str(send_id),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_customer_email(session: AsyncSession, tenant_id: UUID, message_id: UUID) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=CUSTOMER_EMAIL,
            payload={"message_id": str(message_id)},
            dedupe_key=str(message_id),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_appointment_reminder(
    session: AsyncSession,
    tenant_id: UUID,
    appointment_id: UUID,
    starts_at: datetime,
    remind_at: datetime,
) -> None:
    """One job per appointment and start time. A job for a time since changed does nothing."""
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=APPOINTMENT_REMINDER,
            payload={"appointment_id": str(appointment_id), "starts_at": starts_at.isoformat()},
            dedupe_key=f"{appointment_id}:{starts_at.isoformat()}",
            available_at=remind_at,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_automation_run(
    session: AsyncSession, tenant_id: UUID, run_id: UUID, due_at: datetime
) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=AUTOMATION_RUN,
            payload={"run_id": str(run_id)},
            dedupe_key=str(run_id),
            available_at=due_at,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_supply_order(session: AsyncSession, tenant_id: UUID, order_id: UUID) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=SUPPLY_ORDER,
            payload={"order_id": str(order_id)},
            dedupe_key=str(order_id),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_newsletter_batch(
    session: AsyncSession, tenant_id: UUID, newsletter_id: UUID, batch: int, delay: timedelta
) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=NEWSLETTER_BATCH,
            payload={"newsletter_id": str(newsletter_id), "batch": batch},
            dedupe_key=f"{newsletter_id}:{batch}",
            available_at=func.now() + delay,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_newsletter_test(
    session: AsyncSession, tenant_id: UUID, newsletter_id: UUID, user_id: UUID
) -> None:
    """A copy for the person who asked, each time they ask."""
    await session.execute(
        insert(OutboxEvent)
        .inline()
        .values(
            tenant_id=tenant_id,
            kind=NEWSLETTER_TEST,
            payload={"newsletter_id": str(newsletter_id), "user_id": str(user_id)},
            dedupe_key=str(uuid4()),
        )
    )


async def enqueue_quickbooks_invoice(
    session: AsyncSession, tenant_id: UUID, document_id: UUID
) -> None:
    """Each time it is asked for: the job looks at what is left to do."""
    await session.execute(
        insert(OutboxEvent)
        .inline()
        .values(
            tenant_id=tenant_id,
            kind=QUICKBOOKS_INVOICE,
            payload={"document_id": str(document_id)},
            dedupe_key=str(uuid4()),
        )
    )


async def enqueue_zapier_event(
    session: AsyncSession, tenant_id: UUID, hook_id: UUID, event: str, subject_id: UUID
) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=ZAPIER_EVENT,
            payload={"hook_id": str(hook_id), "event": event, "subject_id": str(subject_id)},
            dedupe_key=f"{hook_id}:{subject_id}",
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_number(session: AsyncSession, tenant_id: UUID, number_id: UUID) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=NUMBER_PURCHASE,
            payload={"number_id": str(number_id)},
            dedupe_key=str(number_id),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_outbound_call(
    session: AsyncSession, tenant_id: UUID, call_id: UUID, due_at: datetime
) -> None:
    """One job per call and time. The call's own record decides whether it is dialled."""
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=OUTBOUND_CALL,
            payload={"call_id": str(call_id)},
            dedupe_key=f"{call_id}:{due_at.isoformat()}",
            available_at=due_at,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_embedding(
    session: AsyncSession, tenant_id: UUID, document_id: UUID, model: str
) -> None:
    """Numbers for a document's passages. The key names the model, as the hourly sweep does."""
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=EMBED_DOCUMENT,
            payload={"document_id": str(document_id)},
            dedupe_key=f"{document_id}:{model}",
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_briefing_email(
    session: AsyncSession, tenant_id: UUID, user_id: UUID, day: date
) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=BRIEFING_EMAIL,
            payload={"user_id": str(user_id), "day": day.isoformat()},
            dedupe_key=f"{day}:{user_id}",
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def enqueue_billing(
    session: AsyncSession,
    tenant_id: UUID,
    kind: str,
    *,
    key: str,
    payload: dict[str, Any] | None = None,
    delay: timedelta = timedelta(0),
) -> None:
    await session.execute(
        pg_insert(OutboxEvent)
        .values(
            tenant_id=tenant_id,
            kind=kind,
            payload=payload or {},
            dedupe_key=key,
            available_at=func.now() + delay,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "dedupe_key"])
    )


async def queue_billing_checks(session: AsyncSession) -> int:
    """Across businesses: a check for each one with a plan, unless one is already queued."""
    return int(await session.scalar(select(func.queue_billing_checks())) or 0)


async def queue_briefings(session: AsyncSession, now: datetime) -> int:
    """Across businesses: today's briefing for each one whose chosen time has come."""
    return int(await session.scalar(select(func.queue_briefings(now))) or 0)


async def queue_automations(session: AsyncSession, now: datetime) -> int:
    """Across businesses: each scheduled automation whose time has come."""
    return int(await session.scalar(select(func.queue_automations(now))) or 0)


async def queue_supplies(session: AsyncSession, now: datetime) -> int:
    """Across businesses: today's orders to prepare, for each one with any due."""
    return int(await session.scalar(select(func.queue_supplies(now))) or 0)


async def queue_missing_embeddings(session: AsyncSession, model: str) -> int:
    """Across businesses: one job per document whose passages have no numbers from `model`."""
    return int(await session.scalar(select(func.queue_missing_embeddings(model))) or 0)


async def queue_calendar_syncs(session: AsyncSession) -> int:
    """Across businesses: a sync for each connected calendar, unless one is already queued."""
    return int(await session.scalar(select(func.queue_calendar_syncs())) or 0)


async def forget_finished(session: AsyncSession, now: datetime) -> int:
    """Across businesses: records of jobs that were done, and of providers' requests, once old."""
    query = select(func.forget_finished_work(now - KEEP_FINISHED, FORGET_AT_ONCE))
    return int(await session.scalar(query) or 0)


async def _add(session: AsyncSession, kind: str, payload: dict[str, Any]) -> None:
    # `inline` avoids RETURNING, which needs read access the application does not have.
    await session.execute(
        insert(OutboxEvent)
        .inline()
        .values(kind=kind, payload=payload, dedupe_key=str(uuid4()), tenant_id=None)
    )
