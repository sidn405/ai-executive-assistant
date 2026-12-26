from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    SmallInteger,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class QuickBooksConnection(Updated, TenantOwned, Base):
    """The business's own QuickBooks company; at most one. Disconnecting empties `credentials`
    and keeps the row, so that connecting the same company again repeats nothing.

    `credentials` is sealed with CALENDAR_CREDENTIALS_KEY and bound to this row.
    """

    __tablename__ = "quickbooks_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        one_of("mode", "mock", "sandbox", "live"),
        CheckConstraint("company_id ~ '^[0-9]{1,30}$'", name="company_id"),
        CheckConstraint("char_length(company_name) <= 200", name="company_name_length"),
        CheckConstraint("(problem IS NULL) = (problem_at IS NULL)", name="problem_at"),
        CheckConstraint("problem IN ('signed_out')", name="problem"),
    )

    mode: Mapped[str]
    company_id: Mapped[str]
    company_name: Mapped[str]
    credentials: Mapped[bytes | None] = mapped_column(LargeBinary)
    item_id: Mapped[str | None]  # what invoice lines are sold as there
    connected_at: Mapped[datetime]
    connected_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    last_sent_at: Mapped[datetime | None]
    problem: Mapped[str | None]
    problem_at: Mapped[datetime | None]
    # One job at a time for a business: two could make the same customer twice.
    lease_until: Mapped[datetime | None]


class QuickBooksCustomer(TenantOwned, Base):
    """Which customer there is which customer here."""

    __tablename__ = "quickbooks_customers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "customer_id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
    )

    customer_id: Mapped[UUID]
    quickbooks_id: Mapped[str]


class QuickBooksInvoice(Updated, TenantOwned, Base):
    """How far one invoice's copy in QuickBooks has got."""

    __tablename__ = "quickbooks_invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "document_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        one_of("status", "waiting", "sent", "failed"),
        CheckConstraint("status <> 'failed' OR problem IS NOT NULL", name="failed_says_why"),
        CheckConstraint("status <> 'sent' OR quickbooks_id IS NOT NULL", name="sent_has_id"),
        Index("ix_quickbooks_invoices_tenant_id_status", "tenant_id", "status"),
    )

    document_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(server_default="waiting")
    quickbooks_id: Mapped[str | None]
    payment_id: Mapped[str | None]
    problem: Mapped[str | None]
    problem_code: Mapped[str | None]  # QuickBooks' own number for it
    # QuickBooks repeats its answer to a request it has seen, so one refused is sent as a new one.
    refusals: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))


class ZapierConnection(TenantOwned, Base):
    """The key with which the business's own Zapier account reaches this business, and no other.
    Only its hash is kept. A new key replaces the old one, and its hooks go with it."""

    __tablename__ = "zapier_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("key_hash"),
        CheckConstraint("key_hash ~ '^[0-9a-f]{64}$'", name="key_hash"),
        CheckConstraint("char_length(key_ending) = 4", name="key_ending"),
    )

    key_hash: Mapped[str]
    key_ending: Mapped[str]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    last_used_at: Mapped[datetime | None]


class ZapierHook(TenantOwned, Base):
    """An address at Zapier to tell when something happens: one for each Zap turned on."""

    __tablename__ = "zapier_hooks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["zapier_connections.tenant_id", "zapier_connections.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "event", "target_url"),
        CheckConstraint("target_url LIKE 'https://%'", name="target_url"),
        CheckConstraint("char_length(target_url) <= 1000", name="target_url_length"),
    )

    connection_id: Mapped[UUID]
    event: Mapped[str]
    target_url: Mapped[str]
    last_sent_at: Mapped[datetime | None]
