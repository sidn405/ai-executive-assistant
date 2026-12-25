from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

CATEGORIES = (
    "owner",  # written by an owner or admin
    "assistant",  # drafted by the assistant on a call: always waits for approval
    "appointment_confirmed",
    "appointment_changed",
    "appointment_reminder",
    "automation",  # an owner's automation wrote it, with the owner's words
    "payment_link",  # asked for on a call, written from the invoice: also always waits
)
# Made from stored records, so a business may let these go without asking.
RULE_CATEGORIES = ("appointment_confirmed", "appointment_changed", "appointment_reminder")
RULE_MODES = ("off", "draft", "send")


class EmailMessage(Updated, TenantOwned, Base):
    """An email to a customer. It leaves only as `queued`, which takes an owner's or admin's
    approval or a rule the business set for its category; the outbox job sends it once.

    `held_reason` says why a message a rule would have sent is waiting instead.
    """

    __tablename__ = "email_messages"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "appointment_id"], ["appointments.tenant_id", "appointments.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        one_of("category", *CATEGORIES),
        one_of("status", "draft", "queued", "sent", "discarded"),
        CheckConstraint("(status = 'sent') = (sent_at IS NOT NULL)", name="sent_at"),
        # Nothing the assistant wrote leaves without a person approving it.
        CheckConstraint(
            "category NOT IN ('assistant', 'payment_link') OR status IN ('draft', 'discarded') "
            "OR approved_by IS NOT NULL",
            name="assistant_approved",
        ),
        CheckConstraint("char_length(to_email) BETWEEN 3 AND 254", name="to_email_length"),
        CheckConstraint("char_length(subject) BETWEEN 1 AND 200", name="subject_length"),
        CheckConstraint("char_length(body) BETWEEN 1 AND 10000", name="body_length"),
        Index("ix_email_messages_tenant_id_status", "tenant_id", "status"),
        Index("ix_email_messages_tenant_id_customer_id", "tenant_id", "customer_id"),
    )

    category: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="draft")
    to_email: Mapped[str]
    address_from_caller: Mapped[bool] = mapped_column(server_default="false")
    subject: Mapped[str]
    body: Mapped[str]
    customer_id: Mapped[UUID | None]
    appointment_id: Mapped[UUID | None]
    call_id: Mapped[UUID | None]
    held_reason: Mapped[str | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    sent_at: Mapped[datetime | None]


class EmailRule(Updated, TenantOwned, Base):
    """What happens to one category of email made from stored records. No row means off."""

    __tablename__ = "email_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "category"),
        one_of("category", *RULE_CATEGORIES),
        one_of("mode", *RULE_MODES),
    )

    category: Mapped[str]
    mode: Mapped[str]
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
