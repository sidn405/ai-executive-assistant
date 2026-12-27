from datetime import datetime, time
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of
from app.models.telephony import E164


class CallConsent(Updated, TenantOwned, Base):
    """That whoever answers a phone number agreed to calls from the assistant, or wants none.

    It belongs to the number, not to a customer record. Rows are never deleted, so a number that
    asked for no calls stays known, even one that never agreed to any.
    """

    __tablename__ = "call_consents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "number"),
        CheckConstraint(text(f"number ~ '{E164}'"), name="number"),
        one_of("status", "agreed", "ended"),
        one_of("ended_by", "customer", "business"),
        CheckConstraint(
            "status <> 'agreed' OR "
            "(how IS NOT NULL AND agreed_at IS NOT NULL AND timezone IS NOT NULL)",
            name="agreed",
        ),
        CheckConstraint(
            "(status = 'ended') = (ended_at IS NOT NULL) "
            "AND (ended_at IS NULL) = (ended_by IS NULL)",
            name="ended",
        ),
        CheckConstraint("char_length(how) BETWEEN 1 AND 200", name="how_length"),
    )

    number: Mapped[str]
    status: Mapped[str]
    how: Mapped[str | None]  # how they agreed, in the words of whoever recorded it
    timezone: Mapped[str | None]  # where they are: calling hours are theirs
    agreed_at: Mapped[datetime | None]
    recorded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None]


class OutboundRules(Updated, TenantOwned, Base):
    """When the assistant may call customers, and how many a day. The owner can only narrow the
    limits: the database refuses anything outside 8 AM to 8 PM."""

    __tablename__ = "outbound_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        CheckConstraint(
            "starts_at >= '08:00' AND ends_at <= '20:00' AND starts_at < ends_at", name="hours"
        ),
        CheckConstraint("daily_most BETWEEN 1 AND 50", name="daily_most"),
    )

    starts_at: Mapped[time] = mapped_column(server_default="09:00")
    ends_at: Mapped[time] = mapped_column(server_default="18:00")
    weekends: Mapped[bool] = mapped_column(server_default=text("false"))
    daily_most: Mapped[int] = mapped_column(SmallInteger, server_default=text("10"))


class OutboundCall(Updated, TenantOwned, Base):
    """One call to a customer, from being prepared to how it went. It is dialled at most once.

    waiting: for the owner. approved: waits for `due_at`. dialling: given to the provider.
    answered, then done. missed: nobody, or a machine. failed: the provider refused it.
    stopped: a check failed at the moment of dialling. cancelled: by the business.
    """

    __tablename__ = "outbound_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "call_id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "appointment_id"], ["appointments.tenant_id", "appointments.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"], ["billing_documents.tenant_id", "billing_documents.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        CheckConstraint(text(f"number ~ '{E164}'"), name="number"),
        # The only reasons there are. None of them is marketing.
        one_of("purpose", "appointment", "invoice", "information", "other"),
        one_of(
            "status",
            "waiting",
            "approved",
            "dialling",
            "answered",
            "done",
            "missed",
            "failed",
            "stopped",
            "cancelled",
        ),
        CheckConstraint("(purpose = 'invoice') = (document_id IS NOT NULL)", name="invoice"),
        CheckConstraint("appointment_id IS NULL OR purpose = 'appointment'", name="appointment"),
        CheckConstraint(
            "objective IS NOT NULL OR document_id IS NOT NULL OR appointment_id IS NOT NULL",
            name="has_a_reason",
        ),
        CheckConstraint("char_length(objective) BETWEEN 1 AND 500", name="objective_length"),
        # Text typed for a call is checked for selling before it is saved.
        CheckConstraint(
            "objective IS NULL OR objective_checked_at IS NOT NULL", name="objective_checked"
        ),
        CheckConstraint(
            "status IN ('waiting', 'cancelled') OR "
            "(approved_by IS NOT NULL AND approved_at IS NOT NULL AND due_at IS NOT NULL)",
            name="approved",
        ),
        CheckConstraint(
            "status NOT IN ('dialling', 'answered', 'done', 'missed', 'failed') "
            "OR dialled_at IS NOT NULL",
            name="dialled",
        ),
        Index("ix_outbound_calls_tenant_id_created_at", "tenant_id", "created_at"),
        Index("ix_outbound_calls_tenant_id_dialled_at", "tenant_id", "dialled_at"),
        Index(
            "uq_outbound_calls_open_number",
            "tenant_id",
            "number",
            unique=True,
            postgresql_where=text("status IN ('waiting', 'approved')"),
        ),
    )

    customer_id: Mapped[UUID]
    number: Mapped[str]
    purpose: Mapped[str]
    objective: Mapped[str | None]  # what the business wants from the call, in its own words
    objective_checked_at: Mapped[datetime | None]
    appointment_id: Mapped[UUID | None]
    document_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(server_default="waiting")
    reason: Mapped[str | None]  # a code: why it was missed, stopped or failed
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    due_at: Mapped[datetime | None]
    dialled_at: Mapped[datetime | None]
    provider_call_id: Mapped[str | None]
    call_id: Mapped[UUID | None]  # the call's record, once someone answered
