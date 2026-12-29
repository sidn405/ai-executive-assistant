from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    LargeBinary,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class User(Updated, Base):
    """A person who can sign in. Global: one person may belong to several businesses."""

    __tablename__ = "users"
    __table_args__ = (one_of("status", "active", "disabled", "deleted"),)

    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str]
    full_name: Mapped[str]
    email_verified_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(server_default="active")


class Tenant(Updated, Base):
    """One subscribing business. Row-level security applies to its `id`."""

    __tablename__ = "tenants"
    __table_args__ = (
        one_of("status", "onboarding", "active", "suspended", "deleting"),
        CheckConstraint("(status = 'deleting') = (erase_after IS NOT NULL)", name="erase_after"),
        CheckConstraint(
            "status = 'deleting' OR (status = 'suspended') = (suspended_at IS NOT NULL)",
            name="suspended_at",
        ),
    )

    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="onboarding")
    is_demo: Mapped[bool] = mapped_column(server_default=false())
    # Set on businesses created once payments were switched on. Older ones work without a plan.
    plan_required: Mapped[bool] = mapped_column(server_default=false())
    suspended_at: Mapped[datetime | None]  # kept while deleting, so undoing goes back to it
    erase_after: Mapped[datetime | None]
    # Closing it stopped its plan from renewing, so opening it again lets the plan renew.
    renewal_stopped: Mapped[bool] = mapped_column(server_default=false())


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
    __table_args__ = (
        Index(None, "user_id"),
        one_of("purpose", "verify", "reset", "change"),
        CheckConstraint("(purpose = 'change') = (new_email IS NOT NULL)", name="new_email"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    purpose: Mapped[str]
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime]
    consumed_at: Mapped[datetime | None]
    new_email: Mapped[str | None] = mapped_column(CITEXT)  # the address a "change" link is for


class SecondStep(Base):
    """A person's authenticator app. Signing in asks for its codes once it is confirmed."""

    __tablename__ = "second_steps"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), unique=True)
    sealed_key: Mapped[bytes] = mapped_column(LargeBinary)  # encrypted, and bound to the person
    confirmed_at: Mapped[datetime | None]
    # The time step of the last code used. One code, and any before it, never works again.
    last_step: Mapped[int] = mapped_column(BigInteger, server_default="0")


class RecoveryCode(Base):
    """Signs someone in once without their authenticator app. Only its SHA-256 is stored."""

    __tablename__ = "recovery_codes"
    __table_args__ = (UniqueConstraint("user_id", "code_hash"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    code_hash: Mapped[bytes] = mapped_column(LargeBinary)
    used_at: Mapped[datetime | None]


class TermsAgreement(Base):
    """That a person agreed to one version of the site's terms, and when."""

    __tablename__ = "terms_agreements"
    __table_args__ = (UniqueConstraint("user_id", "version"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    version: Mapped[str]


class Invitation(TenantOwned, Base):
    """Someone asked to join a business. Deleted once accepted or taken back."""

    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        one_of("role", "admin", "member"),
    )

    email: Mapped[str] = mapped_column(CITEXT)
    role: Mapped[str]
    # Of the link last emailed. Null until the email is sent.
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime]
    invited_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
