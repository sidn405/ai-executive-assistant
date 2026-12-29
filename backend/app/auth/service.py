"""Accounts, sign-in sessions and email links.

Public answers never reveal whether an email address has an account.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import second_step
from app.auth.passwords import hash_password, password_problem, verify_password
from app.auth.rate_limit import RateLimiter
from app.auth.sealed import Sealer
from app.auth.tokens import hash_token, new_token
from app.config import TERMS_VERSION
from app.database import Database
from app.errors import AppError
from app.integrations.ports import BreachedPasswords
from app.models import EmailToken, Membership, Tenant, TermsAgreement, User, UserSession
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
    erase_after: datetime | None


def invalid_link() -> AppError:
    return AppError(400, "invalid_link", "This link has expired or was already used.")


def invalid_credentials() -> AppError:
    return AppError(401, "invalid_credentials", "The email or password is incorrect.")


def check_password(password: str, email: str = "") -> None:
    if problem := password_problem(password, email=email):
        raise AppError(422, "weak_password", problem)


async def check_new_password(
    breached: BreachedPasswords | None, password: str, email: str = ""
) -> None:
    check_password(password, email)
    if breached is not None and await breached.has(password):
        raise AppError(
            422,
            "weak_password",
            "This password has appeared in a data breach at another site, so others may try it. "
            "Choose a different one.",
        )


def check_terms(version: str) -> None:
    """Nobody agrees to a version they weren't shown."""
    if version != TERMS_VERSION:
        raise AppError(
            409,
            "terms_changed",
            "Our terms have just changed. Reload this page, read them and try again.",
        )


async def record_agreement(session: AsyncSession, user_id: UUID) -> None:
    """To the terms as they are now. The later time counts: an account nobody had confirmed can be
    taken over by the person whose address it is."""
    now = {"created_at": func.now()}
    await session.execute(
        insert(TermsAgreement)
        .values(user_id=user_id, version=TERMS_VERSION)
        .on_conflict_do_update(
            index_elements=[TermsAgreement.user_id, TermsAgreement.version], set_=now
        )
    )


async def agree_to_terms(database: Database, user_id: UUID, version: str) -> None:
    check_terms(version)
    async with database.system_session() as session:
        if not await has_agreed(session, user_id):  # the first time stays on record
            await record_agreement(session, user_id)


async def has_agreed(session: AsyncSession, user_id: UUID) -> bool:
    found = await session.scalar(
        select(TermsAgreement.id).where(
            TermsAgreement.user_id == user_id, TermsAgreement.version == TERMS_VERSION
        )
    )
    return found is not None


async def register(database: Database, *, email: str, password: str, full_name: str) -> None:
    """Only once they have agreed to the terms: see `check_terms`."""
    check_password(password, email)
    password_hash = await hash_password(password)
    async with database.system_session() as session:
        # An existing account keeps its password: registering again must not change it.
        user_id = await session.scalar(
            insert(User)
            .values(email=email, password_hash=password_hash, full_name=full_name)
            .on_conflict_do_nothing(index_elements=[User.email])
            .returning(User.id)
        )
        if user_id is not None:
            await record_agreement(session, user_id)
        await enqueue_account_email(session, email, "verify")


async def request_email(database: Database, *, email: str, reset: bool) -> None:
    async with database.system_session() as session:
        await enqueue_account_email(session, email, "reset" if reset else "verify")


async def login(
    database: Database,
    sealer: Sealer | None,
    limiter: RateLimiter,
    *,
    email: str,
    password: str,
    code: str | None,
    device: Device,
    replaces: str | None,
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
    checked = await second_step.check(database, sealer, limiter, user.id, code)
    async with database.system_session() as session:
        return await start_session(
            session,
            user.id,
            user.password_hash,
            code_checked=checked,
            device=device,
            replaces=replaces,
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
        cookie = await start_session(
            session,
            user.id,
            user.password_hash,
            code_checked=False,
            device=device,
            replaces=replaces,
        )
    log.info("email_verified", user_id=str(user.id))
    return cookie


async def reset_password(
    database: Database, breached: BreachedPasswords | None, *, token: str, password: str
) -> User:
    """Set a new password and sign out everywhere. Returns the account."""
    async with database.system_session() as session:
        user = await session.scalar(
            select(User)
            .join(EmailToken, EmailToken.user_id == User.id)
            .where(*_usable(token, "reset"))
        )
    if user is None:
        raise invalid_link()
    await check_new_password(breached, password, user.email)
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
        await end_links(session, user_id)
        await end_sessions(session, user_id)
        await enqueue_account_email(session, user.email, "password_changed")
    log.info("password_reset", user_id=str(user_id))
    return user


async def change_password(
    database: Database,
    breached: BreachedPasswords | None,
    *,
    user: User,
    session_id: UUID,
    password: str,
) -> None:
    """For someone signed in who has just given their password. Every other device is signed out,
    and links sent earlier stop working."""
    await check_new_password(breached, password, user.email)
    password_hash = await hash_password(password)
    async with database.system_session() as session:
        changed = await session.scalar(
            update(User)
            .where(User.id == user.id, User.password_hash == user.password_hash)
            .values(password_hash=password_hash)
            .returning(User.id)
        )
        if changed is None:  # it was changed or reset elsewhere meanwhile
            raise AppError(409, "try_again", "Your password was changed elsewhere. Try again.")
        await end_links(session, user.id)
        await end_sessions(session, user.id, but=session_id)
        await enqueue_account_email(session, user.email, "password_changed")
    log.info("password_changed", user_id=str(user.id))


async def ask_to_change_email(database: Database, *, user: User, email: str) -> None:
    """The address changes only once its link is opened and the password given again. Whether
    another account has it is told to that address, not to the person asking."""
    if email.casefold() == user.email.casefold():
        raise AppError(422, "same_email", "That is already your email address.")
    async with database.system_session() as session:
        await enqueue_account_email(session, email, "change_email", user_id=user.id)
        await enqueue_account_email(session, user.email, "change_email_asked")
    log.info("email_change_asked", user_id=str(user.id))


async def confirm_new_email(database: Database, *, token: str, password: str) -> None:
    """The password is required because the address may have been mistyped: without it, whoever
    got the link could take over the account."""
    async with database.system_session() as session:
        found = (
            await session.execute(
                select(User, EmailToken.new_email)
                .join(EmailToken, EmailToken.user_id == User.id)
                .where(*_usable(token, "change"), User.status == "active")
            )
        ).first()
    if found is None:
        raise invalid_link()
    user, email = found
    if not await verify_password(user.password_hash, password):
        raise AppError(403, "wrong_password", "The password is incorrect.")
    try:
        async with database.system_session() as session:
            await _consume(session, token, "change")
            changed = await session.scalar(
                update(User)
                .where(User.id == user.id, User.password_hash == user.password_hash)
                .values(email=email, email_verified_at=func.now())
                .returning(User.id)
            )
            if changed is None:
                raise invalid_link()
            # A reset link sent to the old address must not open the account any more.
            await end_links(session, user.id)
            await enqueue_account_email(session, user.email, "email_changed", user_id=user.id)
    except IntegrityError as error:  # someone registered it since the link was sent
        raise invalid_link() from error
    log.info("email_changed", user_id=str(user.id))


async def end_links(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        update(EmailToken)
        .where(EmailToken.user_id == user_id, EmailToken.consumed_at.is_(None))
        .values(consumed_at=func.now())
    )


async def end_sessions(session: AsyncSession, user_id: UUID, *, but: UUID | None = None) -> None:
    ended = update(UserSession).where(
        UserSession.user_id == user_id, UserSession.revoked_at.is_(None)
    )
    if but is not None:
        ended = ended.where(UserSession.id != but)
    await session.execute(ended.values(revoked_at=func.now()))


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
            select(
                Tenant.id,
                Tenant.name,
                Tenant.status,
                Membership.role,
                Tenant.is_demo,
                Tenant.erase_after,
            )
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


async def start_session(
    session: AsyncSession,
    user_id: UUID,
    verified_hash: str,
    *,
    code_checked: bool,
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
    # Every way in passes here, so none can skip the second step.
    if not code_checked and await second_step.is_on(session, user_id):
        raise second_step.code_needed()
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
