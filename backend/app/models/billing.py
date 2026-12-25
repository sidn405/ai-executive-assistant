from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Numeric,
    SmallInteger,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class DocumentSettings(Updated, TenantOwned, Base):
    """Branding, tax and terms for quotes and invoices, and the next numbers. One per business,
    made on first use. Numbers are taken under a row lock, so issued ones have no gaps."""

    __tablename__ = "document_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        CheckConstraint("accent_color ~ '^#[0-9a-f]{6}$'", name="accent_color"),
        CheckConstraint("logo_type IN ('image/png', 'image/jpeg')", name="logo_type"),
        CheckConstraint("(logo IS NULL) = (logo_type IS NULL)", name="logo"),
        CheckConstraint("octet_length(logo) <= 1000000", name="logo_size"),
        CheckConstraint("char_length(tax_label) BETWEEN 1 AND 40", name="tax_label"),
        CheckConstraint("tax_rate_bp BETWEEN 0 AND 10000", name="tax_rate_bp"),
        CheckConstraint("quote_valid_days BETWEEN 1 AND 365", name="quote_valid_days"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="payment_terms_days"),
        CheckConstraint("char_length(footer) <= 500", name="footer_length"),
        CheckConstraint("next_quote_number >= 1 AND next_invoice_number >= 1", name="numbers"),
    )

    accent_color: Mapped[str] = mapped_column(server_default="#0f766e")
    logo: Mapped[bytes | None] = deferred(mapped_column(LargeBinary))
    logo_type: Mapped[str | None]
    tax_label: Mapped[str] = mapped_column(server_default="Sales tax")
    tax_rate_bp: Mapped[int] = mapped_column(server_default=text("0"))  # 825 is 8.25%
    quote_valid_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("30"))
    payment_terms_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("14"))
    footer: Mapped[str | None]
    next_quote_number: Mapped[int] = mapped_column(server_default=text("1"))
    next_invoice_number: Mapped[int] = mapped_column(server_default=text("1"))


class BillingDocument(Updated, TenantOwned, Base):
    """A quote or an invoice. Drafts can change; an issued one is numbered and only its outcome
    changes after that. Totals are stored, worked out from the lines on each change."""

    __tablename__ = "billing_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "kind", "number"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        one_of("kind", "quote", "invoice"),
        one_of("source", "manual", "assistant", "automation"),
        CheckConstraint(
            "(kind = 'quote' AND status IN ('draft', 'issued', 'accepted', 'declined')) OR "
            "(kind = 'invoice' AND status IN ('draft', 'issued', 'paid', 'void'))",
            name="status",
        ),
        CheckConstraint("(status = 'draft') = (number IS NULL)", name="numbered_when_issued"),
        CheckConstraint("(status = 'draft') = (issued_on IS NULL)", name="issued_on"),
        CheckConstraint("(status = 'paid') = (paid_on IS NOT NULL)", name="paid_on"),
        CheckConstraint("NOT paid_online OR status = 'paid'", name="paid_online"),
        CheckConstraint("quote_id IS NULL OR kind = 'invoice'", name="quote_for_invoices"),
        CheckConstraint("tax_rate_bp BETWEEN 0 AND 10000", name="tax_rate_bp"),
        CheckConstraint("char_length(notes) <= 2000", name="notes_length"),
        CheckConstraint(
            "subtotal_cents >= 0 AND tax_cents >= 0 AND total_cents = subtotal_cents + tax_cents",
            name="totals",
        ),
        Index("ix_billing_documents_tenant_id_kind_status", "tenant_id", "kind", "status"),
        # The assistant drafts at most one quote a call.
        Index(
            "uq_billing_documents_call_quote",
            "tenant_id",
            "call_id",
            unique=True,
            postgresql_where=text("kind = 'quote' AND call_id IS NOT NULL"),
        ),
    )

    kind: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="draft")
    number: Mapped[int | None]
    source: Mapped[str] = mapped_column(server_default="manual")
    customer_id: Mapped[UUID]
    quote_id: Mapped[UUID | None]  # the quote an invoice was made from
    call_id: Mapped[UUID | None]
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="USD")
    tax_label: Mapped[str]
    tax_rate_bp: Mapped[int]
    notes: Mapped[str | None]
    subtotal_cents: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    tax_cents: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    total_cents: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    issued_on: Mapped[date | None]
    valid_until: Mapped[date | None]  # quotes
    due_on: Mapped[date | None]  # invoices
    paid_on: Mapped[date | None]
    # By card through the payment provider. Otherwise the owner marked it paid.
    paid_online: Mapped[bool] = mapped_column(server_default=false())
    closed_at: Mapped[datetime | None]  # accepted, declined, paid or void
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    issued_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class DocumentLine(TenantOwned, Base):
    """`price_exception` marks a price not taken unchanged from a stored service price."""

    __tablename__ = "document_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["billing_documents.tenant_id", "billing_documents.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["tenant_id", "service_id"], ["services.tenant_id", "services.id"]),
        UniqueConstraint("tenant_id", "document_id", "position"),
        CheckConstraint("char_length(description) BETWEEN 1 AND 300", name="description"),
        CheckConstraint("quantity > 0 AND quantity <= 99999", name="quantity"),
        CheckConstraint("unit_price_cents BETWEEN 0 AND 100000000", name="unit_price"),
        CheckConstraint("line_total_cents >= 0", name="line_total"),
    )

    document_id: Mapped[UUID]
    position: Mapped[int] = mapped_column(SmallInteger)
    description: Mapped[str]
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    unit_price_cents: Mapped[int] = mapped_column(BigInteger)
    line_total_cents: Mapped[int] = mapped_column(BigInteger)
    service_id: Mapped[UUID | None]
    price_exception: Mapped[bool]


class DocumentSend(TenantOwned, Base):
    """One email of a document, asked for by the owner. The outbox job sends it once."""

    __tablename__ = "document_sends"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        one_of("status", "queued", "sent"),
        CheckConstraint("(status = 'sent') = (sent_at IS NOT NULL)", name="sent_at"),
        CheckConstraint("char_length(message) <= 2000", name="message_length"),
        Index("ix_document_sends_tenant_id_document_id", "tenant_id", "document_id"),
    )

    document_id: Mapped[UUID]
    to_email: Mapped[str]
    message: Mapped[str | None]  # the owner's own words, above the summary
    status: Mapped[str] = mapped_column(server_default="queued")
    requested_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    sent_at: Mapped[datetime | None]
