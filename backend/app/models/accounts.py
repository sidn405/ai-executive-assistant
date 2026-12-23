from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, LargeBinary, UniqueConstraint, false, func
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class User(Updated, Base):
    """A person who can sign in. Global: one person may belong to several businesses."""

    __tablename__ = "users"
    __table_args__ = (one_of("status", "active", "disabled"),)

    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str]
    full_name: Mapped[str]
    email_verified_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(server_default="active")


class Tenant(Updated, Base):
    """One subscribing business. Row-level security applies to its `id`."""

    __tablename__ = "tenants"
    __table_args__ = (one_of("status", "onboarding", "active", "suspended", "deleting"),)

    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="onboarding")
    is_demo: Mapped[bool] = mapped_column(server_default=false())
    # Set on businesses created once payments were switched on. Older ones work without a plan.
    plan_required: Mapped[bool] = mapped_column(server_default=false())


class Membership(Updated, TenantOwned, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        Index(None, "user_id"),
        one_of("role", "owner", "admin", "member"),
        one_of("status", "active", "disabled"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="active")


class UserSession(Base):
    """A signed-in browser. Only the SHA-256 of the cookie value is stored."""

    __tablename__ = "user_sessions"
    __table_args__ = (Index(None, "user_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime]
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]
    admin_until: Mapped[datetime | None]  # the operator's admin page is open until then
    ip_prefix: Mapped[str | None]
    user_agent: Mapped[str | None]


class EmailToken(Base):
    """A single-use link sent by email. Only the SHA-256 of the token is stored."""

    __tablename__ = "email_tokens"
    __table_args__ = (Index(None, "user_id"), one_of("purpose", "verify", "reset"))

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    purpose: Mapped[str]
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime]
    consumed_at: Mapped[datetime | None]
