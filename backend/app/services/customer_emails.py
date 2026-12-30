"""Emails to customers: drafts, approval, and the rules for those made from stored records.

An email leaves only once it is `queued`, which takes one of two things: an owner or admin
approving it, or a rule of the owner's. There are rules for emails written here from stored
appointments (confirmed, changed, a reminder the day before), and an automation may send the
owner's own words. What the assistant or a person wrote never goes without approval, and the
database refuses an assistant's email that is queued with no one approving it. More than
`AUTOMATIC_PER_HOUR` automatic emails in an hour wait as drafts, so a loop or a bad change can't
flood the customers.

Each queued email is one outbox job, which sends it at most once: it locks the email, sends only
while it is queued, and gives the mail provider a key that makes a repeat do nothing. It goes
from the app's address under the business's name, with replies to the business.

Bodies are never logged or audited.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select, update

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import TransactionalMailer
from app.models import (
    Appointment,
    BusinessProfile,
    Call,
    Customer,
    CustomerContact,
    EmailMessage,
    EmailRule,
    Service,
)
from app.models.email import RULE_CATEGORIES
from app.services import audit, outbox
from app.services.calls import CallerLine

log = structlog.get_logger()

Category = Literal[
    "owner",
    "assistant",
    "appointment_confirmed",
    "appointment_changed",
    "appointment_reminder",
    "payment_link",
    "automation",
]
RuleCategory = Literal["appointment_confirmed", "appointment_changed", "appointment_reminder"]
Mode = Literal["off", "draft", "send"]
Status = Literal["waiting", "sent", "all"]
Event = Literal["confirmed", "moved", "cancelled", "declined"]

AUTOMATIC_PER_HOUR = 20
SENT_PER_HOUR = 100  # approved by people; more is a mistake or a loop
REMINDER_BEFORE = timedelta(hours=24)
LIMIT = 200
ADDRESS = re.compile(r'^[^@\s<>(),;:\\"\[\]]+@[^@\s<>(),;:\\"\[\]]+\.[^@\s<>(),;:\\"\[\].]+$')


@dataclass(frozen=True)
class MessageRow:
    message: EmailMessage
    customer_name: str | None


def _line(text: str | None) -> str:
    """Names and titles may hold a caller's words: one plain line."""
    return " ".join((text or "").split())


# Rules


async def rules(access: Access) -> dict[str, str]:
    stored = dict((await access.session.execute(select(EmailRule.category, EmailRule.mode))).all())
    return {category: stored.get(category, "off") for category in RULE_CATEGORIES}


async def set_rule(access: Access, category: RuleCategory, mode: Mode) -> None:
    found = await access.session.scalar(
        select(EmailRule).where(EmailRule.category == category).with_for_update()
    )
    if found is None:
        access.session.add(
            EmailRule(
                tenant_id=access.tenant_id,
                category=category,
                mode=mode,
                updated_by=access.user_id,
            )
        )
    elif found.mode != mode:
        found.mode, found.updated_by = mode, access.user_id
    else:
        return
    await access.session.flush()
    audit.record(access, "email.rule", changes={"category": category, "mode": mode})


async def _mode(access: Access, category: RuleCategory) -> str:
    return (
        await access.session.scalar(select(EmailRule.mode).where(EmailRule.category == category))
        or "off"
    )


# Reading


def _query() -> Any:
    return select(EmailMessage, Customer.display_name).outerjoin(
        Customer, Customer.id == EmailMessage.customer_id
    )


async def list_messages(
    access: Access, status: Status = "waiting", customer_id: UUID | None = None
) -> list[MessageRow]:
    query = _query()
    if status == "waiting":
        query = query.where(EmailMessage.status == "draft").order_by(EmailMessage.created_at)
    elif status == "sent":
        query = query.where(EmailMessage.status.in_(("queued", "sent"))).order_by(
            EmailMessage.created_at.desc()
        )
    else:
        query = query.order_by(EmailMessage.created_at.desc())
    if customer_id is not None:
        query = query.where(EmailMessage.customer_id == customer_id)
    rows = await access.session.execute(query.order_by(EmailMessage.id).limit(LIMIT))
    return [MessageRow(*row) for row in rows.all()]


async def get_message(access: Access, message_id: UUID) -> MessageRow:
    row = (await access.session.execute(_query().where(EmailMessage.id == message_id))).first()
    if row is None:
        raise AppError(404, "not_found", "There is no such email.")
    return MessageRow(*row)


async def waiting_count(access: Access) -> int:
    return int(
        await access.session.scalar(select(func.count()).where(EmailMessage.status == "draft")) or 0
    )


async def live_customer(access: Access, customer_id: UUID) -> None:
    """Refuses one that doesn't exist or was merged into another."""
    if not await access.session.scalar(
        select(Customer.id).where(Customer.id == customer_id, Customer.merged_into_id.is_(None))
    ):
        raise AppError(404, "not_found", "There is no such customer.")


async def customer_email(access: Access, customer_id: UUID) -> str | None:
    return await access.session.scalar(
        select(CustomerContact.value)
        .where(CustomerContact.customer_id == customer_id, CustomerContact.kind == "email")
        .order_by(CustomerContact.created_at)
        .limit(1)
    )


# Written and approved by people


async def write(
    access: Access,
    *,
    subject: str,
    body: str,
    to: str | None = None,
    customer_id: UUID | None = None,
    send: bool = False,
) -> UUID:
    """A new email from an owner or admin: kept as a draft, or sent now (their approval)."""
    if customer_id is not None:
        await live_customer(access, customer_id)
        if to is None:
            to = await customer_email(access, customer_id)
    if to is None:
        raise AppError(422, "email_needed", "Give an email address to send it to.")
    message = EmailMessage(
        tenant_id=access.tenant_id,
        category="owner",
        status="draft",
        to_email=to,
        subject=subject,
        body=body,
        customer_id=customer_id,
        created_by=access.user_id,
    )
    access.session.add(message)
    await access.session.flush()
    audit.record(access, "email.write", target=message.id)
    if send:
        await _approve(access, message)
    return message.id


async def _locked(access: Access, message_id: UUID) -> EmailMessage:
    found = await access.session.scalar(
        select(EmailMessage).where(EmailMessage.id == message_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such email.")
    return found


async def edit(access: Access, message_id: UUID, changes: dict[str, Any]) -> None:
    """Only a draft changes. Editing an assistant's draft keeps it an assistant's draft."""
    message = await _locked(access, message_id)
    if message.status != "draft":
        raise AppError(409, "not_a_draft", "This email was already sent or discarded.")
    changes = {k: v for k, v in changes.items() if getattr(message, k) != v}
    if not changes:
        return
    if "to_email" in changes:
        message.address_from_caller = False
    for name, value in changes.items():
        setattr(message, name, value)
    audit.record(access, "email.edit", target=message_id, changes={"fields": sorted(changes)})


async def approve(access: Access, message_id: UUID) -> None:
    await _approve(access, await _locked(access, message_id))


async def _approve(access: Access, message: EmailMessage) -> None:
    if message.status != "draft":
        raise AppError(409, "not_a_draft", "This email was already sent or discarded.")
    recent = await access.session.scalar(
        select(func.count()).where(
            EmailMessage.approved_by.is_not(None),
            EmailMessage.approved_at > func.now() - timedelta(hours=1),
        )
    )
    if (recent or 0) >= SENT_PER_HOUR:
        raise AppError(
            429, "too_many_emails", "Many emails were sent in the last hour. Wait a bit."
        )
    message.status = "queued"
    message.approved_by = access.user_id
    message.approved_at = func.now()
    message.held_reason = None
    await access.session.flush()
    await outbox.enqueue_customer_email(access.session, access.tenant_id, message.id)
    audit.record(access, "email.approve", target=message.id, changes={"category": message.category})


async def discard(access: Access, message_id: UUID) -> None:
    message = await _locked(access, message_id)
    if message.status != "draft":
        raise AppError(409, "not_a_draft", "This email was already sent or discarded.")
    message.status = "discarded"
    audit.record(access, "email.discard", target=message_id)


# Drafted by the assistant on a call


async def draft_from_call(
    access: Access,
    subject: str,
    body: str,
    email: str | None,
    *,
    phone: bool,
    conversation_id: UUID | None,
) -> dict[str, Any]:
    """One draft a call, for the owner to check and send. Never sent from here."""
    if email is not None and not ADDRESS.match(email):
        return {
            "drafted": False,
            "note": "That isn't a whole email address. Ask the caller to spell it out again.",
        }
    if not phone:
        return {
            "drafted": False,
            "test_only": "This is a test conversation in the dashboard, so nothing was drafted. "
            "On a phone call a draft email would now wait for the owner to check and send.",
        }
    call = await access.session.scalar(select(Call).where(Call.conversation_id == conversation_id))
    if call is None or call.customer_id is None:
        return {
            "drafted": False,
            "note": "The caller's number is withheld, so an email can't be kept for them. "
            "Offer to take a message for the owner.",
        }
    already = await access.session.scalar(
        select(func.count()).where(
            EmailMessage.call_id == call.id, EmailMessage.category == "assistant"
        )
    )
    if already:
        return {"drafted": False, "note": "This call already has a draft email for the owner."}
    to = email.lower() if email else await customer_email(access, call.customer_id)
    if to is None:
        return {
            "drafted": False,
            "note": "There is no email address for this caller. Ask them to spell it out, then "
            "give it as `email`.",
        }
    message = EmailMessage(
        tenant_id=access.tenant_id,
        category="assistant",
        status="draft",
        to_email=to,
        address_from_caller=email is not None,
        subject=subject,
        body=body,
        customer_id=call.customer_id,
        call_id=call.id,
    )
    access.session.add(message)
    await access.session.flush()
    audit.record(access, "email.write", target=message.id, actor_type="assistant")
    log.info("email_drafted")
    return {
        "drafted": True,
        "status": "A draft for the owner. Nothing is sent: tell the caller the owner will check "
        "it and email them.",
    }


# Made from stored appointments


async def appointment_event(access: Access, appointment: Appointment, event: Event) -> None:
    """After an appointment is confirmed, moved, cancelled or declined by a person.

    Drafts made earlier for this appointment that no one sent are out of date, so they go. Then
    one email for the event, as the business's rule for its category says, and a reminder job
    for a confirmed appointment.
    """
    await access.session.execute(
        update(EmailMessage)
        .where(
            EmailMessage.appointment_id == appointment.id,
            EmailMessage.status == "draft",
            EmailMessage.category.in_(RULE_CATEGORIES),
        )
        .values(status="discarded")
        .execution_options(synchronize_session=False)
    )
    category: RuleCategory = (
        "appointment_confirmed" if event == "confirmed" else "appointment_changed"
    )
    await _from_appointment(access, appointment, category, event)
    if appointment.status == "confirmed":
        remind_at = appointment.starts_at - REMINDER_BEFORE
        if remind_at > datetime.now(remind_at.tzinfo):
            await outbox.enqueue_appointment_reminder(
                access.session, access.tenant_id, appointment.id, appointment.starts_at, remind_at
            )


async def make_reminder(
    database: Database, tenant_id: UUID, appointment_id: UUID, starts_at: datetime
) -> None:
    """The day before. Nothing if the appointment moved, ended or no longer has its time."""
    async with CallerLine(database, tenant_id).open("member") as access:
        appointment = await access.session.scalar(
            select(Appointment).where(Appointment.id == appointment_id).with_for_update()
        )
        if (
            appointment is None
            or appointment.status != "confirmed"
            or appointment.starts_at != starts_at
            or starts_at <= datetime.now(starts_at.tzinfo)
        ):
            return
        made = await access.session.scalar(
            select(func.count()).where(
                EmailMessage.appointment_id == appointment_id,
                EmailMessage.category == "appointment_reminder",
                EmailMessage.status != "discarded",
                EmailMessage.created_at > func.now() - REMINDER_BEFORE,
            )
        )
        if not made:
            await _from_appointment(access, appointment, "appointment_reminder", "confirmed")


async def _from_appointment(
    access: Access, appointment: Appointment, category: RuleCategory, event: Event
) -> None:
    mode = await _mode(access, category)
    if mode == "off" or appointment.customer_id is None:
        return
    to = await customer_email(access, appointment.customer_id)
    if to is None:
        return
    profile = (await access.session.scalars(select(BusinessProfile))).one()
    customer = await access.session.scalar(
        select(Customer.display_name).where(Customer.id == appointment.customer_id)
    )
    service = (
        await access.session.scalar(
            select(Service.name).where(Service.id == appointment.service_id)
        )
        if appointment.service_id
        else None
    )
    subject, body = write_appointment_email(
        category, event, profile, appointment.starts_at, customer, service
    )
    message = EmailMessage(
        tenant_id=access.tenant_id,
        category=category,
        status="draft",
        to_email=to,
        subject=subject,
        body=body,
        customer_id=appointment.customer_id,
        appointment_id=appointment.id,
    )
    await add_automatic(access, message, mode)


async def add_automatic(access: Access, message: EmailMessage, mode: str) -> None:
    """A draft for the owner, or sent now if the owner chose that and the hour's limit allows."""
    if mode == "send":
        # Counted one at a time, or emails made at the same moment would all pass the limit.
        await access.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"automatic-emails:{access.tenant_id}", 0)
                )
            )
        )
        sent_lately = await access.session.scalar(
            select(func.count()).where(
                EmailMessage.category.in_((*RULE_CATEGORIES, "automation")),
                EmailMessage.approved_by.is_(None),
                EmailMessage.status.in_(("queued", "sent")),
                EmailMessage.created_at > func.now() - timedelta(hours=1),
            )
        )
        if (sent_lately or 0) >= AUTOMATIC_PER_HOUR:
            message.held_reason = (
                f"More than {AUTOMATIC_PER_HOUR} automatic emails went out in the last hour, so "
                "this one waits for you."
            )
        else:
            message.status = "queued"
    access.session.add(message)
    await access.session.flush()
    if message.status == "queued":
        await outbox.enqueue_customer_email(access.session, access.tenant_id, message.id)
    audit.record(
        access,
        "email.automatic",
        target=message.id,
        changes={"category": message.category, "status": message.status},
        actor_type="system",
    )


def _when(at: datetime, zone: str) -> str:
    local = at.astimezone(ZoneInfo(zone))
    return f"{local:%A, %B} {local.day} at {local:%-I:%M %p}"


def write_appointment_email(
    category: RuleCategory,
    event: Event,
    profile: BusinessProfile,
    starts_at: datetime,
    customer: str | None,
    service: str | None,
) -> tuple[str, str]:
    business = _line(profile.display_name)
    what = f"your {_line(service)} appointment" if service else "your appointment"
    when = _when(starts_at, profile.timezone)
    name = _line(customer)
    lines = [f"Hello {name}," if name else "Hello,", ""]
    if category == "appointment_reminder":
        subject = f"Reminder: your appointment with {business}"
        lines.append(f"A reminder that {what} with {business} is on {when}.")
    elif event == "confirmed":
        subject = f"Your appointment with {business} is confirmed"
        lines.append(f"{what[0].upper()}{what[1:]} with {business} on {when} is confirmed.")
    elif event == "moved":
        subject = f"Your appointment with {business} has a new time"
        lines.append(f"{what[0].upper()}{what[1:]} with {business} is now on {when}.")
    elif event == "cancelled":
        subject = f"Your appointment with {business} is cancelled"
        lines.append(f"{what[0].upper()}{what[1:]} with {business} on {when} is cancelled.")
    else:
        subject = f"{business} can't take that appointment"
        lines.append(f"Sorry, {business} can't take {what} on {when}.")
    contact = []
    if profile.email:
        contact.append("reply to this email")
    if profile.phone:
        contact.append(f"call {profile.phone}")
    if contact:
        lines += ["", f"To change anything, {' or '.join(contact)}."]
    lines += ["", business]
    return subject[:200], "\n".join(lines)


# Sending


async def send(
    database: Database, mailer: TransactionalMailer, tenant_id: UUID, message_id: UUID
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        message = await session.scalar(
            select(EmailMessage).where(EmailMessage.id == message_id).with_for_update()
        )
        if message is None or message.status != "queued":
            return
        profile = (await session.scalars(select(BusinessProfile))).one()
        await mailer.send(
            to=message.to_email,
            subject=_line(message.subject),
            text=message.body,
            idempotency_key=f"customer-email-{message_id}",
            sender_name=_line(profile.display_name),
            reply_to=profile.email,
        )
        message.status = "sent"
        message.sent_at = func.now()
    log.info("customer_email_sent", category=message.category)
