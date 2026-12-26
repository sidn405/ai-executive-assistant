"""Noting, inside the change itself, that QuickBooks or Zapier should hear of it.

Nothing is sent here: a job is saved with the change, so it exists exactly when the change does.
`app.services.quickbooks` and `app.services.zapier` do the work later.
"""

from typing import Literal, get_args
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import QuickBooksConnection, QuickBooksInvoice, ZapierHook
from app.services import outbox

ZapierEvent = Literal[
    "customer_added",
    "lead_added",
    "lead_won",
    "appointment_confirmed",
    "quote_accepted",
    "invoice_issued",
    "invoice_paid",
    "caller_message",
    "task_added",
    "task_done",
]
ZAPIER_EVENTS: tuple[ZapierEvent, ...] = get_args(ZapierEvent)
_BY_ZAPIER = "by_zapier"


def acting_for_zapier(session: AsyncSession) -> None:
    """From here on, Zapier did what happens in this transaction, so it isn't told of it: a Zap
    that adds a customer for each customer added would never stop."""
    session.info[_BY_ZAPIER] = True


async def tell_zapier(session: AsyncSession, tenant_id: UUID, event: str, subject_id: UUID) -> None:
    """Once for each Zap and thing it happened to."""
    if event not in ZAPIER_EVENTS or session.info.get(_BY_ZAPIER):
        return
    for hook_id in await session.scalars(select(ZapierHook.id).where(ZapierHook.event == event)):
        await outbox.enqueue_zapier_event(session, tenant_id, hook_id, event, subject_id)


async def invoice_issued(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    """Only while QuickBooks is connected: earlier invoices stay out of it."""
    connected = await session.scalar(
        select(QuickBooksConnection.id).where(QuickBooksConnection.credentials.is_not(None))
    )
    if connected is None:
        return
    await session.execute(
        insert(QuickBooksInvoice)
        .values(tenant_id=tenant_id, document_id=document_id)
        .on_conflict_do_nothing(index_elements=["tenant_id", "document_id"])
    )
    await outbox.enqueue_quickbooks_invoice(session, tenant_id, document_id)


async def invoice_closed(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    """Paid or void. While QuickBooks is disconnected it waits, for the same company again."""
    known = await session.scalar(
        update(QuickBooksInvoice)
        .where(QuickBooksInvoice.document_id == document_id)
        .values(status="waiting", problem=None, problem_code=None, updated_at=func.now())
        .returning(QuickBooksInvoice.id)
    )
    if known is not None:
        await outbox.enqueue_quickbooks_invoice(session, tenant_id, document_id)
