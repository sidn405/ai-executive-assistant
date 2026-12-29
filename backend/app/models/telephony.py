from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import false

from app.models.base import Base, TenantOwned, Updated, one_of

E164 = r"^\+[1-9][0-9]{6,14}$"


class PhoneNumber(Updated, TenantOwned, Base):
    """A number that rings this business's assistant. Released numbers are kept for the record.

    `bought`: the app bought it for this business, and gives it back to the provider when it is
    released. Others were connected by the operator, and stay in the provider account.
    """

    __tablename__ = "phone_numbers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets calls reference both
        CheckConstraint(text(f"e164 ~ '{E164}'"), name="e164"),
        one_of("provider", "twilio"),
        one_of("status", "buying", "active", "released", "failed"),
        # One business per number at a time, so a call can never reach two of them.
        Index(
            "uq_phone_numbers_active_e164",
            "e164",
            unique=True,
            postgresql_where=text("status IN ('buying', 'active')"),
        ),
        Index(
            "uq_phone_numbers_bought",
            "tenant_id",
            unique=True,
            postgresql_where=text("bought AND status IN ('buying', 'active')"),
        ),
    )

    e164: Mapped[str]
    provider: Mapped[str] = mapped_column(server_default="twilio")
    provider_sid: Mapped[str | None]  # the provider's own id, for managing the number later
    label: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    bought: Mapped[bool] = mapped_column(server_default=false())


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
        one_of("direction", "inbound", "outbound"),
        one_of("status", "ringing", "in_progress", "completed", "failed"),
        CheckConstraint(
            "transfer_status IN ('requested', 'answered', 'unanswered')", name="transfer_status"
        ),
        CheckConstraint("fallback IN ('message_mode', 'speech')", name="fallback"),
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
    # The owner who opened this call with their PIN. None for callers. The live conversation
    # trusts only this, which is set after the PIN was checked.
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    provider_call_id: Mapped[str]
    direction: Mapped[str] = mapped_column(server_default="inbound")
    from_number: Mapped[str | None]  # the other person's: on an outbound call, the one called
    status: Mapped[str] = mapped_column(server_default="ringing")
    ended_at: Mapped[datetime | None]
    duration_seconds: Mapped[int | None]
    transcript_expires_at: Mapped[datetime]
    transcript_erased_at: Mapped[datetime | None]
    owner_notified_at: Mapped[datetime | None]  # set with the email, so a retry sends none
    # The owner kept the customer although the caller gave another name, so it isn't flagged.
    caller_name_kept_at: Mapped[datetime | None]
    # requested when the assistant hands the call over; then answered or unanswered.
    transfer_status: Mapped[str | None]
    screened_as_spam: Mapped[bool] = mapped_column(server_default=text("false"))
    # How a message was taken when something failed: by the assistant's script without Claude
    # (message_mode), or by Twilio's speech recognition after the live connection failed (speech).
    fallback: Mapped[str | None]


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


class AnsweringRules(Updated, TenantOwned, Base):
    """How calls are handled: transfers to the owner, after hours, spam and blocked numbers.

    One per business, created on the first save. Until then the defaults below apply.
    """

    __tablename__ = "answering_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        CheckConstraint(
            text(f"transfer_number IS NULL OR transfer_number ~ '{E164}'"), name="transfer_number"
        ),
        CheckConstraint(
            "transfer_when = 'never' OR transfer_number IS NOT NULL", name="transfer_needs_number"
        ),
        CheckConstraint("cardinality(blocked_numbers) <= 200", name="blocked_numbers"),
        CheckConstraint(text(f"own_number IS NULL OR own_number ~ '{E164}'"), name="own_number"),
        CheckConstraint(
            "forwarding = 'none' OR own_number IS NOT NULL", name="forwarding_needs_number"
        ),
        one_of("transfer_when", "never", "emergency", "open_hours", "always"),
        one_of("after_hours", "answer", "message_only"),
        one_of("forwarding", "none", "all", "unanswered"),
    )

    transfer_number: Mapped[str | None]  # the owner's own phone
    transfer_when: Mapped[str] = mapped_column(server_default="never")
    after_hours: Mapped[str] = mapped_column(server_default="answer")
    screen_spam: Mapped[bool] = mapped_column(server_default=text("true"))
    blocked_numbers: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # The business's existing number, which its carrier forwards to the assistant's number:
    # every call, or only those the owner doesn't answer. Kept so a transfer never rings it
    # while every call to it comes straight back.
    own_number: Mapped[str | None]
    forwarding: Mapped[str] = mapped_column(server_default="none")
    version: Mapped[int] = mapped_column(server_default=text("1"))


class OwnerLine(Updated, TenantOwned, Base):
    """The phone and PIN with which one owner calls their own assistant. One per owner."""

    __tablename__ = "owner_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        UniqueConstraint("tenant_id", "phone"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(text(f"phone ~ '{E164}'"), name="phone"),
        CheckConstraint("wrong_tries BETWEEN 0 AND 5", name="wrong_tries"),
    )

    user_id: Mapped[UUID]
    phone: Mapped[str]
    pin_hash: Mapped[str]  # Argon2id, like passwords
    wrong_tries: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))


class WebhookEvent(Base):
    """Requests from providers already acted on, so a repeat does nothing.

    Global, because it is written before the business is known. Holds only the provider's id.
    """

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_key"),)

    provider: Mapped[str]
    event_key: Mapped[str]
