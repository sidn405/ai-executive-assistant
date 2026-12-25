"""Quotes and invoices, and their settings. Owners and admins only: they name customers and
carry prices."""

import base64
import binascii
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, StringConstraints

from app.api import payments
from app.api.fields import Changes, Input, OptionalEmail, OptionalText, Question
from app.auth.tenancy import Access, CurrentBusiness, LinkedBusiness
from app.errors import AppError
from app.integrations.ports import BillingError
from app.integrations.weasyprint import UnusableImage, clean_logo
from app.models import DocumentSend, DocumentSettings
from app.services import billing as service
from app.services import card_payments, document_emails, document_pdf

Cents = Annotated[int, Field(strict=True, ge=0, le=100_000_000, description="In cents")]
Quantity = Annotated[Decimal, Field(gt=0, le=99999, max_digits=7, decimal_places=2)]
Rate = Annotated[int, Field(strict=True, ge=0, le=10000, description="Basis points: 825 is 8.25%")]
Kind = Literal["quote", "invoice"]
Status = Literal["draft", "issued", "accepted", "declined", "paid", "void"]


class LineItem(BaseModel):
    position: int
    description: str
    quantity: Decimal
    unit_price_cents: int
    line_total_cents: int
    service_id: UUID | None
    price_exception: bool = Field(description="Not taken unchanged from a stored service price")


class DocumentEmail(BaseModel):
    id: UUID
    to_email: str
    status: Literal["queued", "sent"]
    requested_at: datetime
    sent_at: datetime | None


class Document(BaseModel):
    id: UUID
    kind: Kind
    status: Status
    number: str | None = Field(description="Q-0001 or INV-0001, once issued")
    source: Literal["manual", "assistant", "automation"]
    customer_id: UUID
    customer_name: str | None
    call_id: UUID | None = Field(description="The call that drafted it, if any")
    caller_said: str | None = Field(
        default=None,
        description="The name the caller gave, when it isn't the customer's; one document only",
    )
    quote_id: UUID | None
    currency: str
    tax_label: str
    tax_rate_bp: int
    notes: str | None
    subtotal_cents: int
    tax_cents: int
    total_cents: int
    issued_on: date | None
    valid_until: date | None
    due_on: date | None
    paid_on: date | None
    paid_online: bool = Field(description="By card. Otherwise it was marked paid by hand")
    created_at: datetime
    lines: list[LineItem] | None = Field(description="Only when one document is read")
    sends: list[DocumentEmail] | None = Field(
        description="Emails of it, newest first; with `lines` only"
    )


class LineInput(Input):
    service_id: UUID | None = None
    description: Question | None = Field(default=None, description="The service's name if left out")
    quantity: Quantity = Decimal(1)
    unit_price_cents: Cents | None = Field(
        default=None, description="The service's stored price if left out"
    )


class NewDocument(Input):
    kind: Kind
    customer_id: UUID
    lines: Annotated[list[LineInput], Field(min_length=1, max_length=service.MAX_LINES)]
    notes: OptionalText = None
    tax_rate_bp: Rate | None = Field(default=None, description="The business's rate if left out")


class DocumentChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"customer_id", "lines", "tax_rate_bp"})
    customer_id: UUID | None = None
    lines: Annotated[list[LineInput], Field(min_length=1, max_length=service.MAX_LINES)] | None = (
        None
    )
    notes: OptionalText = None
    tax_rate_bp: Rate | None = None


class Issue(Input):
    confirm_exceptions: bool = Field(
        default=False, description="Required when any line doesn't use a stored price"
    )


class Sending(Input):
    to: OptionalEmail = Field(default=None, description="The customer's first email if left out")
    message: OptionalText = Field(default=None, description="Your own words, above the summary")


class Closing(Input):
    outcome: service.Outcome


Color = Annotated[str, StringConstraints(to_lower=True, pattern=r"^#[0-9a-fA-F]{6}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Footer = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class DocumentOptions(BaseModel):
    accent_color: str
    has_logo: bool
    tax_label: str
    tax_rate_bp: int
    quote_valid_days: int
    payment_terms_days: int
    footer: str | None
    next_quote_number: int
    next_invoice_number: int


class DocumentOptionChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset(
        {"accent_color", "tax_label", "tax_rate_bp", "quote_valid_days", "payment_terms_days"}
    )
    accent_color: Color | None = None
    tax_label: Label | None = None
    tax_rate_bp: Rate | None = None
    quote_valid_days: Annotated[int, Field(ge=1, le=365)] | None = None
    payment_terms_days: Annotated[int, Field(ge=0, le=365)] | None = None
    footer: Footer | None = None


class Logo(Input):
    data: Annotated[str, StringConstraints(max_length=2_800_000)] = Field(
        description="The image file, base64-encoded: a PNG or JPEG of up to 2 MB"
    )


def document(
    row: service.DocumentRow, *, lines: bool = False, sends: list[DocumentSend] | None = None
) -> Document:
    d = row.document
    return Document(
        id=d.id,
        kind=d.kind,
        status=d.status,
        number=row.number_text,
        source=d.source,
        customer_id=d.customer_id,
        customer_name=row.customer_name,
        call_id=d.call_id,
        caller_said=row.caller_said,
        quote_id=d.quote_id,
        currency=d.currency,
        tax_label=d.tax_label,
        tax_rate_bp=d.tax_rate_bp,
        notes=d.notes,
        subtotal_cents=d.subtotal_cents,
        tax_cents=d.tax_cents,
        total_cents=d.total_cents,
        issued_on=d.issued_on,
        valid_until=d.valid_until,
        due_on=d.due_on,
        paid_on=d.paid_on,
        paid_online=d.paid_online,
        created_at=d.created_at,
        lines=[
            LineItem(
                position=x.position,
                description=x.description,
                quantity=x.quantity,
                unit_price_cents=x.unit_price_cents,
                line_total_cents=x.line_total_cents,
                service_id=x.service_id,
                price_exception=x.price_exception,
            )
            for x in row.lines
        ]
        if lines
        else None,
        sends=[
            DocumentEmail(
                id=s.id,
                to_email=s.to_email,
                status=s.status,
                requested_at=s.created_at,
                sent_at=s.sent_at,
            )
            for s in sends
        ]
        if sends is not None
        else None,
    )


async def full(access: Access, document_id: UUID) -> Document:
    row = await service.get_document(access, document_id)
    return document(row, lines=True, sends=await document_emails.sends(access, document_id))


def _inputs(lines: list[LineInput]) -> list[service.LineInput]:
    return [service.LineInput(**line.model_dump()) for line in lines]


router = APIRouter(tags=["documents"])


@router.get("/documents/settings")
async def get_settings(current: CurrentBusiness) -> DocumentOptions:
    async with current.open("admin") as access:
        return _settings(await service.settings(access), access)


def _settings(found: DocumentSettings, _: object) -> DocumentOptions:
    return DocumentOptions(
        accent_color=found.accent_color,
        has_logo=found.logo_type is not None,
        tax_label=found.tax_label,
        tax_rate_bp=found.tax_rate_bp,
        quote_valid_days=found.quote_valid_days,
        payment_terms_days=found.payment_terms_days,
        footer=found.footer,
        next_quote_number=found.next_quote_number,
        next_invoice_number=found.next_invoice_number,
    )


@router.patch("/documents/settings")
async def save_settings(body: DocumentOptionChanges, current: CurrentBusiness) -> DocumentOptions:
    """For documents drafted from now on. Audited."""
    async with current.open("admin") as access:
        changes = body.sent()
        if "footer" in changes:
            changes["footer"] = changes["footer"] or None
        return _settings(await service.save_settings(access, changes), access)


@router.put("/documents/settings/logo", status_code=204)
async def set_logo(body: Logo, current: CurrentBusiness) -> None:
    """Saved as a PNG of at most 400 pixels a side. `422 unusable_image` for anything else."""
    try:
        raw = base64.b64decode(body.data, validate=True)
        png = clean_logo(raw)
    except (binascii.Error, UnusableImage) as error:
        message = str(error) if isinstance(error, UnusableImage) else "This isn't base64."
        raise AppError(422, "unusable_image", message) from error
    async with current.open("admin") as access:
        await service.set_logo(access, png)


@router.delete("/documents/settings/logo", status_code=204)
async def remove_logo(current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await service.set_logo(access, None)


@router.get("/documents/settings/logo", response_class=Response)
async def get_logo(current: LinkedBusiness) -> Response:
    """For an image tag: the business is named by `?business=`."""
    async with current.open("admin") as access:
        logo = await service.logo(access)
    if logo is None:
        raise AppError(404, "not_found", "There is no logo.")
    return Response(logo, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/documents")
async def list_documents(
    current: CurrentBusiness,
    kind: Kind | None = None,
    status: Status | None = None,
    customer_id: UUID | None = None,
) -> list[Document]:
    """Newest first, up to 500, without their lines."""
    async with current.open("admin") as access:
        found = await service.list_documents(
            access, kind=kind, status=status, customer_id=customer_id
        )
        return [document(r) for r in found]


@router.post("/documents", status_code=201)
async def create_document(body: NewDocument, current: CurrentBusiness) -> Document:
    """A draft. `422 price_needed` for a service with no stored price and no price given;
    `422 currency_mismatch`."""
    async with current.open("admin") as access:
        made = await service.create(
            access,
            kind=body.kind,
            customer_id=body.customer_id,
            lines=_inputs(body.lines),
            notes=body.notes,
            tax_rate_bp=body.tax_rate_bp,
        )
        return await full(access, made)


@router.get("/documents/{document_id}")
async def get_document(document_id: UUID, current: CurrentBusiness) -> Document:
    async with current.open("admin") as access:
        return await full(access, document_id)


@router.patch("/documents/{document_id}")
async def update_document(
    document_id: UUID, body: DocumentChanges, current: CurrentBusiness
) -> Document:
    """Drafts only (`409 not_draft`). `lines` replaces them all."""
    async with current.open("admin") as access:
        changes = body.sent()
        if "lines" in changes:
            changes["lines"] = _inputs(body.lines or [])
        await service.update_draft(access, document_id, changes)
        return await full(access, document_id)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: UUID, current: CurrentBusiness) -> None:
    """Drafts only (`409 not_draft`): issued documents are kept."""
    async with current.open("admin") as access:
        await service.delete_draft(access, document_id)


@router.post("/documents/{document_id}/issue")
async def issue(document_id: UUID, current: CurrentBusiness, body: Issue | None = None) -> Document:
    """Numbers and dates it; it can't change after this. `422 exceptions_unconfirmed` when a line
    doesn't use a stored price and `confirm_exceptions` isn't true. Nothing is sent."""
    async with current.open("admin") as access:
        await service.issue(
            access, document_id, confirm_exceptions=body is not None and body.confirm_exceptions
        )
        return await full(access, document_id)


@router.post("/documents/{document_id}/close")
async def close(
    document_id: UUID, body: Closing, current: CurrentBusiness, provider: payments.MaybeProvider
) -> Document:
    """Quotes: accepted or declined. Invoices: paid (as recorded by the owner; no payment is
    taken) or void. `409 not_issued`, also when a customer has just paid it by card;
    `422 wrong_outcome`. A payment page the customer has open is closed first, so
    `503 payments_unavailable` if the provider can't be reached to do that."""
    if provider and body.outcome in service.OUTCOMES["invoice"]:
        # Kept apart, so that a payment found here is stored even though the change is refused.
        try:
            async with current.open("admin") as access:
                await service.get_document(access, document_id)
                await card_payments.stop(access, provider, document_id)
        except BillingError as error:
            raise payments.refusal(error) from error
    async with current.open("admin") as access:
        await service.close(access, document_id, body.outcome)
        return await full(access, document_id)


@router.post("/documents/{document_id}/invoice", status_code=201)
async def invoice_from_quote(document_id: UUID, current: CurrentBusiness) -> Document:
    """A draft invoice with the quote's lines."""
    async with current.open("admin") as access:
        made = await service.invoice_from_quote(access, document_id)
        return await full(access, made)


@router.post("/documents/{document_id}/send", status_code=202)
async def send(
    document_id: UUID, current: CurrentBusiness, body: Sending | None = None
) -> Document:
    """Your approval to email it, with the PDF attached, from the app's address under the
    business's name; replies go to the business's email. Sent once, in the background.
    `409 not_sendable` for drafts and void invoices; `422 email_needed`; `429 too_many_sends`
    after 5 in an hour."""
    async with current.open("admin") as access:
        body = body or Sending()
        await document_emails.request(access, document_id, to=body.to, message=body.message)
        return await full(access, document_id)


@router.get("/documents/{document_id}/pdf", response_class=Response)
async def pdf(document_id: UUID, current: LinkedBusiness, download: bool = False) -> Response:
    """The PDF, with the business's branding. A draft says so across the page. Opened as a plain
    link, so the business is named by `?business=`."""
    async with current.open("admin") as access:
        row = await service.get_document(access, document_id)
        content = await document_pdf.pdf(access, row)
    disposition = "attachment" if download else "inline"
    name = document_pdf.filename(row)
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )
