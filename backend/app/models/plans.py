from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    SmallInteger,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class Plan(Updated, Base):
    """A price level and what it includes each month. Global: the same for every business.
    The application may only read it."""

    __tablename__ = "plans"
    __table_args__ = (
        CheckConstraint("price_cents >= 0", name="price"),
        CheckConstraint("call_minutes >= 0 AND chats >= 0", name="allowances"),
        CheckConstraint("(call_minutes = 0) = (extra_minute_cents IS NULL)", name="extra_minute"),
        CheckConstraint("extra_minute_cents > 0", name="extra_minute_price"),
        CheckConstraint("daily_ai_limit_micros > 0", name="daily_ai_limit"),
        CheckConstraint("newsletter_emails >= 0", name="newsletter_emails"),
    )

    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    position: Mapped[int] = mapped_column(SmallInteger, unique=True)
    price_cents: Mapped[int]  # a month, in US dollars
    call_minutes: Mapped[int]
    chats: Mapped[int]
    extra_minute_cents: Mapped[int | None]  # none when the plan has no calls
    daily_ai_limit_micros: Mapped[int] = mapped_column(BigInteger)  # a safety limit, not a promise
    # Whether its owner may add another business, which then needs a plan of its own.
    more_businesses: Mapped[bool] = mapped_column(server_default=false())
    automations: Mapped[bool] = mapped_column(server_default=false())
    supplies: Mapped[bool] = mapped_column(server_default=false())
    quickbooks: Mapped[bool] = mapped_column(server_default=false())
    zapier: Mapped[bool] = mapped_column(server_default=false())
    outbound_calls: Mapped[bool] = mapped_column(server_default=false())
    # Whether other people can be invited. Without it, only its owners can open the business.
    colleagues: Mapped[bool] = mapped_column(server_default=false())
    # Emails of newsletters and flyers a month, one for each person. None at 0.
    newsletter_emails: Mapped[int] = mapped_column(server_default="0")


class Subscription(Updated, TenantOwned, Base):
    """The plan a business is on. No row means none.

    With a provider's subscription id the business pays, and the row is a copy of what the
    provider last said. Without one, the site's operator gave it the plan and nothing is charged.
    """

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        UniqueConstraint("provider_subscription_id"),
        one_of("status", "active", "past_due", "ended"),
        CheckConstraint("(status = 'past_due') = (past_due_since IS NOT NULL)", name="past_due"),
        CheckConstraint(
            "(provider_subscription_id IS NULL) = (price_cents IS NULL)", name="provider_price"
        ),
        CheckConstraint("extra_minutes_cap >= 0", name="extra_minutes_cap"),
    )

    plan_key: Mapped[str] = mapped_column(ForeignKey("plans.key"))
    started_at: Mapped[datetime]  # monthly periods run from here
    status: Mapped[str] = mapped_column(server_default="active")
    past_due_since: Mapped[datetime | None]
    provider_subscription_id: Mapped[str | None]
    price_cents: Mapped[int | None]  # what it pays; the plan's price may have changed since
    period_starts_at: Mapped[datetime | None]
    period_ends_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]  # when a cancelled one stops, or stopped
    next_plan_key: Mapped[str | None] = mapped_column(ForeignKey("plans.key"))  # a downgrade
    # Extra minutes a period after which callers leave a message instead. Null: no limit.
    extra_minutes_cap: Mapped[int | None]


class BillingAccount(TenantOwned, Base):
    """A business's customer record at the payment provider. It outlives any one subscription."""

    __tablename__ = "billing_accounts"
    __table_args__ = (UniqueConstraint("tenant_id"), UniqueConstraint("customer_id"))

    customer_id: Mapped[str]


class ExtraMinuteCharge(Updated, TenantOwned, Base):
    """One finished period's call minutes past the allowance, on the terms in force then."""

    __tablename__ = "extra_minute_charges"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "provider_subscription_id",
            "period_starts_at",
            name="uq_extra_minute_charges_period",
        ),
        one_of("status", "pending", "charged", "nothing"),
        CheckConstraint("(status = 'charged') = (provider_item_id IS NOT NULL)", name="charged"),
        CheckConstraint("extra_minutes >= 0", name="extra_minutes"),
    )

    provider_subscription_id: Mapped[str]
    period_starts_at: Mapped[datetime]
    period_ends_at: Mapped[datetime]
    included_minutes: Mapped[int]
    cap: Mapped[int | None]
    minute_cents: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="pending")
    extra_minutes: Mapped[int | None]  # counted once, before anything is charged
    provider_item_id: Mapped[str | None]
