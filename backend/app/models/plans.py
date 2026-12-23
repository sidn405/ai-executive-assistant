from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, SmallInteger, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated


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
    )

    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    position: Mapped[int] = mapped_column(SmallInteger, unique=True)
    price_cents: Mapped[int]  # a month, in US dollars
    call_minutes: Mapped[int]
    chats: Mapped[int]
    extra_minute_cents: Mapped[int | None]  # none when the plan has no calls
    daily_ai_limit_micros: Mapped[int] = mapped_column(BigInteger)  # a safety limit, not a promise


class Subscription(Updated, TenantOwned, Base):
    """The plan a business is on. No row means none: only the site's safety limits apply."""

    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("tenant_id"),)

    plan_key: Mapped[str] = mapped_column(ForeignKey("plans.key"))
    started_at: Mapped[datetime]  # monthly periods run from here
