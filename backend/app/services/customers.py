"""Customer records: search, adding and editing, contacts, notes and merging duplicates.

Owners and admins only, like call history: these are callers' personal details. Notes are
the owner's own and are never shown to the assistant. The audit log records what changed,
never a note's words or a whole phone number or email address.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    Appointment,
    ApprovalRequest,
    Automation,
    AutomationRun,
    BillingDocument,
    Call,
    Customer,
    CustomerContact,
    CustomerNote,
    EmailMessage,
    Lead,
    OutboundCall,
    Task,
    User,
)
from app.services import audit
from app.services.automation_events import happened
from app.services.calls import lock_phone, lock_times

LIMIT = 500
Kind = Literal["phone", "email"]


@dataclass(frozen=True)
class CustomerRow:
    customer: Customer
    contacts: list[CustomerContact]
    calls: int
    last_call_at: datetime | None


@dataclass(frozen=True)
class NoteRow:
    note: CustomerNote
    written_by: str | None


def ending(kind: str, value: str) -> str:
    """Enough of a contact to tell which one changed, for the audit log."""
    return value[-4:] if kind == "phone" else value.split("@")[-1]


async def list_customers(access: Access, q: str | None = None) -> list[CustomerRow]:
    """Most recent first. `q` matches part of a name, email address or phone number."""
    query = _with_calls().where(Customer.merged_into_id.is_(None))
    if q and q.strip():
        q = q.strip()
        matches = [CustomerContact.value.icontains(q, autoescape=True)]
        digits = "".join(c for c in q if c.isdigit())
        if len(digits) >= 3:
            matches.append(
                func.regexp_replace(CustomerContact.value, r"\D", "", "g").contains(digits)
            )
        contact = select(CustomerContact.customer_id).where(
            CustomerContact.kind.in_(["phone", "email"]), or_(*matches)
        )
        query = query.where(
            or_(Customer.display_name.icontains(q, autoescape=True), Customer.id.in_(contact))
        )
    return await _rows(access, query.limit(LIMIT))


async def get_customer(access: Access, customer_id: UUID) -> CustomerRow:
    """Also one that was merged: it says which customer it became."""
    rows = await _rows(access, _with_calls().where(Customer.id == customer_id))
    if not rows:
        raise AppError(404, "not_found", "There is no such customer.")
    return rows[0]


def _with_calls() -> Any:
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
    return (
        select(Customer, counted.c.calls, counted.c.last_call_at)
        .outerjoin(counted, counted.c.customer_id == Customer.id)
        .order_by(func.coalesce(counted.c.last_call_at, Customer.created_at).desc(), Customer.id)
    )


async def _rows(access: Access, query: Any) -> list[CustomerRow]:
    rows = (await access.session.execute(query)).all()
    ids = [customer.id for customer, _, _ in rows]
    contacts: dict[UUID, list[CustomerContact]] = {}
    if ids:
        found = await access.session.scalars(
            select(CustomerContact)
            .where(CustomerContact.customer_id.in_(ids))
            .order_by(CustomerContact.created_at, CustomerContact.id)
        )
        for contact in found:
            contacts.setdefault(contact.customer_id, []).append(contact)
    return [
        CustomerRow(customer, contacts.get(customer.id, []), count or 0, last)
        for customer, count, last in rows
    ]


async def create(
    access: Access,
    *,
    display_name: str,
    address: str | None,
    phone: str | None,
    email: str | None,
) -> UUID:
    customer = Customer(
        tenant_id=access.tenant_id, display_name=display_name, address=address, source="manual"
    )
    access.session.add(customer)
    await access.session.flush()
    for kind, value in (("phone", phone), ("email", email)):
        if value:
            await _add_contact(access, customer.id, kind, value)
    audit.record(access, "customer.create", target=customer.id)
    await happened(access.session, access.tenant_id, "customer_added", customer.id)
    return customer.id


async def update_details(access: Access, customer_id: UUID, changes: dict[str, Any]) -> None:
    customer = await changeable(access, customer_id)
    for name, value in changes.items():
        setattr(customer, name, value)
    if changes:
        audit.record(
            access, "customer.update", target=customer_id, changes={"fields": sorted(changes)}
        )


async def add_contact(access: Access, customer_id: UUID, kind: Kind, value: str) -> None:
    await changeable(access, customer_id)
    if not await _add_contact(access, customer_id, kind, value):
        return  # it was already theirs
    audit.record(
        access,
        "customer.contact_add",
        target=customer_id,
        changes={"kind": kind, "ending": ending(kind, value)},
    )


async def _add_contact(access: Access, customer_id: UUID, kind: str, value: str) -> bool:
    """False when the customer already had it."""
    if kind == "phone":
        await lock_phone(access.session, access.tenant_id, value)  # a call may be finding it
    added = await access.session.scalar(
        insert(CustomerContact)
        .values(tenant_id=access.tenant_id, customer_id=customer_id, kind=kind, value=value)
        .on_conflict_do_nothing(index_elements=["tenant_id", "kind", "value"])
        .returning(CustomerContact.id)
    )
    if added is None:
        owner = await access.session.scalar(
            select(CustomerContact.customer_id).where(
                CustomerContact.kind == kind, CustomerContact.value == value
            )
        )
        if owner == customer_id:
            return False
        noun = "phone number" if kind == "phone" else "email address"
        raise AppError(
            409,
            "contact_taken",
            f"Another customer has this {noun}. If they are the same person, merge the two.",
        )
    return True


async def remove_contact(access: Access, customer_id: UUID, contact_id: UUID) -> None:
    await changeable(access, customer_id)
    contact = await access.session.scalar(
        select(CustomerContact).where(
            CustomerContact.id == contact_id, CustomerContact.customer_id == customer_id
        )
    )
    if contact is None:
        raise AppError(404, "not_found", "There is no such phone number or email address.")
    await access.session.delete(contact)
    audit.record(
        access,
        "customer.contact_remove",
        target=customer_id,
        changes={"kind": contact.kind, "ending": ending(contact.kind, contact.value)},
    )


async def list_notes(access: Access, customer_id: UUID) -> list[NoteRow]:
    await get_customer(access, customer_id)
    rows = await access.session.execute(
        select(CustomerNote, User.full_name)
        .outerjoin(User, User.id == CustomerNote.written_by)
        .where(CustomerNote.customer_id == customer_id)
        .order_by(CustomerNote.created_at.desc(), CustomerNote.id.desc())
    )
    return [NoteRow(note, name) for note, name in rows.all()]


async def add_note(access: Access, customer_id: UUID, body: str) -> UUID:
    await changeable(access, customer_id)
    note = CustomerNote(
        tenant_id=access.tenant_id, customer_id=customer_id, body=body, written_by=access.user_id
    )
    access.session.add(note)
    await access.session.flush()
    audit.record(access, "customer.note_add", target=customer_id, changes={"note": str(note.id)})
    return note.id


async def delete_note(access: Access, customer_id: UUID, note_id: UUID) -> None:
    note = await access.session.scalar(
        select(CustomerNote).where(
            CustomerNote.id == note_id, CustomerNote.customer_id == customer_id
        )
    )
    if note is None:
        raise AppError(404, "not_found", "There is no such note.")
    await access.session.delete(note)
    audit.record(access, "customer.note_delete", target=customer_id, changes={"note": str(note_id)})


async def merge(access: Access, keep_id: UUID, other_id: UUID) -> dict[str, int]:
    """Moves everything of `other_id` to `keep_id`: contacts, calls, requests, notes, leads and
    tasks.

    The other record stays, empty, pointing at the one kept. A name or address the kept
    record lacks is taken from the other; nothing the kept record has is overwritten.
    """
    if keep_id == other_id:
        raise AppError(422, "same_customer", "Choose two different customers to merge.")
    await lock_times(access.session, access.tenant_id)
    locked = (
        await access.session.scalars(
            select(Customer)
            .where(Customer.id.in_([keep_id, other_id]))
            .order_by(Customer.id)  # always the same order, so two merges can't deadlock
            # No key update: a call saving a record that points at one of these customers
            # only needs the row to stay, and must not wait for the merge, which may be
            # waiting for that call's number.
            .with_for_update(key_share=True)  # FOR NO KEY UPDATE
        )
    ).all()
    found = {c.id: c for c in locked}
    if keep_id not in found or other_id not in found:
        raise AppError(404, "not_found", "There is no such customer.")
    keep, other = found[keep_id], found[other_id]
    if keep.merged_into_id or other.merged_into_id:
        raise AppError(409, "already_merged", "One of these customers was already merged.")
    # A call from one of these numbers that is arriving now finishes first, or waits.
    phones = await access.session.scalars(
        select(CustomerContact.value)
        .where(CustomerContact.customer_id == other_id, CustomerContact.kind == "phone")
        .order_by(CustomerContact.value)
    )
    for number in phones.all():
        await lock_phone(access.session, access.tenant_id, number)
    moved: dict[str, int] = {}
    for name, table in (
        ("contacts", CustomerContact),
        ("calls", Call),
        ("requests", ApprovalRequest),
        ("notes", CustomerNote),
        ("leads", Lead),
        ("tasks", Task),
        ("appointments", Appointment),
        ("documents", BillingDocument),  # quotes and invoices, issued ones too
        ("emails", EmailMessage),
        ("automations", Automation),
        ("automation_runs", AutomationRun),
        ("outbound_calls", OutboundCall),
    ):
        result = await access.session.execute(
            update(table)
            .where(table.customer_id == other_id)
            .values(customer_id=keep_id)
            .execution_options(synchronize_session=False)
        )
        moved[name] = result.rowcount  # type: ignore[attr-defined]
    keep.display_name = keep.display_name or other.display_name
    keep.address = keep.address or other.address
    other.merged_into_id = keep_id
    audit.record(
        access, "customer.merge", target=keep_id, changes={"merged": str(other_id), **moved}
    )
    return moved


async def changeable(access: Access, customer_id: UUID) -> Customer:
    """A customer that can still be changed: one merged away can't."""
    customer = await access.session.scalar(
        select(Customer)
        .where(Customer.id == customer_id)
        .with_for_update(key_share=True)  # FOR NO KEY UPDATE
    )
    if customer is None:
        raise AppError(404, "not_found", "There is no such customer.")
    if customer.merged_into_id:
        raise AppError(409, "already_merged", "This customer was merged into another.")
    return customer
