from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

MODES = ("mock", "test", "live")


class PaymentAccount(Updated, TenantOwned, Base):
    """The business's own account at the payment provider, where its customers' money goes. One
    for each mode, so an account from testing is never used for real money."""

    __tablename__ = "payment_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "mode"),
        UniqueConstraint("account_id"),
        one_of("mode", *MODES),
    )

    mode: Mapped[str]
    account_id: Mapped[str]
    submitted: Mapped[bool] = mapped_column(server_default=false())  # the owner's details are in
    ready: Mapped[bool] = mapped_column(server_default=false())  # the provider lets it take cards
    enabled: Mapped[bool] = mapped_column(server_default=true())  # the owner's own switch


class PaymentLink(TenantOwned, Base):
    """The unguessable part of an invoice's payment address. Whoever has it can see the amount
    and pay, nothing more."""

    __tablename__ = "payment_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        UniqueConstraint("tenant_id", "document_id"),
        UniqueConstraint("token"),
        CheckConstraint("char_length(token) >= 40", name="token_length"),
    )

    document_id: Mapped[UUID]
    token: Mapped[str]


class InvoicePayment(Updated, TenantOwned, Base):
    """One visit to the provider's payment page for an invoice, and what came of it. A copy of
    what the provider last said. No card details."""

    __tablename__ = "invoice_payments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("session_id"),
        one_of("mode", *MODES),
        one_of("status", "open", "processing", "paid", "expired"),
        one_of("dispute", "asked", "open", "waiting", "lost", "won"),
        CheckConstraint("(status = 'paid') = (paid_at IS NOT NULL)", name="paid_at"),
        CheckConstraint("amount_cents > 0", name="amount"),
        CheckConstraint("fee_cents >= 0 AND fee_cents < amount_cents", name="fee"),
        CheckConstraint("refunded_cents BETWEEN 0 AND amount_cents", name="refunded"),
        Index("ix_invoice_payments_tenant_id_document_id", "tenant_id", "document_id"),
        Index("ix_invoice_payments_tenant_id_payment_id", "tenant_id", "payment_id"),
    )

    document_id: Mapped[UUID]
    mode: Mapped[str]
    account_id: Mapped[str]
    session_id: Mapped[str]
    payment_id: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="open")
    currency: Mapped[str] = mapped_column(CHAR(3))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    fee_cents: Mapped[int] = mapped_column(BigInteger)  # the site's share
    refunded_cents: Mapped[int] = mapped_column(BigInteger, server_default="0")
    disputed: Mapped[bool] = mapped_column(server_default=false())  # the bank holds or took it back
    dispute: Mapped[str | None]  # how far it has got; one that was "asked" moves no money
    answer_by: Mapped[datetime | None]  # while the bank waits for the business
    # Paid although the invoice was already marked paid or void: the owner may owe a refund.
    unexpected: Mapped[bool] = mapped_column(server_default=false())
    paid_at: Mapped[datetime | None]
