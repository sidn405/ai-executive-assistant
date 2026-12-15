"""Call history, customers and the decisions waiting for the owner. Owners and admins only:
transcripts and callers' numbers are personal data."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth.tenancy import CurrentBusiness
from app.services import call_records as service

router = APIRouter(tags=["calls"])


class Summary(BaseModel):
    source: Literal["claude", "mock", "silent", "unavailable"] = Field(
        description="mock: written by the practice model, not Claude"
    )
    caller_name: str | None
    reason: str | None
    summary: str
    message: str | None
    urgent: bool


class CallItem(BaseModel):
    id: UUID
    started_at: datetime
    from_number: str | None = Field(description="None when the caller withheld it")
    customer_id: UUID | None
    customer_name: str | None
    status: Literal["ringing", "in_progress", "completed", "failed"]
    duration_seconds: int | None
    transfer_status: Literal["requested", "answered", "unanswered"] | None
    screened_as_spam: bool
    fallback: Literal["message_mode", "speech"] | None
    summary: Summary | None = Field(description="None until written, about a minute after")


class TranscriptLine(BaseModel):
    speaker: Literal["caller", "assistant", "phone_system"]
    text: str


class Approval(BaseModel):
    id: UUID
    created_at: datetime
    kind: Literal["booking", "quote", "callback", "price_exception", "other"]
    details: str
    status: Literal["pending", "approved", "declined"]
    decided_at: datetime | None
    call_id: UUID | None
    customer_id: UUID | None
    customer_name: str | None
    from_number: str | None


class CallDetail(CallItem):
    transcript: list[TranscriptLine] | None = Field(
        description="None once erased, after the period set under Business details"
    )
    transcript_expires_at: datetime
    approvals: list[Approval]


class CustomerItem(BaseModel):
    id: UUID
    display_name: str | None
    source: Literal["phone", "manual"]
    phones: list[str]
    calls: int
    first_seen_at: datetime
    last_call_at: datetime | None


class Decision(BaseModel):
    decision: Literal["approved", "declined"]


def call_item(row: service.CallRow) -> dict[str, object]:
    call, summary = row.call, row.summary
    return {
        "id": call.id,
        "started_at": call.created_at,
        "from_number": call.from_number,
        "customer_id": call.customer_id,
        "customer_name": row.customer_name,
        "status": call.status,
        "duration_seconds": call.duration_seconds,
        "transfer_status": call.transfer_status,
        "screened_as_spam": call.screened_as_spam,
        "fallback": call.fallback,
        "summary": Summary(
            source=summary.source,
            caller_name=summary.caller_name,
            reason=summary.reason,
            summary=summary.summary,
            message=summary.message,
            urgent=summary.urgent,
        )
        if summary
        else None,
    }


def approval(row: service.ApprovalRow) -> Approval:
    a = row.approval
    return Approval(
        id=a.id,
        created_at=a.created_at,
        kind=a.kind,
        details=a.details,
        status=a.status,
        decided_at=a.decided_at,
        call_id=a.call_id,
        customer_id=a.customer_id,
        customer_name=row.customer_name,
        from_number=row.from_number,
    )


def customer(row: service.CustomerRow) -> CustomerItem:
    return CustomerItem(
        id=row.customer.id,
        display_name=row.customer.display_name,
        source=row.customer.source,
        phones=row.phones,
        calls=row.calls,
        first_seen_at=row.customer.created_at,
        last_call_at=row.last_call_at,
    )


@router.get("/calls")
async def list_calls(
    current: CurrentBusiness, before: datetime | None = None, customer_id: UUID | None = None
) -> list[CallItem]:
    """Newest first, 50 at a time. For the next page, pass the last call's `started_at` as
    `before`."""
    async with current.open("admin") as access:
        rows = await service.list_calls(access, before=before, customer_id=customer_id)
        return [CallItem.model_validate(call_item(r)) for r in rows]


@router.get("/calls/{call_id}")
async def get_call(current: CurrentBusiness, call_id: UUID) -> CallDetail:
    async with current.open("admin") as access:
        found = await service.get_call(access, call_id)
        return CallDetail.model_validate(
            call_item(found.row)
            | {
                "transcript": [
                    TranscriptLine(speaker=x.speaker, text=x.text) for x in found.transcript
                ]
                if found.transcript
                else None,
                "transcript_expires_at": found.row.call.transcript_expires_at,
                "approvals": [
                    approval(
                        service.ApprovalRow(a, found.row.customer_name, found.row.call.from_number)
                    )
                    for a in found.approvals
                ],
            }
        )


@router.get("/customers")
async def list_customers(current: CurrentBusiness) -> list[CustomerItem]:
    async with current.open("admin") as access:
        return [customer(r) for r in await service.list_customers(access)]


@router.get("/customers/{customer_id}")
async def get_customer(current: CurrentBusiness, customer_id: UUID) -> CustomerItem:
    async with current.open("admin") as access:
        return customer(await service.get_customer(access, customer_id))


@router.get("/approvals")
async def list_approvals(
    current: CurrentBusiness, status: service.Status | None = None
) -> list[Approval]:
    async with current.open("admin") as access:
        return [approval(r) for r in await service.list_approvals(access, status)]


@router.post("/approvals/{approval_id}/decision")
async def decide(current: CurrentBusiness, approval_id: UUID, given: Decision) -> Approval:
    """Records the decision. It books, sends and promises nothing: the owner contacts the
    caller. Each request is decided once."""
    async with current.open("admin") as access:
        await service.decide(access, approval_id, given.decision)
        [row] = await service.list_approvals(access, None, approval_id=approval_id)
        return approval(row)
