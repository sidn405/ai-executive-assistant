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
)
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class NewsletterSubscription(Updated, TenantOwned, Base):
    """That whoever has an email address agreed to newsletters, or no longer wants them.

    It belongs to the address, not to a customer record: it holds whatever customer the address is
    moved to, and an address that asked to stop stays stopped.
    """

    __tablename__ = "newsletter_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("token"),
        one_of("status", "agreed", "ended"),
        one_of("ended_by", "customer", "business"),
        CheckConstraint(
            "(status = 'ended') = (ended_at IS NOT NULL) "
            "AND (ended_at IS NULL) = (ended_by IS NULL)",
            name="ended",
        ),
        CheckConstraint("char_length(how) BETWEEN 1 AND 200", name="how_length"),
    )

    email: Mapped[str]  # lower case, as in customer_contacts
    token: Mapped[str]  # in every newsletter's unsubscribe link
    status: Mapped[str] = mapped_column(server_default="agreed")
    how: Mapped[str]  # how they agreed, in the words of whoever recorded it
    agreed_at: Mapped[datetime]
    recorded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None]


class Newsletter(Updated, TenantOwned, Base):
    """A newsletter or flyer. It changes only as a draft; sending takes an owner's approval."""

    __tablename__ = "newsletters"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("files_token"),
        one_of("kind", "newsletter", "flyer"),
        one_of("status", "draft", "sending", "sent"),
        CheckConstraint(
            "(status = 'draft') = (approved_by IS NULL) "
            "AND (approved_by IS NULL) = (approved_at IS NULL)",
            name="approved",
        ),
        CheckConstraint("(status = 'sent') = (finished_at IS NOT NULL)", name="finished"),
        CheckConstraint("char_length(subject) BETWEEN 1 AND 200", name="subject_length"),
        CheckConstraint("char_length(heading) BETWEEN 1 AND 200", name="heading_length"),
        CheckConstraint("char_length(body) BETWEEN 1 AND 10000", name="body_length"),
        CheckConstraint("(button_label IS NULL) = (button_url IS NULL)", name="button"),
        CheckConstraint("(picture IS NULL) = (picture_text IS NULL)", name="picture"),
        CheckConstraint("octet_length(picture) <= 2000000", name="picture_size"),
        Index("ix_newsletters_tenant_id_created_at", "tenant_id", "created_at"),
    )

    kind: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="draft")
    subject: Mapped[str]
    heading: Mapped[str]
    body: Mapped[str]  # plain text; "## " starts a heading and "- " a list item
    button_label: Mapped[str | None]
    button_url: Mapped[str | None]
    picture: Mapped[bytes | None] = deferred(mapped_column(LargeBinary))  # always a JPEG
    picture_text: Mapped[str | None]  # what it shows, for those who can't see it
    files_token: Mapped[str]  # in the web address of its pictures, which an email needs
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class NewsletterSend(TenantOwned, Base):
    """One newsletter for one subscriber. There can be none without a subscription."""

    __tablename__ = "newsletter_sends"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "newsletter_id"], ["newsletters.tenant_id", "newsletters.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            ["newsletter_subscriptions.tenant_id", "newsletter_subscriptions.id"],
        ),
        UniqueConstraint("tenant_id", "newsletter_id", "subscription_id"),
        # skipped: they stopped before it left. failed: the provider wouldn't take it.
        one_of("status", "queued", "sent", "skipped", "failed"),
        CheckConstraint("(status = 'sent') = (sent_at IS NOT NULL)", name="sent_at"),
        Index("ix_newsletter_sends_tenant_id_created_at", "tenant_id", "created_at"),
    )

    newsletter_id: Mapped[UUID]
    subscription_id: Mapped[UUID]
    batch: Mapped[int] = mapped_column(SmallInteger)  # emails go out this many at a time
    status: Mapped[str] = mapped_column(server_default="queued")
    sent_at: Mapped[datetime | None]
