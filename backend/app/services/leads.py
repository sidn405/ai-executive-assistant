"""Leads: work a customer might give the business, and how far it got.

The estimated value is only ever entered by the owner or an admin. A lead made from a call
has none: the assistant never guesses what work is worth. Estimates are never revenue.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import Call, Customer, Lead
from app.services import audit
from app.services.automation_events import happened
from app.services.customers import changeable

Stage = Literal["new", "contacted", "quoted", "won", "lost"]
OPEN: tuple[Stage, ...] = ("new", "contacted", "quoted")
CLOSED: tuple[Stage, ...] = ("won", "lost")
FROM_CALLS = ("booking", "quote")  # the requests that are work a caller wants
LIMIT = 500


@dataclass(frozen=True)
class LeadRow:
    lead: Lead
    customer_name: str | None


async def list_leads(
    access: Access, *, stage: Stage | Literal["open"] | None = None, customer_id: UUID | None = None
) -> list[LeadRow]:
    """Open ones first, then the most recently changed."""
    query = _query().order_by(Lead.closed_at.is_not(None), Lead.updated_at.desc(), Lead.id)
    if stage == "open":
        query = query.where(Lead.stage.in_(OPEN))
    elif stage is not None:
        query = query.where(Lead.stage == stage)
    if customer_id is not None:
        query = query.where(Lead.customer_id == customer_id)
    rows = (await access.session.execute(query.limit(LIMIT))).all()
    return [LeadRow(lead, name) for lead, name in rows]


async def get_lead(access: Access, lead_id: UUID) -> LeadRow:
    row = (await access.session.execute(_query().where(Lead.id == lead_id))).first()
    if row is None:
        raise AppError(404, "not_found", "There is no such lead.")
    return LeadRow(row[0], row[1])


def _query() -> Any:
    return select(Lead, Customer.display_name).join(Customer, Customer.id == Lead.customer_id)


async def create(
    access: Access,
    *,
    customer_id: UUID,
    title: str,
    stage: Stage,
    estimated_value_cents: int | None,
) -> UUID:
    await changeable(access, customer_id)
    lead = Lead(
        tenant_id=access.tenant_id,
        customer_id=customer_id,
        title=title,
        stage=stage,
        source="manual",
        estimated_value_cents=estimated_value_cents,
        closed_at=func.now() if stage in CLOSED else None,
    )
    access.session.add(lead)
    await access.session.flush()
    audit.record(
        access,
        "lead.create",
        target=lead.id,
        changes={"stage": stage, "estimated_value_cents": estimated_value_cents},
    )
    await happened(access.session, access.tenant_id, "lead_added", lead.id)
    if stage == "won":
        await happened(access.session, access.tenant_id, "lead_won", lead.id)
    return lead.id


async def update(access: Access, lead_id: UUID, changes: dict[str, Any]) -> None:
    lead = await access.session.scalar(select(Lead).where(Lead.id == lead_id).with_for_update())
    if lead is None:
        raise AppError(404, "not_found", "There is no such lead.")
    changes = {k: v for k, v in changes.items() if getattr(lead, k) != v}
    if not changes:
        return
    if "stage" in changes:
        closing = changes["stage"] in CLOSED
        if closing and lead.stage not in CLOSED:
            lead.closed_at = func.now()
        elif not closing:
            lead.closed_at = None  # reopened
    for name, value in changes.items():
        setattr(lead, name, value)
    logged: dict[str, Any] = {"fields": sorted(changes)}
    logged |= {k: changes[k] for k in ("stage", "estimated_value_cents") if k in changes}
    audit.record(access, "lead.update", target=lead_id, changes=logged)
    if changes.get("stage") == "won":
        await happened(access.session, access.tenant_id, "lead_won", lead_id)


async def from_call(
    session: AsyncSession, tenant_id: UUID, call: Call, requests: Sequence[tuple[str, str]]
) -> None:
    """A new lead when the caller asked for a booking or a quote. One per call, with no value."""
    wanted = [details for kind, details in requests if kind in FROM_CALLS]
    if not wanted or call.customer_id is None:
        return
    title = re.sub(r"\s+", " ", wanted[0]).strip()[:200] or "Asked for work"
    added = await session.scalar(
        insert(Lead)
        .values(
            tenant_id=tenant_id,
            customer_id=call.customer_id,
            call_id=call.id,
            title=title,
            source="call",
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "call_id"])
        .returning(Lead.id)
    )
    if added is not None:
        await happened(session, tenant_id, "lead_added", added)
