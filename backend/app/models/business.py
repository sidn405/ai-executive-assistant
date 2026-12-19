from datetime import date, time
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    Computed,
    Index,
    SmallInteger,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from app.models.base import Base, TenantOwned, Updated, one_of


class IndustryTemplate(Updated, Base):
    """Suggested services and questions for a trade. Global and read-only to the application."""

    __tablename__ = "industry_templates"

    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    content: Mapped[dict[str, Any]]
    version: Mapped[int] = mapped_column(server_default=text("1"))


class BusinessProfile(Updated, TenantOwned, Base):
    __tablename__ = "business_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        CheckConstraint("call_transcript_days BETWEEN 1 AND 365", name="call_transcript_days"),
        CheckConstraint("buffer_minutes BETWEEN 0 AND 240", name="buffer_minutes"),
        CheckConstraint("booking_days_ahead BETWEEN 1 AND 365", name="booking_days_ahead"),
        CheckConstraint("briefing_at BETWEEN '04:00' AND '12:00'", name="briefing_at"),
    )

    display_name: Mapped[str]
    legal_name: Mapped[str | None]
    industry_key: Mapped[str | None]
    phone: Mapped[str | None]
    email: Mapped[str | None] = mapped_column(CITEXT)
    website: Mapped[str | None]
    address: Mapped[dict[str, Any] | None]
    timezone: Mapped[str]
    description: Mapped[str | None]
    service_areas: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    policies: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    emergency_procedure: Mapped[str | None]
    # How long what callers said is kept. The record that a call happened stays.
    call_transcript_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("90"))
    # Whether a call where the caller said nothing is emailed. Off: it's only in call history.
    email_silent_calls: Mapped[bool] = mapped_column(server_default=text("false"))
    # When the owners' morning email goes out, in the business's time zone. None: it doesn't.
    briefing_at: Mapped[time | None]
    # Appointments: time kept free after each one, and how far ahead the assistant may offer.
    buffer_minutes: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    booking_days_ahead: Mapped[int] = mapped_column(SmallInteger, server_default=text("30"))
    version: Mapped[int] = mapped_column(server_default=text("1"))


class BusinessHours(Updated, TenantOwned, Base):
    """Opening hours in the business's time zone.

    `closes_at` at or before `opens_at` means closing on the next day, so 00:00 to 00:00 is
    open all day. A weekday with no row is closed.
    """

    __tablename__ = "business_hours"
    __table_args__ = (
        UniqueConstraint("tenant_id", "weekday", "opens_at"),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday"),
    )

    weekday: Mapped[int] = mapped_column(SmallInteger)  # 0 is Monday, as in Python
    opens_at: Mapped[time]
    closes_at: Mapped[time]


class BusinessClosure(Updated, TenantOwned, Base):
    __tablename__ = "business_closures"
    __table_args__ = (
        Index(None, "tenant_id", "starts_on"),
        CheckConstraint("ends_on >= starts_on", name="dates"),
    )

    starts_on: Mapped[date]
    ends_on: Mapped[date]
    reason: Mapped[str | None]


class Service(Updated, TenantOwned, Base):
    """An offering and its approved price: the assistant's only source for prices."""

    __tablename__ = "services"
    __table_args__ = (
        Index(None, "tenant_id"),
        # Two services with one name could carry two prices, leaving the assistant to guess.
        Index("uq_services_name", "tenant_id", text("lower(name)"), unique=True),
        one_of("price_type", "fixed", "starting_at", "hourly", "per_unit", "tiered", "quote_only"),
        # One price exists exactly when the type promises one. Tiered prices are in the tiers.
        CheckConstraint(
            "(price_type IN ('quote_only', 'tiered')) = (price_minor IS NULL)", name="price"
        ),
        CheckConstraint("price_minor >= 0", name="price_not_negative"),
        # A rate or tiers count something: square feet, rooms, windows.
        CheckConstraint(
            "(price_type IN ('per_unit', 'tiered')) = (unit_name IS NOT NULL)", name="unit"
        ),
        CheckConstraint(
            "minimum_minor IS NULL OR (price_type = 'per_unit' AND minimum_minor >= 0)",
            name="minimum",
        ),
        CheckConstraint("(price_type = 'tiered') = (price_tiers IS NOT NULL)", name="tiers"),
        CheckConstraint(
            "price_tiers IS NULL OR (jsonb_typeof(price_tiers) = 'array' "
            "AND jsonb_array_length(price_tiers) BETWEEN 1 AND 10)",
            name="tiers_shape",
        ),
        CheckConstraint("duration_minutes > 0", name="duration"),
        UniqueConstraint("tenant_id", "id"),  # for appointments' composite foreign key
    )

    name: Mapped[str]
    description: Mapped[str | None]
    price_type: Mapped[str]
    price_minor: Mapped[int | None] = mapped_column(BigInteger)  # per unit, for per_unit
    unit_name: Mapped[str | None]  # what is counted, as in "per square foot"
    minimum_minor: Mapped[int | None] = mapped_column(BigInteger)  # per_unit only
    # tiered: [{"up_to": 1000, "price_minor": 22500}, ...], sizes rising; larger is quoted.
    price_tiers: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="USD")
    duration_minutes: Mapped[int | None]
    is_quotable: Mapped[bool] = mapped_column(server_default=true())
    active: Mapped[bool] = mapped_column(server_default=true())


class Faq(Updated, TenantOwned, Base):
    __tablename__ = "faqs"
    __table_args__ = (
        Index(None, "tenant_id"),
        Index("ix_faqs_search", "search", postgresql_using="gin"),
        # A suggested question waits, switched off, until the owner answers it.
        CheckConstraint("answer <> '' OR NOT active", name="answered"),
    )

    question: Mapped[str]
    answer: Mapped[str]
    search: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, (question || ' '::text) || answer)",
            persisted=True,  # PostgreSQL 18 defaults to virtual, which cannot be indexed
        ),
        deferred=True,
    )
    active: Mapped[bool] = mapped_column(server_default=true())
