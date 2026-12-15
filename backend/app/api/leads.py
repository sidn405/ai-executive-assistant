"""Leads. Owners and admins only, like the customers they belong to."""

from datetime import datetime
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.fields import Changes, Input, Name
from app.auth.tenancy import CurrentBusiness
from app.services import leads as service

router = APIRouter(tags=["leads"])

# Strict: a value sent as text or with a decimal point is refused, not rounded.
Cents = Annotated[int, Field(strict=True, ge=0, le=100_000_000, description="In cents")]


class Lead(BaseModel):
    id: UUID
    customer_id: UUID
    customer_name: str | None
    call_id: UUID | None = Field(description="The call it came from, if any")
    title: str
    stage: service.Stage
    source: Literal["call", "manual"]
    estimated_value_cents: Cents | None = Field(
        description="The owner's own estimate, never set by the assistant. Not revenue"
    )
    created_at: datetime
    closed_at: datetime | None = Field(description="When it was marked won or lost")


class NewLead(Input):
    customer_id: UUID
    title: Name
    stage: service.Stage = "new"
    estimated_value_cents: Cents | None = None


class LeadChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"title", "stage"})
    title: Name | None = None
    stage: service.Stage | None = None
    estimated_value_cents: Cents | None = None


def lead(row: service.LeadRow) -> Lead:
    x = row.lead
    return Lead(
        id=x.id,
        customer_id=x.customer_id,
        customer_name=row.customer_name,
        call_id=x.call_id,
        title=x.title,
        stage=x.stage,
        source=x.source,
        estimated_value_cents=x.estimated_value_cents,
        created_at=x.created_at,
        closed_at=x.closed_at,
    )


@router.get("/leads")
async def list_leads(
    current: CurrentBusiness,
    stage: service.Stage | Literal["open"] | None = None,
    customer_id: UUID | None = None,
) -> list[Lead]:
    """Open ones first, then the most recently changed; up to 500."""
    async with current.open("admin") as access:
        rows = await service.list_leads(access, stage=stage, customer_id=customer_id)
        return [lead(r) for r in rows]


@router.post("/leads", status_code=201)
async def create_lead(body: NewLead, current: CurrentBusiness) -> Lead:
    async with current.open("admin") as access:
        lead_id = await service.create(access, **body.model_dump())
        return lead(await service.get_lead(access, lead_id))


@router.get("/leads/{lead_id}")
async def get_lead(lead_id: UUID, current: CurrentBusiness) -> Lead:
    async with current.open("admin") as access:
        return lead(await service.get_lead(access, lead_id))


@router.patch("/leads/{lead_id}")
async def update_lead(lead_id: UUID, body: LeadChanges, current: CurrentBusiness) -> Lead:
    """Marking it won or lost closes it; any other stage reopens it. Leads aren't deleted."""
    async with current.open("admin") as access:
        await service.update(access, lead_id, body.sent())
        return lead(await service.get_lead(access, lead_id))
