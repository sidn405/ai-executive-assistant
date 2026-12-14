from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class Conversation(Updated, TenantOwned, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets child rows reference both
        Index(None, "tenant_id", "user_id", "updated_at"),
        one_of("channel", "dashboard", "phone", "sms", "email"),
    )

    channel: Mapped[str] = mapped_column(server_default="dashboard")
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str | None]
    # One reply at a time. Expires by itself, so a crash cannot lock a conversation for good.
    busy_until: Mapped[datetime | None]


class Message(TenantOwned, Base):
    """One message exactly as the model provider needs it back. Never shown raw to anyone."""

    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "conversation_id", "sequence"),
        one_of("role", "user", "assistant"),
    )

    conversation_id: Mapped[UUID]
    sequence: Mapped[int]
    role: Mapped[str]
    content: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    stop_reason: Mapped[str | None]


class UsageEvent(TenantOwned, Base):
    """Append-only: what a provider charged for, at the price known when it was used."""

    __tablename__ = "usage_events"
    __table_args__ = (Index(None, "tenant_id", "occurred_at"),)

    provider: Mapped[str]
    model: Mapped[str | None]
    metric: Mapped[str]
    quantity: Mapped[int] = mapped_column(BigInteger)
    unit_cost_micros: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    cost_micros: Mapped[int] = mapped_column(BigInteger)  # millionths of a US dollar
    source_type: Mapped[str]
    source_id: Mapped[UUID | None]
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TenantSpend(Updated, TenantOwned, Base):
    """One business's running total for a UTC day, including amounts held for calls in progress."""

    __tablename__ = "tenant_spend"
    __table_args__ = (
        UniqueConstraint("tenant_id", "day"),
        CheckConstraint("cost_micros >= 0", name="cost"),
    )

    day: Mapped[date]
    cost_micros: Mapped[int] = mapped_column(BigInteger)


class PlatformSpend(Updated, Base):
    """The same total across all businesses. Global: it says nothing about any one of them."""

    __tablename__ = "platform_spend"
    __table_args__ = (CheckConstraint("cost_micros >= 0", name="cost"),)

    day: Mapped[date] = mapped_column(unique=True)
    cost_micros: Mapped[int] = mapped_column(BigInteger)
