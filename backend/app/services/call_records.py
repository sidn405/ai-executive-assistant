"""Calls, callers and the decisions waiting for the owner, as the dashboard shows them.

Everything here is the business's own data, read through the membership check. Transcripts
and caller numbers are personal data, so these are for owners and admins.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select, update

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    Appointment,
    ApprovalRequest,
    BillingDocument,
    Call,
    CallSummary,
    Customer,
    Lead,
    Message,
    Task,
)
from app.services import audit, customers
from app.services.calls import lock_times
from app.services.names import names_differ
from app.services.relay import NOTE

PAGE = 50
NameChoice = Literal["rename", "new_customer", "keep"]


@dataclass(frozen=True)
class CallRow:
    call: Call
    summary: CallSummary | None
    customer_name: str | None

    @property
    def caller_name_differs(self) -> bool:
        """The caller gave another name than the customer's, and the owner hasn't kept it."""
        said = self.summary.caller_name if self.summary else None
        return (
            self.call.direction == "inbound"  # someone else may answer a customer's phone
            and self.call.caller_name_kept_at is None
            and names_differ(self.customer_name, said)
        )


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


async def settle_caller_name(access: Access, call_id: UUID, choice: NameChoice) -> CallRow:
    """The owner's answer when a caller gave another name than the customer the number belongs
    to: rename the customer, move this call and what came of it to a new customer, or keep it.
    The phone number stays with the customer it belongs to: a number is one customer's."""
    await lock_times(access.session, access.tenant_id)
    row = (await get_call(access, call_id)).row
    if not row.caller_name_differs or row.call.customer_id is None or row.summary is None:
        raise AppError(409, "names_match", "This caller's name already matches the customer.")
    customer = await customers.changeable(access, row.call.customer_id)
    said = row.summary.caller_name
    moved: dict[str, int] = {}
    if choice == "keep":
        row.call.caller_name_kept_at = func.now()
    elif choice == "rename":
        customer.display_name = said
    else:
        new = Customer(tenant_id=access.tenant_id, display_name=said, source="phone")
        access.session.add(new)
        await access.session.flush()
        row.call.customer_id = new.id
        for name, table in (
            ("requests", ApprovalRequest),
            ("leads", Lead),
            ("tasks", Task),
            ("appointments", Appointment),
            ("documents", BillingDocument),
        ):
            result = await access.session.execute(
                update(table)
                .where(table.call_id == call_id)
                .values(customer_id=new.id)
                .execution_options(synchronize_session=False)
            )
            moved[name] = result.rowcount  # type: ignore[attr-defined]
    await access.session.flush()
    # Without the names: the audit log keeps no personal free text.
    audit.record(access, "call.caller_name", target=call_id, changes={"choice": choice, **moved})
    return (await get_call(access, call_id)).row
