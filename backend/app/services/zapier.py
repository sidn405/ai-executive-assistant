"""A business's own Zapier account: told of a few kinds of events, and able to add a customer, a
lead or a task.

It proves itself with a key that opens one business. The key is shown once and only its hash is
kept; an owner can replace or end it at any time, which also ends every Zap's hook. Nothing it can
do sends anything, sets a price or decides for the owner. What it adds is data like any other: it
is never an instruction to the assistant.
"""

import hashlib
import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access, Role, closed, is_closed
from app.database import Database
from app.errors import AppError
from app.integrations.zapier import Zapier, is_zapier
from app.models import (
    Appointment,
    BillingDocument,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
    CustomerContact,
    Lead,
    Service,
    Task,
    ZapierConnection,
    ZapierHook,
)
from app.services import audit, customers, leads, plans, tasks
from app.services.billing import number_text
from app.services.calls import CallerLine
from app.services.integration_events import ZapierEvent, acting_for_zapier

PREFIX = "zk_"
MOST_HOOKS = 50
SAMPLES = 3


@dataclass(frozen=True)
class KeyHolder:
    """The one business a Zapier key opens, with no member behind it."""

    database: Database
    tenant_id: UUID
    request_id: str | None = None

    @asynccontextmanager
    async def open(self, at_least: Role) -> AsyncIterator[Access]:
        if at_least != "member":
            raise AppError(403, "not_allowed", "Zapier can't do this.")
        async with self.database.tenant_session(self.tenant_id) as session:
            if await is_closed(session):
                raise closed()
            acting_for_zapier(session)
            yield Access(session, self.tenant_id, None, self.request_id, "zapier")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def key_holder(database: Database, key: str, request_id: str | None) -> KeyHolder:
    """The key is 32 random bytes, so a plain hash is enough and guessing is hopeless."""
    tenant_id = None
    if key.startswith(PREFIX):
        async with database.system_session() as session:
            tenant_id = await session.scalar(select(func.tenant_for_zapier_key(_hash(key))))
    if tenant_id is None:
        raise AppError(401, "key_refused", "This key doesn't work. Connect Zapier again.")
    return KeyHolder(database, tenant_id, request_id)


# ----- The owner, in the app -----


@dataclass(frozen=True)
class Status:
    connection: ZapierConnection | None
    events: Sequence[str]  # one for each Zap that is on


async def status(access: Access) -> Status:
    return Status(
        await access.session.scalar(select(ZapierConnection)),
        (
            await access.session.scalars(
                select(ZapierHook.event).order_by(ZapierHook.created_at, ZapierHook.id)
            )
        ).all(),
    )


async def new_key(access: Access, *, plans_on: bool) -> str:
    """Replaces any earlier key, which stops working at once along with its hooks."""
    await check_plan(access, plans_on=plans_on)
    key = PREFIX + secrets.token_urlsafe(32)
    await access.session.execute(delete(ZapierConnection))
    made = await access.session.scalar(
        insert(ZapierConnection)
        .values(
            tenant_id=access.tenant_id,
            key_hash=_hash(key),
            key_ending=key[-4:],
            created_by=access.user_id,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id"])
        .returning(ZapierConnection.id)
    )
    if made is None:
        raise AppError(409, "try_again", "Another key was made at the same moment. Try again.")
    audit.record(access, "zapier.key", target=made)
    return key


async def disconnect(access: Access) -> None:
    gone = await access.session.scalar(delete(ZapierConnection).returning(ZapierConnection.id))
    if gone is None:
        raise AppError(404, "not_connected", "Zapier isn't connected.")
    audit.record(access, "zapier.disconnect", target=gone)


async def check_plan(access: Access, *, plans_on: bool) -> None:
    has = await plans.includes(access.session, "zapier", plans_on=plans_on)
    if not has.allowed:
        raise AppError(402, "plan_no_zapier", f"Zapier comes with {plans.named(has.plans)}.")


# ----- What Zapier asks for, with the key -----


async def greet(access: Access) -> tuple[UUID, str]:
    """Also notes that the key was used, at most once a minute."""
    await access.session.execute(
        update(ZapierConnection)
        .where(
            or_(
                ZapierConnection.last_used_at.is_(None),
                ZapierConnection.last_used_at < func.now() - timedelta(minutes=1),
            )
        )
        .values(last_used_at=func.now())
    )
    name = await access.session.scalar(select(BusinessProfile.display_name))
    return access.tenant_id, name or "Your business"


async def add_hook(access: Access, event: ZapierEvent, target_url: str) -> UUID:
    if not is_zapier(target_url):
        raise AppError(422, "not_zapier", "Only addresses at zapier.com can be told of events.")
    connection_id = await access.session.scalar(
        select(ZapierConnection.id).with_for_update(key_share=True)
    )
    if connection_id is None:  # ended since the key was read
        raise AppError(401, "key_refused", "This key doesn't work. Connect Zapier again.")
    same = select(ZapierHook.id).where(
        ZapierHook.event == event, ZapierHook.target_url == target_url
    )
    found = await access.session.scalar(same)
    if found is None:
        count = await access.session.scalar(select(func.count()).select_from(ZapierHook))
        if (count or 0) >= MOST_HOOKS:
            raise AppError(409, "too_many", f"At most {MOST_HOOKS} Zaps can be on at once.")
        await access.session.execute(
            insert(ZapierHook)
            .values(
                tenant_id=access.tenant_id,
                connection_id=connection_id,
                event=event,
                target_url=target_url,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "event", "target_url"])
        )
        found = await access.session.scalar(same)
        assert found  # noqa: S101 - just added, by this or another request
        audit.record(access, "zapier.hook_add", target=found, changes={"event": event})
    return found


async def remove_hook(access: Access, hook_id: UUID) -> None:
    """Saying so twice is fine."""
    gone = await access.session.scalar(
        delete(ZapierHook).where(ZapierHook.id == hook_id).returning(ZapierHook.event)
    )
    if gone is not None:
        audit.record(access, "zapier.hook_remove", target=hook_id, changes={"event": gone})


async def add_customer(
    access: Access, *, name: str, phone: str | None, email: str | None, address: str | None
) -> tuple[UUID, bool]:
    """The customer who already has this phone number or email, unchanged, or a new one. True when
    it is new."""
    for kind, value in (("phone", phone), ("email", email)):
        if value is None:
            continue
        found = await access.session.scalar(
            select(CustomerContact.customer_id).where(
                CustomerContact.kind == kind, CustomerContact.value == value
            )
        )
        if found is not None:
            return found, False
    return (
        await customers.create(
            access, display_name=name, address=address, phone=phone, email=email
        ),
        True,
    )


async def add_lead(access: Access, customer_id: UUID, title: str) -> UUID:
    """Without an estimated value: only a person here enters one."""
    return await leads.create(
        access, customer_id=customer_id, title=title, stage="new", estimated_value_cents=None
    )


async def add_task(
    access: Access, *, title: str, notes: str | None, due_at: datetime | None
) -> UUID:
    return await tasks.create(
        access,
        title=title,
        notes=notes,
        due_at=due_at,
        remind_at=None,
        customer_id=None,
        now=datetime.now(UTC),
        source="automation",
    )


async def samples(access: Access, event: ZapierEvent) -> list[dict[str, Any]]:
    """The latest few, for choosing fields while making a Zap."""
    found = []
    for subject_id in await access.session.scalars(_LATEST[event].limit(SAMPLES)):
        made = await record(access, event, subject_id)
        if made is not None:
            found.append(made)
    return found


_LATEST: dict[ZapierEvent, Any] = {
    "customer_added": select(Customer.id)
    .where(Customer.merged_into_id.is_(None))
    .order_by(Customer.id.desc()),
    "lead_added": select(Lead.id).order_by(Lead.id.desc()),
    "lead_won": select(Lead.id).where(Lead.stage == "won").order_by(Lead.closed_at.desc()),
    "appointment_confirmed": select(Appointment.id)
    .where(Appointment.status == "confirmed")
    .order_by(Appointment.id.desc()),
    "quote_accepted": select(BillingDocument.id)
    .where(BillingDocument.kind == "quote", BillingDocument.status == "accepted")
    .order_by(BillingDocument.closed_at.desc()),
    "invoice_issued": select(BillingDocument.id)
    .where(BillingDocument.kind == "invoice", BillingDocument.status != "draft")
    .order_by(BillingDocument.number.desc()),
    "invoice_paid": select(BillingDocument.id)
    .where(BillingDocument.kind == "invoice", BillingDocument.status == "paid")
    .order_by(BillingDocument.closed_at.desc()),
    "caller_message": select(CallSummary.call_id)
    .where(CallSummary.message.is_not(None))
    .order_by(CallSummary.id.desc()),
    "task_added": select(Task.id).order_by(Task.id.desc()),
    "task_done": select(Task.id).where(Task.done_at.is_not(None)).order_by(Task.done_at.desc()),
}


# ----- What Zapier is told -----


async def record(access: Access, event: str, subject_id: UUID) -> dict[str, Any] | None:
    """What it happened to, as it is now. None if that is gone."""
    session = access.session
    made: dict[str, Any]
    customer_id: UUID | None
    if event == "customer_added":
        customer = await session.get(Customer, subject_id)
        if customer is None or customer.merged_into_id is not None:
            return None
        found = await _customer(access, subject_id)
        return {
            "id": str(subject_id),
            "name": found["customer_name"],
            "phone": found["customer_phone"],
            "email": found["customer_email"],
            "address": customer.address,
            "created_at": customer.created_at.isoformat(),
        }
    if event in ("lead_added", "lead_won"):
        lead = await session.get(Lead, subject_id)
        if lead is None:
            return None
        customer_id = lead.customer_id
        made = {
            "title": lead.title,
            "stage": lead.stage,
            "source": lead.source,
            "estimated_value": _dollars(lead.estimated_value_cents),
            "created_at": lead.created_at.isoformat(),
        }
    elif event == "appointment_confirmed":
        visit = await session.get(Appointment, subject_id)
        if visit is None:
            return None
        customer_id = visit.customer_id
        service = (
            await session.scalar(select(Service.name).where(Service.id == visit.service_id))
            if visit.service_id
            else None
        )
        made = {
            "title": visit.title,
            "service": service,
            "status": visit.status,
            "starts_at": visit.starts_at.isoformat(),
            "ends_at": visit.ends_at.isoformat(),
            "notes": visit.notes,
        }
    elif event in ("quote_accepted", "invoice_issued", "invoice_paid"):
        document = await session.get(BillingDocument, subject_id)
        if document is None:
            return None
        customer_id = document.customer_id
        made = {
            "number": number_text(document),
            "status": document.status,
            "subtotal": _dollars(document.subtotal_cents),
            "tax": _dollars(document.tax_cents),
            "total": _dollars(document.total_cents),
            "currency": document.currency,
            "issued_on": _day(document.issued_on),
            "due_on": _day(document.due_on),
            "paid_on": _day(document.paid_on),
        }
    elif event == "caller_message":
        said = await session.scalar(select(CallSummary).where(CallSummary.call_id == subject_id))
        if said is None:
            return None
        customer_id = await _caller(access, subject_id)
        made = {
            "caller_name": said.caller_name,
            "summary": said.summary,
            "message": said.message,
            "urgent": said.urgent,
            "received_at": said.created_at.isoformat(),
        }
    elif event in ("task_added", "task_done"):
        task = await session.get(Task, subject_id)
        if task is None:
            return None
        customer_id = task.customer_id
        made = {
            "title": task.title,
            "notes": task.notes,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "done_at": task.done_at.isoformat() if task.done_at else None,
            "created_at": task.created_at.isoformat(),
        }
    else:
        return None
    return {"id": str(subject_id), **made, **await _customer(access, customer_id)}


async def _caller(access: Access, call_id: UUID) -> UUID | None:
    found: UUID | None = await access.session.scalar(
        select(Call.customer_id).where(Call.id == call_id)
    )
    return found


async def _customer(access: Access, customer_id: UUID | None) -> dict[str, str | None]:
    """Always the same fields, so that a Zap can rely on them."""
    name = phone = email = None
    customer = await access.session.get(Customer, customer_id) if customer_id else None
    if customer is not None and customer.merged_into_id is not None:
        customer = await access.session.get(Customer, customer.merged_into_id)
    if customer is not None:
        customer_id, name = customer.id, customer.display_name
        contacts = await access.session.execute(
            select(CustomerContact.kind, CustomerContact.value)
            .where(CustomerContact.customer_id == customer.id)
            .order_by(CustomerContact.created_at.desc(), CustomerContact.id.desc())
        )
        first = {kind: value for kind, value in contacts}  # the oldest of each kind
        phone, email = first.get("phone"), first.get("email")
    return {
        "customer_id": str(customer_id) if customer_id else None,
        "customer_name": name,
        "customer_phone": phone,
        "customer_email": email,
    }


def _dollars(cents: int | None) -> str | None:
    """Text, so that it stays exact."""
    return None if cents is None else f"{cents // 100}.{cents % 100:02d}"


def _day(value: date | None) -> str | None:
    return value.isoformat() if value else None


async def tell(
    database: Database,
    zapier: Zapier,
    tenant_id: UUID,
    *,
    hook_id: UUID,
    event: str,
    subject_id: UUID,
    plans_on: bool,
) -> None:
    """A background job: tells one Zap of one thing. Tried again if Zapier can't be reached, so a
    Zap can rarely hear of it twice."""
    line = CallerLine(database, tenant_id)
    async with line.open("member") as access:
        url = await access.session.scalar(
            select(ZapierHook.target_url).where(ZapierHook.id == hook_id)
        )
        if url is None:
            return  # turned off since
        if not (await plans.includes(access.session, "zapier", plans_on=plans_on)).allowed:
            return
        told = await record(access, event, subject_id)
    if told is None:
        return
    there = await zapier.tell(url, told)
    async with line.open("member") as access:
        if there:
            await access.session.execute(
                update(ZapierHook).where(ZapierHook.id == hook_id).values(last_sent_at=func.now())
            )
        else:
            await access.session.execute(delete(ZapierHook).where(ZapierHook.id == hook_id))
