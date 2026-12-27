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
    direction: Literal["inbound", "outbound"]
    from_number: str | None = Field(
        description="None when the caller withheld it. On an outbound call, the number called"
    )
    owner: bool = Field(description="The owner on their own line, not a caller")
    customer_id: UUID | None
    customer_name: str | None
    status: Literal["ringing", "in_progress", "completed", "failed"]
    duration_seconds: int | None
    transfer_status: Literal["requested", "answered", "unanswered"] | None
    screened_as_spam: bool
    fallback: Literal["message_mode", "speech"] | None
    summary: Summary | None = Field(description="None until written, about a minute after")
    caller_name_differs: bool = Field(
        description="The caller gave another name than the customer's, not yet settled"
    )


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


class Decision(BaseModel):
    decision: Literal["approved", "declined"]


class NameSettled(BaseModel):
    choice: service.NameChoice = Field(
        description="rename: the customer takes the caller's name. new_customer: this call and "
        "its quote, appointment, lead, task and requests move to a new customer with the "
        "caller's name; the number stays. keep: leave it, and stop flagging it"
    )


def call_item(row: service.CallRow) -> dict[str, object]:
    call, summary = row.call, row.summary
    return {
        "id": call.id,
        "started_at": call.created_at,
        "direction": call.direction,
        "from_number": call.from_number,
        "owner": call.owner_id is not None,
        "customer_id": call.customer_id,
        "customer_name": row.customer_name,
        "status": call.status,
        "duration_seconds": call.duration_seconds,
        "transfer_status": call.transfer_status,
        "screened_as_spam": call.screened_as_spam,
        "fallback": call.fallback,
        "caller_name_differs": row.caller_name_differs,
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


@router.post("/calls/{call_id}/caller-name")
async def settle_caller_name(
    current: CurrentBusiness, call_id: UUID, given: NameSettled
) -> CallItem:
    """`409 names_match` when there is nothing to settle. Audited, without the names."""
    async with current.open("admin") as access:
        row = await service.settle_caller_name(access, call_id, given.choice)
        return CallItem.model_validate(call_item(row))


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
