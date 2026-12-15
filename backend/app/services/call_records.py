"""Calls, callers and the decisions waiting for the owner, as the dashboard shows them.

Everything here is the business's own data, read through the membership check. Transcripts
and caller numbers are personal data, so these are for owners and admins.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    ApprovalRequest,
    Call,
    CallSummary,
    Customer,
    CustomerContact,
    Message,
)
from app.services import audit
from app.services.relay import NOTE

PAGE = 50


@dataclass(frozen=True)
class CallRow:
    call: Call
    summary: CallSummary | None
    customer_name: str | None


@dataclass(frozen=True)
class Line:
    speaker: Literal["caller", "assistant", "phone_system"]
    text: str


@dataclass(frozen=True)
class CallDetail:
    row: CallRow
    transcript: list[Line] | None  # None once erased, or if nothing was said
    approvals: Sequence[ApprovalRequest]


async def list_calls(
    access: Access, *, before: datetime | None = None, customer_id: UUID | None = None
) -> list[CallRow]:
    query = (
        select(Call, CallSummary, Customer.display_name)
        .outerjoin(CallSummary, CallSummary.call_id == Call.id)
        .outerjoin(Customer, Customer.id == Call.customer_id)
        .order_by(Call.created_at.desc())
        .limit(PAGE)
    )
    if before is not None:
        query = query.where(Call.created_at < before)
    if customer_id is not None:
        query = query.where(Call.customer_id == customer_id)
    rows = await access.session.execute(query)
    return [CallRow(call, summary, name) for call, summary, name in rows.all()]


async def get_call(access: Access, call_id: UUID) -> CallDetail:
    found = (
        await access.session.execute(
            select(Call, CallSummary, Customer.display_name)
            .outerjoin(CallSummary, CallSummary.call_id == Call.id)
            .outerjoin(Customer, Customer.id == Call.customer_id)
            .where(Call.id == call_id)
        )
    ).first()
    if found is None:
        raise AppError(404, "not_found", "There is no such call.")
    call, summary, name = found
    transcript = None
    if call.conversation_id is not None and call.transcript_erased_at is None:
        transcript = await _transcript(access, call.conversation_id)
    approvals = (
        await access.session.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.call_id == call.id)
            .order_by(ApprovalRequest.created_at)
        )
    ).all()
    return CallDetail(CallRow(call, summary, name), transcript or None, approvals)


async def _transcript(access: Access, conversation_id: UUID) -> list[Line]:
    rows = await access.session.execute(
        select(Message.role, Message.content)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.sequence)
    )
    lines: list[Line] = []
    for role, content in rows.all():
        for block in content:
            text = str(block.get("text", "")).strip() if block.get("type") == "text" else ""
            if not text:
                continue  # lookups and thinking are not part of what was said
            if role == "assistant":
                lines.append(Line("assistant", text))
            elif text.startswith(NOTE):
                lines.append(Line("phone_system", text.removeprefix(NOTE)))
            else:
                lines.append(Line("caller", text))
    return lines


@dataclass(frozen=True)
class CustomerRow:
    customer: Customer
    phones: list[str]
    calls: int
    last_call_at: datetime | None


async def list_customers(access: Access) -> list[CustomerRow]:
    return await _customers(access, None)


async def get_customer(access: Access, customer_id: UUID) -> CustomerRow:
    found = await _customers(access, customer_id)
    if not found:
        raise AppError(404, "not_found", "There is no such customer.")
    return found[0]


async def _customers(access: Access, customer_id: UUID | None) -> list[CustomerRow]:
    calls = aliased(Call)
    counted = (
        select(
            calls.customer_id,
            func.count().label("calls"),
            func.max(calls.created_at).label("last_call_at"),
        )
        .group_by(calls.customer_id)
        .subquery()
    )
    query = (
        select(Customer, counted.c.calls, counted.c.last_call_at)
        .outerjoin(counted, counted.c.customer_id == Customer.id)
        .order_by(func.coalesce(counted.c.last_call_at, Customer.created_at).desc())
        .limit(500)
    )
    if customer_id is not None:
        query = query.where(Customer.id == customer_id)
    rows = (await access.session.execute(query)).all()
    ids = [customer.id for customer, _, _ in rows]
    phones: dict[UUID, list[str]] = {}
    if ids:
        contacts = await access.session.execute(
            select(CustomerContact.customer_id, CustomerContact.value)
            .where(CustomerContact.customer_id.in_(ids), CustomerContact.kind == "phone")
            .order_by(CustomerContact.created_at)
        )
        for owner, value in contacts.all():
            phones.setdefault(owner, []).append(value)
    return [
        CustomerRow(customer, phones.get(customer.id, []), count or 0, last)
        for customer, count, last in rows
    ]


Status = Literal["pending", "approved", "declined"]


@dataclass(frozen=True)
class ApprovalRow:
    approval: ApprovalRequest
    customer_name: str | None
    from_number: str | None


async def list_approvals(
    access: Access, status: Status | None, *, approval_id: UUID | None = None
) -> list[ApprovalRow]:
    query = (
        select(ApprovalRequest, Customer.display_name, Call.from_number)
        .outerjoin(Customer, Customer.id == ApprovalRequest.customer_id)
        .outerjoin(Call, Call.id == ApprovalRequest.call_id)
        .order_by(ApprovalRequest.created_at.desc())
        .limit(200)
    )
    if status is not None:
        query = query.where(ApprovalRequest.status == status)
    if approval_id is not None:
        query = query.where(ApprovalRequest.id == approval_id)
    rows = await access.session.execute(query)
    return [ApprovalRow(a, name, number) for a, name, number in rows.all()]


async def decide(
    access: Access, approval_id: UUID, decision: Literal["approved", "declined"]
) -> ApprovalRequest:
    """Records the owner's decision. It books, sends and promises nothing: the owner contacts
    the caller themselves, until bookings come in Phase 3."""
    approval = await access.session.scalar(
        select(ApprovalRequest).where(ApprovalRequest.id == approval_id).with_for_update()
    )
    if approval is None:
        raise AppError(404, "not_found", "There is no such request.")
    if approval.status != "pending":
        raise AppError(409, "already_decided", "This request has already been decided.")
    approval.status = decision
    approval.decided_by = access.user_id
    approval.decided_at = func.now()
    audit.record(access, "approval.decide", target=approval.id, changes={"decision": decision})
    await access.session.flush()
    await access.session.refresh(approval)
    return approval
