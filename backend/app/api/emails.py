"""Emails to customers. Owners and admins read, write and approve; owners set the rules."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.fields import Changes, Email, EmailBody, Input, Name
from app.auth.tenancy import CurrentBusiness
from app.services import customer_emails as service

Category = Literal[
    "owner", "assistant", "appointment_confirmed", "appointment_changed", "appointment_reminder"
]
RuleCategory = Literal["appointment_confirmed", "appointment_changed", "appointment_reminder"]
Mode = Literal["off", "draft", "send"]


class CustomerEmail(BaseModel):
    id: UUID
    category: Category = Field(
        description="Who or what wrote it: a person, the assistant on a call, or a rule's "
        "appointment email"
    )
    status: Literal["draft", "queued", "sent", "discarded"]
    to_email: str
    address_from_caller: bool = Field(
        description="The address was heard on a call, not taken from the customer's record"
    )
    subject: str
    body: str
    customer_id: UUID | None
    customer_name: str | None
    appointment_id: UUID | None
    call_id: UUID | None
    held_reason: str | None = Field(description="Why one a rule would send is waiting instead")
    sent_by_rule: bool = Field(description="Queued by the business's rule, with no one approving")
    created_at: datetime
    approved_at: datetime | None
    sent_at: datetime | None


class NewEmail(Input):
    subject: Name
    body: EmailBody
    to_email: Email | None = Field(None, description="Left out: the customer's own address")
    customer_id: UUID | None = None
    send: bool = Field(False, description="Send now. Otherwise it is kept as a draft")


class EmailChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"subject", "body", "to_email"})
    subject: Name | None = None
    body: EmailBody | None = None
    to_email: Email | None = None


class EmailRules(BaseModel):
    appointment_confirmed: Mode
    appointment_changed: Mode = Field(description="Moved, cancelled or declined")
    appointment_reminder: Mode = Field(description="The day before")


class RuleChange(Input):
    category: RuleCategory
    mode: Mode


def email(row: service.MessageRow) -> CustomerEmail:
    m = row.message
    return CustomerEmail(
        id=m.id,
        category=m.category,
        status=m.status,
        to_email=m.to_email,
        address_from_caller=m.address_from_caller,
        subject=m.subject,
        body=m.body,
        customer_id=m.customer_id,
        customer_name=row.customer_name,
        appointment_id=m.appointment_id,
        call_id=m.call_id,
        held_reason=m.held_reason,
        sent_by_rule=m.status in ("queued", "sent") and m.approved_by is None,
        created_at=m.created_at,
        approved_at=m.approved_at,
        sent_at=m.sent_at,
    )


router = APIRouter(tags=["emails"])


@router.get("/emails")
async def list_emails(
    current: CurrentBusiness,
    status: service.Status = "waiting",
    customer_id: UUID | None = None,
) -> list[CustomerEmail]:
    """`waiting`: drafts, oldest first. `sent`: queued and sent, newest first. Up to 200."""
    async with current.open("admin") as access:
        rows = await service.list_messages(access, status, customer_id)
        return [email(r) for r in rows]


@router.post("/emails", status_code=201)
async def write_email(body: NewEmail, current: CurrentBusiness) -> CustomerEmail:
    """`422 email_needed` with no address given and none on the customer's record."""
    async with current.open("admin") as access:
        made = await service.write(
            access,
            subject=body.subject,
            body=body.body,
            to=body.to_email,
            customer_id=body.customer_id,
            send=body.send,
        )
        return email(await service.get_message(access, made))


@router.get("/emails/rules")
async def get_rules(current: CurrentBusiness) -> EmailRules:
    async with current.open("admin") as access:
        return EmailRules.model_validate(await service.rules(access))


@router.put("/emails/rules")
async def set_rule(body: RuleChange, current: CurrentBusiness) -> EmailRules:
    """Owners only. `send` lets that category go without approval."""
    async with current.open("owner") as access:
        await service.set_rule(access, body.category, body.mode)
        return EmailRules.model_validate(await service.rules(access))


@router.get("/emails/{email_id}")
async def get_email(email_id: UUID, current: CurrentBusiness) -> CustomerEmail:
    async with current.open("admin") as access:
        return email(await service.get_message(access, email_id))


@router.patch("/emails/{email_id}")
async def edit_email(email_id: UUID, body: EmailChanges, current: CurrentBusiness) -> CustomerEmail:
    """Drafts only: `409 not_a_draft` otherwise."""
    async with current.open("admin") as access:
        await service.edit(access, email_id, body.sent())
        return email(await service.get_message(access, email_id))


@router.post("/emails/{email_id}/send")
async def send_email(email_id: UUID, current: CurrentBusiness) -> CustomerEmail:
    """The approval: it is queued and sent once. `429 too_many_emails` after 100 in an hour."""
    async with current.open("admin") as access:
        await service.approve(access, email_id)
        return email(await service.get_message(access, email_id))


@router.post("/emails/{email_id}/discard")
async def discard_email(email_id: UUID, current: CurrentBusiness) -> CustomerEmail:
    async with current.open("admin") as access:
        await service.discard(access, email_id)
        return email(await service.get_message(access, email_id))
