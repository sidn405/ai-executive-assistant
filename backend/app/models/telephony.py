from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

E164 = r"^\+[1-9][0-9]{6,14}$"


class PhoneNumber(Updated, TenantOwned, Base):
    """A number that rings this business's assistant. Released numbers are kept for the record."""

    __tablename__ = "phone_numbers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets calls reference both
        CheckConstraint(text(f"e164 ~ '{E164}'"), name="e164"),
        one_of("provider", "twilio"),
        one_of("status", "active", "released"),
        # One business per number at a time, so a call can never reach two of them.
        Index(
            "uq_phone_numbers_active_e164",
            "e164",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    e164: Mapped[str]
    provider: Mapped[str] = mapped_column(server_default="twilio")
    provider_sid: Mapped[str | None]  # the provider's own id, for managing the number later
    label: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")


class Call(Updated, TenantOwned, Base):
    """One call. What was said is the linked conversation, erased when `transcript_expires_at`
    passes. The record of the call itself stays."""

    __tablename__ = "calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "provider_call_id"),
        ForeignKeyConstraint(
            ["tenant_id", "phone_number_id"], ["phone_numbers.tenant_id", "phone_numbers.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"], ["conversations.tenant_id", "conversations.id"]
        ),
        one_of("direction", "inbound"),
        one_of("status", "ringing", "in_progress", "completed", "failed"),
        CheckConstraint(text(f"from_number IS NULL OR from_number ~ '{E164}'"), name="from_number"),
        Index("ix_calls_tenant_id_created_at", "tenant_id", "created_at"),
        Index(
            "ix_calls_transcript_expires_at",
            "transcript_expires_at",
            postgresql_where=text("transcript_erased_at IS NULL"),
        ),
    )

    phone_number_id: Mapped[UUID]
    customer_id: Mapped[UUID | None]  # none when the caller's number was withheld
    conversation_id: Mapped[UUID | None]  # set once the live conversation starts
    provider_call_id: Mapped[str]
    direction: Mapped[str] = mapped_column(server_default="inbound")
    from_number: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="ringing")
    ended_at: Mapped[datetime | None]
    duration_seconds: Mapped[int | None]
    transcript_expires_at: Mapped[datetime]
    transcript_erased_at: Mapped[datetime | None]
    owner_notified_at: Mapped[datetime | None]  # set with the email, so a retry sends none


class CallSummary(TenantOwned, Base):
    """What a call was about, written once when it ends. Kept after the transcript is erased:
    it is the message the caller left for the business."""

    __tablename__ = "call_summaries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "call_id"),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        # claude and mock summarise what was said; silent and unavailable are fixed text.
        one_of("source", "claude", "mock", "silent", "unavailable"),
    )

    call_id: Mapped[UUID]
    source: Mapped[str]
    caller_name: Mapped[str | None]
    reason: Mapped[str | None]
    summary: Mapped[str]
    message: Mapped[str | None]  # what the caller asked to pass on
    answers: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default="[]")
    urgent: Mapped[bool] = mapped_column(server_default=text("false"))


class ApprovalRequest(Updated, TenantOwned, Base):
    """Something only the owner can decide, such as a booking a caller asked for."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        one_of("kind", "booking", "quote", "callback", "price_exception", "other"),
        one_of("status", "pending", "approved", "declined"),
        Index("ix_approval_requests_tenant_id_status", "tenant_id", "status"),
    )

    call_id: Mapped[UUID | None]
    customer_id: Mapped[UUID | None]
    kind: Mapped[str]
    details: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    decided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]


class WebhookEvent(Base):
    """Requests from providers already acted on, so a repeat does nothing.

    Global, because it is written before the business is known. Holds only the provider's id.
    """

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_key"),)

    provider: Mapped[str]
    event_key: Mapped[str]
