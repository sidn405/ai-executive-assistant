"""Quotes and invoices: drafts, numbering, totals, outcomes.

Amounts are whole cents. A line's price comes from a stored service unless the owner changes it
or writes a line of their own; such a line is a price exception, and a document with any is
issued only when the owner confirms them. Issued documents are numbered without gaps, under a
lock on the business's settings row, and never change after that except for their outcome.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    BillingDocument,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
    DocumentLine,
    DocumentSettings,
    Service,
)
from app.services import audit, pricing
from app.services.automation_events import happened
from app.services.customers import changeable
from app.services.integration_events import invoice_closed, invoice_issued, tell_zapier
from app.services.names import names_differ

Kind = Literal["quote", "invoice"]
Source = Literal["manual", "assistant", "automation"]
Outcome = Literal["accepted", "declined", "paid", "void"]
OUTCOMES: dict[str, tuple[str, ...]] = {
    "quote": ("accepted", "declined"),
    "invoice": ("paid", "void"),
}
ACTORS: dict[Source, Literal["user", "assistant", "system"]] = {
    "manual": "user",
    "assistant": "assistant",
    "automation": "system",
}
PREFIX = {"quote": "Q", "invoice": "INV"}
MAX_LINES = 50
LIMIT = 500


@dataclass(frozen=True)
class LineInput:
    quantity: Decimal
    service_id: UUID | None = None
    description: str | None = None
    unit_price_cents: int | None = None  # the service's price if left out


@dataclass(frozen=True)
class DocumentRow:
    document: BillingDocument
    customer_name: str | None
    lines: Sequence[DocumentLine]
    caller_said: str | None = None  # a caller's other name, until the owner settles it

    @property
    def number_text(self) -> str | None:
        return number_text(self.document)


def number_text(document: BillingDocument) -> str | None:
    if document.number is None:
        return None
    return f"{PREFIX[document.kind]}-{document.number:04d}"


def cents(amount: Decimal) -> int:
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def tax_on(subtotal: int, rate_bp: int) -> int:
    return cents(Decimal(subtotal) * rate_bp / 10000)


async def settings(access: Access, *, lock: bool = False) -> DocumentSettings:
    await access.session.execute(
        insert(DocumentSettings)
        .values(tenant_id=access.tenant_id)
        .on_conflict_do_nothing(index_elements=["tenant_id"])
    )
    query = select(DocumentSettings)
    if lock:
        query = query.with_for_update()
    return (await access.session.scalars(query)).one()


SETTINGS = (
    "accent_color",
    "tax_label",
    "tax_rate_bp",
    "quote_valid_days",
    "payment_terms_days",
    "footer",
)


async def save_settings(access: Access, changes: dict[str, Any]) -> DocumentSettings:
    found = await settings(access, lock=True)
    changed = sorted(k for k in SETTINGS if k in changes and getattr(found, k) != changes[k])
    for name in changed:
        setattr(found, name, changes[name])
    if changed:
        audit.record(access, "documents.settings", changes={"fields": changed})
    return found


async def set_logo(access: Access, png: bytes | None) -> None:
    found = await settings(access, lock=True)
    found.logo = png
    found.logo_type = "image/png" if png else None
    audit.record(access, "documents.logo", changes={"logo": "set" if png else "removed"})


async def logo(access: Access) -> bytes | None:
    return await access.session.scalar(select(DocumentSettings.logo))


async def today(access: Access) -> date:
    zone = await access.session.scalar(select(BusinessProfile.timezone))
    return datetime.now(ZoneInfo(zone or "UTC")).date()


async def _lines(
    access: Access, document: BillingDocument, given: Sequence[LineInput]
) -> list[DocumentLine]:
    if not 1 <= len(given) <= MAX_LINES:
        raise AppError(422, "lines_needed", f"Give between 1 and {MAX_LINES} lines.")
    ids = {line.service_id for line in given if line.service_id}
    services = {
        s.id: s
        for s in (await access.session.scalars(select(Service).where(Service.id.in_(ids)))).all()
    }
    if len(services) != len(ids):
        raise AppError(404, "not_found", "There is no such service.")
    currencies = {s.currency for s in services.values()}
    if len(currencies) > 1:
        raise AppError(422, "currency_mismatch", "All services on one document need one currency.")
    if currencies:
        document.currency = currencies.pop()
    rows = []
    for position, line in enumerate(given, start=1):
        service = services.get(line.service_id) if line.service_id else None
        stored = service.price_minor if service is not None else None
        allowed = pricing.stored_prices(service) if service is not None else set()
        unit = line.unit_price_cents if line.unit_price_cents is not None else stored
        if unit is None:
            raise AppError(
                422, "price_needed", "This service has no stored price. Give one for the line."
            )
        description = line.description or (service.name if service else None)
        if not description:
            raise AppError(422, "description_needed", "Describe each line that has no service.")
        rows.append(
            DocumentLine(
                tenant_id=access.tenant_id,
                document_id=document.id,
                position=position,
                description=description,
                quantity=line.quantity,
                unit_price_cents=unit,
                line_total_cents=cents(line.quantity * unit),
                service_id=service.id if service else None,
                price_exception=unit not in allowed,
            )
        )
    return rows


def _total(document: BillingDocument, lines: Sequence[DocumentLine]) -> None:
    document.subtotal_cents = sum(line.line_total_cents for line in lines)
    document.tax_cents = tax_on(document.subtotal_cents, document.tax_rate_bp)
    document.total_cents = document.subtotal_cents + document.tax_cents


async def create(
    access: Access,
    *,
    kind: Kind,
    customer_id: UUID,
    lines: Sequence[LineInput],
    notes: str | None = None,
    tax_rate_bp: int | None = None,
    quote_id: UUID | None = None,
    source: Source = "manual",
    call_id: UUID | None = None,
) -> UUID:
    await changeable(access, customer_id)
    found = await settings(access)
    document = BillingDocument(
        tenant_id=access.tenant_id,
        kind=kind,
        customer_id=customer_id,
        quote_id=quote_id,
        source=source,
        call_id=call_id,
        tax_label=found.tax_label,
        tax_rate_bp=found.tax_rate_bp if tax_rate_bp is None else tax_rate_bp,
        notes=notes,
        currency="USD",
        created_by=access.user_id,
    )
    access.session.add(document)
    await access.session.flush()
    rows = await _lines(access, document, lines)
    access.session.add_all(rows)
    _total(document, rows)
    audit.record(
        access,
        f"{kind}.create",
        target=document.id,
        actor_type=ACTORS[source],
    )
    return document.id


async def _locked(access: Access, document_id: UUID) -> BillingDocument:
    found = await access.session.scalar(
        select(BillingDocument).where(BillingDocument.id == document_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such document.")
    return found


def _draft(document: BillingDocument) -> None:
    if document.status != "draft":
        raise AppError(409, "not_draft", "Issued documents can't be changed.")


async def update_draft(access: Access, document_id: UUID, changes: dict[str, Any]) -> None:
    document = await _locked(access, document_id)
    _draft(document)
    if "customer_id" in changes:
        await changeable(access, changes["customer_id"])
        document.customer_id = changes["customer_id"]
    for name in ("notes", "tax_rate_bp"):
        if name in changes:
            setattr(document, name, changes[name])
    lines = (
        await access.session.scalars(
            select(DocumentLine).where(DocumentLine.document_id == document_id)
        )
    ).all()
    if "lines" in changes:
        await access.session.execute(
            delete(DocumentLine).where(DocumentLine.document_id == document_id)
        )
        lines = await _lines(access, document, changes["lines"])
        access.session.add_all(lines)
    _total(document, lines)
    audit.record(
        access, f"{document.kind}.update", target=document_id, changes={"fields": sorted(changes)}
    )


async def delete_draft(access: Access, document_id: UUID) -> None:
    document = await _locked(access, document_id)
    _draft(document)
    await access.session.delete(document)  # its lines go with it
    audit.record(access, f"{document.kind}.delete", target=document_id)


async def issue(access: Access, document_id: UUID, *, confirm_exceptions: bool) -> None:
    """Numbered and dated. The numbering row is locked before the document, always in that order."""
    found = await settings(access, lock=True)
    document = await _locked(access, document_id)
    _draft(document)
    exceptions = await access.session.scalar(
        select(func.count()).where(
            DocumentLine.document_id == document_id, DocumentLine.price_exception
        )
    )
    if exceptions and not confirm_exceptions:
        raise AppError(
            422,
            "exceptions_unconfirmed",
            f"{exceptions} line(s) don't use your stored prices. Confirm them to issue it.",
        )
    day = await today(access)
    document.status = "issued"
    document.issued_on = day
    document.issued_by = access.user_id
    if document.kind == "quote":
        document.number = found.next_quote_number
        found.next_quote_number += 1
        document.valid_until = day + timedelta(days=found.quote_valid_days)
    else:
        document.number = found.next_invoice_number
        found.next_invoice_number += 1
        document.due_on = day + timedelta(days=found.payment_terms_days)
    audit.record(
        access,
        f"{document.kind}.issue",
        target=document_id,
        changes={
            "number": number_text(document),
            "total_cents": document.total_cents,
            "price_exceptions": exceptions or 0,
        },
    )
    if document.kind == "quote":
        await happened(access.session, access.tenant_id, "quote_unanswered", document_id)
    elif document.due_on is not None:
        zone = await access.session.scalar(select(BusinessProfile.timezone))
        morning = datetime.combine(document.due_on, time(9), ZoneInfo(zone or "UTC"))
        await happened(access.session, access.tenant_id, "invoice_unpaid", document_id, at=morning)
    if document.kind == "invoice":
        await invoice_issued(access.session, access.tenant_id, document_id)
        await tell_zapier(access.session, access.tenant_id, "invoice_issued", document_id)


async def close(access: Access, document_id: UUID, outcome: Outcome) -> None:
    document = await _locked(access, document_id)
    if outcome not in OUTCOMES[document.kind]:
        raise AppError(422, "wrong_outcome", f"A {document.kind} can't be marked {outcome}.")
    if document.status != "issued":
        raise AppError(409, "not_issued", "Only an issued document that's still open can be.")
    day = await today(access)
    document.status = outcome
    document.closed_at = func.now()
    if outcome == "paid":
        document.paid_on = day
    audit.record(access, f"{document.kind}.{outcome}", target=document_id)
    if document.kind == "invoice":
        await invoice_closed(access.session, access.tenant_id, document_id)
    if outcome == "accepted":
        await happened(access.session, access.tenant_id, "quote_accepted", document_id)
    elif outcome == "paid":
        await happened(access.session, access.tenant_id, "invoice_paid", document_id)


async def paid_by_card(access: Access, document: BillingDocument) -> None:
    """Called with the invoice locked and still open, once the payment provider has the money."""
    day = await today(access)
    document.status = "paid"
    document.paid_online = True
    document.closed_at = func.now()
    document.paid_on = day
    audit.record(
        access,
        "invoice.paid",
        target=document.id,
        changes={"by": "card", "total_cents": document.total_cents},
        actor_type="system",
    )
    await invoice_closed(access.session, access.tenant_id, document.id)
    await happened(access.session, access.tenant_id, "invoice_paid", document.id)


async def invoice_from_quote(access: Access, quote_id: UUID, *, source: Source = "manual") -> UUID:
    quote = await get_document(access, quote_id)
    if quote.document.kind != "quote" or quote.document.status not in ("issued", "accepted"):
        raise AppError(409, "not_issued", "Make an invoice from an issued or accepted quote.")
    copied = [
        LineInput(
            quantity=line.quantity,
            service_id=line.service_id,
            description=line.description,
            unit_price_cents=line.unit_price_cents,
        )
        for line in quote.lines
    ]
    return await create(
        access,
        kind="invoice",
        customer_id=quote.document.customer_id,
        lines=copied,
        notes=quote.document.notes,
        tax_rate_bp=quote.document.tax_rate_bp,
        quote_id=quote_id,
        source=source,
    )


async def list_documents(
    access: Access,
    *,
    kind: Kind | None = None,
    status: str | None = None,
    customer_id: UUID | None = None,
) -> list[DocumentRow]:
    query = select(BillingDocument, Customer.display_name).join(
        Customer, Customer.id == BillingDocument.customer_id
    )
    if kind:
        query = query.where(BillingDocument.kind == kind)
    if status:
        query = query.where(BillingDocument.status == status)
    if customer_id:
        query = query.where(BillingDocument.customer_id == customer_id)
    rows = (
        await access.session.execute(
            query.order_by(BillingDocument.created_at.desc(), BillingDocument.id).limit(LIMIT)
        )
    ).all()
    return [DocumentRow(d, name, ()) for d, name in rows]


async def get_document(access: Access, document_id: UUID, *, lock: bool = False) -> DocumentRow:
    query = (
        select(BillingDocument, Customer.display_name)
        .join(Customer, Customer.id == BillingDocument.customer_id)
        .where(BillingDocument.id == document_id)
    )
    if lock:
        query = query.with_for_update(of=BillingDocument)
    row = (await access.session.execute(query)).first()
    if row is None:
        raise AppError(404, "not_found", "There is no such document.")
    lines = (
        await access.session.scalars(
            select(DocumentLine)
            .where(DocumentLine.document_id == document_id)
            .order_by(DocumentLine.position)
        )
    ).all()
    return DocumentRow(row[0], row[1], lines, await _caller_said(access, row[0], row[1]))


async def _caller_said(access: Access, document: BillingDocument, name: str | None) -> str | None:
    """The name a caller gave on the call that drafted this, when it isn't the customer's."""
    if document.call_id is None:
        return None
    found = (
        await access.session.execute(
            select(CallSummary.caller_name, Call.caller_name_kept_at)
            .join(Call, Call.id == CallSummary.call_id)
            .where(Call.id == document.call_id)
        )
    ).first()
    if found is None or found[1] is not None:
        return None
    return found[0] if names_differ(name, found[0]) else None
