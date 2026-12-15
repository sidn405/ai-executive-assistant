from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class Customer(Updated, TenantOwned, Base):
    """Someone who contacted the business, or whom the owner added.

    A customer merged into another keeps its row, empty, pointing at the one it became, so
    old links still lead somewhere and the merge can be traced.
    """

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets contacts and calls reference both
        ForeignKeyConstraint(
            ["tenant_id", "merged_into_id"], ["customers.tenant_id", "customers.id"]
        ),
        one_of("source", "phone", "manual"),
        CheckConstraint("merged_into_id <> id", name="not_merged_into_itself"),
        CheckConstraint("char_length(address) <= 500", name="address_length"),
    )

    display_name: Mapped[str | None]  # unknown until the caller gives it
    source: Mapped[str] = mapped_column(server_default="phone")
    address: Mapped[str | None]
    merged_into_id: Mapped[UUID | None]


class CustomerContact(Updated, TenantOwned, Base):
    """One way to reach a customer. A phone number belongs to one customer per business."""

    __tablename__ = "customer_contacts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "value"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        one_of("kind", "phone", "email"),
    )

    customer_id: Mapped[UUID]
    kind: Mapped[str]
    value: Mapped[str]  # E.164 for phones, lower case for email


class CustomerNote(TenantOwned, Base):
    """Something the owner wrote down about a customer. Not shown to the assistant."""

    __tablename__ = "customer_notes"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        CheckConstraint("char_length(body) BETWEEN 1 AND 2000", name="body_length"),
        Index("ix_customer_notes_tenant_id_customer_id", "tenant_id", "customer_id"),
    )

    customer_id: Mapped[UUID]
    body: Mapped[str]
    written_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class Lead(Updated, TenantOwned, Base):
    """Work a customer might give the business, and how far it got.

    The estimated value is the owner's own guess, entered by hand. It is never revenue and is
    never added to it.
    """

    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        UniqueConstraint(
            "tenant_id", "call_id"
        ),  # one lead from a call, however often it is summarised
        one_of("stage", "new", "contacted", "quoted", "won", "lost"),
        one_of("source", "call", "manual"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 200", name="title_length"),
        CheckConstraint(
            "estimated_value_cents BETWEEN 0 AND 100000000", name="estimated_value_cents"
        ),
        CheckConstraint(
            "(stage IN ('won', 'lost')) = (closed_at IS NOT NULL)", name="closed_when_won_or_lost"
        ),
        Index("ix_leads_tenant_id_stage", "tenant_id", "stage"),
    )

    customer_id: Mapped[UUID]
    call_id: Mapped[UUID | None]
    title: Mapped[str]
    stage: Mapped[str] = mapped_column(server_default="new")
    source: Mapped[str]
    estimated_value_cents: Mapped[int | None]
    closed_at: Mapped[datetime | None]
