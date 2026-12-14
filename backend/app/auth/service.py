"""Accounts, sign-in sessions and email links.

Public answers never reveal whether an email address has an account.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import hash_password, password_problem, verify_password
from app.auth.tokens import hash_token, new_token
from app.database import Database
from app.errors import AppError
from app.models import EmailToken, Membership, Tenant, User, UserSession
from app.services.outbox import enqueue_account_email

log = structlog.get_logger()

SESSION_LIFETIME = timedelta(days=30)
SESSION_IDLE_LIMIT = timedelta(days=7)
LAST_SEEN_PRECISION = timedelta(minutes=5)


@dataclass(frozen=True)
class Device:
    ip_prefix: str
    user_agent: str | None


@dataclass(frozen=True)
class SignedIn:
    user_id: UUID
    session_id: UUID


@dataclass(frozen=True)
class Business:
    id: UUID
    name: str
    status: str
    role: str
    is_demo: bool


def invalid_link() -> AppError:
    return AppError(400, "invalid_link", "This link has expired or was already used.")


def invalid_credentials() -> AppError:
    return AppError(401, "invalid_credentials", "The email or password is incorrect.")


def check_password(password: str, email: str = "") -> None:
    if problem := password_problem(password, email=email):
        raise AppError(422, "weak_password", problem)


async def register(database: Database, *, email: str, password: str, full_name: str) -> None:
    check_password(password, email)
    password_hash = await hash_password(password)
    async with database.system_session() as session:
        # An existing account keeps its password: registering again must not change it.
        await session.execute(
            insert(User)
            .values(email=email, password_hash=password_hash, full_name=full_name)
            .on_conflict_do_nothing(index_elements=[User.email])
        )
        await enqueue_account_email(session, email, "verify")


async def request_email(database: Database, *, email: str, reset: bool) -> None:
    async with database.system_session() as session:
        await enqueue_account_email(session, email, "reset" if reset else "verify")


async def login(
    database: Database, *, email: str, password: str, device: Device, replaces: str | None
) -> str:
    """Returns the new cookie value."""
    async with database.system_session() as session:
        user = await session.scalar(select(User).where(User.email == email))
    matches = await verify_password(user.password_hash if user else None, password)
    if user is None or not matches or user.status != "active":
        raise invalid_credentials()
    if user.email_verified_at is None:
        # Safe to say: only someone with the right password gets here.
        raise AppError(403, "email_not_verified", "Confirm your email address first.")
    async with database.system_session() as session:
        return await _start_session(
            session, user.id, user.password_hash, device=device, replaces=replaces
        )


async def verify_email(
    database: Database, *, token: str, password: str, device: Device, replaces: str | None
) -> str:
    """Confirm the address and sign in.

    The password is required so that someone who registers another person's address cannot
    have the account confirmed by that person clicking the link.
    """
    async with database.system_session() as session:
        user = await session.scalar(
            select(User)
            .join(EmailToken, EmailToken.user_id == User.id)
            .where(*_usable(token, "verify"), User.status == "active")
        )
    if user is None:
        raise invalid_link()
    if not await verify_password(user.password_hash, password):
        raise AppError(401, "invalid_credentials", "The password is incorrect.")
    async with database.system_session() as session:
        await _consume(session, token, "verify")
        await session.execute(
            update(User)
            .where(User.id == user.id, User.email_verified_at.is_(None))
            .values(email_verified_at=func.now())
        )
        cookie = await _start_session(
            session, user.id, user.password_hash, device=device, replaces=replaces
        )
    log.info("email_verified", user_id=str(user.id))
    return cookie


async def reset_password(database: Database, *, token: str, password: str) -> str:
    """Set a new password and sign out everywhere. Returns the account's email address."""
    async with database.system_session() as session:
        email = await session.scalar(
            select(User.email)
            .join(EmailToken, EmailToken.user_id == User.id)
            .where(*_usable(token, "reset"))
        )
    if email is None:
        raise invalid_link()
    check_password(password, email)
    password_hash = await hash_password(password)
    async with database.system_session() as session:
        user_id = await _consume(session, token, "reset")
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                password_hash=password_hash,
                # Receiving the link proves control of the address.
                email_verified_at=func.coalesce(User.email_verified_at, func.now()),
            )
        )
        await session.execute(
            update(EmailToken)
            .where(EmailToken.user_id == user_id, EmailToken.consumed_at.is_(None))
            .values(consumed_at=func.now())
        )
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        await enqueue_account_email(session, email, "password_changed")
    log.info("password_reset", user_id=str(user_id))
    return email


async def authenticate(database: Database, cookie: str) -> SignedIn | None:
    now = datetime.now(UTC)
    async with database.system_session() as session:
        found = await session.scalar(
            select(UserSession)
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.token_hash == hash_token(cookie),
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
                UserSession.last_seen_at > now - SESSION_IDLE_LIMIT,
                User.status == "active",
            )
        )
        if found is None:
            return None
        if found.last_seen_at < now - LAST_SEEN_PRECISION:
            found.last_seen_at = now
        return SignedIn(user_id=found.user_id, session_id=found.id)


async def account(database: Database, user_id: UUID) -> tuple[User, list[Business]]:
    async with database.user_session(user_id) as session:
        user = (await session.scalars(select(User).where(User.id == user_id))).one()
        rows = await session.execute(
            select(Tenant.id, Tenant.name, Tenant.status, Membership.role, Tenant.is_demo)
            .join(Membership, Membership.tenant_id == Tenant.id)
            .order_by(Tenant.name)
        )
        return user, [Business(*row) for row in rows]


async def list_sessions(database: Database, user_id: UUID) -> list[UserSession]:
    now = datetime.now(UTC)
    async with database.system_session() as session:
        rows = await session.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
                UserSession.last_seen_at > now - SESSION_IDLE_LIMIT,
            )
            .order_by(UserSession.last_seen_at.desc())
        )
        return list(rows)


async def revoke_session(database: Database, *, user_id: UUID, session_id: UUID) -> None:
    async with database.system_session() as session:
        result = await session.execute(
            update(UserSession)
            .where(
                UserSession.id == session_id,
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=func.now())
            .returning(UserSession.id)
        )
        if result.first() is None:
            raise AppError(404, "not_found", "That session was not found.")


async def delete_expired(database: Database) -> None:
    """Sessions record where someone signed in, so they are not kept indefinitely."""
    cutoff = datetime.now(UTC) - timedelta(days=30)
    async with database.system_session() as session:
        for model in (UserSession, EmailToken):
            await session.execute(delete(model).where(model.expires_at < cutoff))


def _usable(token: str, purpose: str) -> tuple[ColumnElement[bool], ...]:
    return (
        EmailToken.token_hash == hash_token(token),
        EmailToken.purpose == purpose,
        EmailToken.consumed_at.is_(None),
        EmailToken.expires_at > func.now(),
    )


async def _consume(session: AsyncSession, token: str, purpose: str) -> UUID:
    """One statement, so two simultaneous requests cannot both use the link."""
    user_id: UUID | None = await session.scalar(
        update(EmailToken)
        .where(*_usable(token, purpose))
        .values(consumed_at=func.now())
        .returning(EmailToken.user_id)
    )
    if user_id is None:
        raise invalid_link()
    return user_id


async def _start_session(
    session: AsyncSession,
    user_id: UUID,
    verified_hash: str,
    *,
    device: Device,
    replaces: str | None,
) -> str:
    # The lock and comparison stop a sign-in with the old password from completing just
    # after a reset has revoked every session.
    current = await session.scalar(
        select(User.password_hash)
        .where(User.id == user_id, User.status == "active")
        .with_for_update(read=True)
    )
    if current != verified_hash:
        raise invalid_credentials()
    if replaces:
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == hash_token(replaces))
            .values(revoked_at=func.coalesce(UserSession.revoked_at, func.now()))
        )
    cookie = new_token()
    session.add(
        UserSession(
            user_id=user_id,
            token_hash=hash_token(cookie),
            expires_at=datetime.now(UTC) + SESSION_LIFETIME,
            ip_prefix=device.ip_prefix,
            user_agent=(device.user_agent or "")[:300] or None,
        )
    )
    return cookie
