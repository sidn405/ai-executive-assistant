"""The site operator's admin page: who subscribes, what they use and what it costs.

The operator is the one account named in the settings. Being signed in as it isn't enough: the
page opens for half an hour after the password and a code from an authenticator app. Every look
and every change is written to `platform_access_log`; opening one business needs a reason. Nothing
here returns a business's customers, calls, messages, emails or documents.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select, text, update

from app.auth import totp
from app.auth.passwords import verify_password
from app.auth.rate_limit import ADMIN_CODE, ADMIN_UNLOCK, RateLimiter
from app.config import Settings
from app.database import Database
from app.errors import AppError
from app.models import (
    AuditEntry,
    Membership,
    NewsletterPause,
    PhoneNumber,
    Plan,
    PlatformAccess,
    PlatformSpend,
    Tenant,
    TenantSpend,
    User,
    UserSession,
)
from app.services import newsletter_delivery, plans

log = structlog.get_logger()

UNLOCKED_FOR = timedelta(minutes=30)


@dataclass(frozen=True)
class Operator:
    user_id: UUID
    session_id: UUID
    unlocked_until: datetime | None


@dataclass(frozen=True)
class Listed:
    id: UUID
    name: str
    status: str
    is_demo: bool
    created_at: datetime
    plan_key: str | None
    plan_status: str | None
    pays: bool
    period_starts_at: datetime
    call_minutes: int
    chats: int
    month_cost_micros: int
    newsletters_paused: bool


@dataclass(frozen=True)
class Board:
    businesses: list[Listed]
    plans: Sequence[Plan]
    spent_today_micros: int


@dataclass(frozen=True)
class Owner:
    full_name: str
    email: str


@dataclass(frozen=True)
class MonthCost:
    month: date
    cost_micros: int


@dataclass(frozen=True)
class Change:
    at: datetime
    action: str
    reason: str | None


@dataclass(frozen=True)
class Details:
    id: UUID
    name: str
    status: str
    is_demo: bool
    created_at: datetime
    suspended_at: datetime | None
    erase_after: datetime | None
    plan: Plan | None
    standing: plans.Standing
    pays: bool
    usage: plans.Usage
    owners: list[Owner]
    numbers: list[str]
    costs: list[MonthCost]
    changes: list[Change]
    newsletter_pause: NewsletterPause | None


def is_operator(settings: Settings, email: str) -> bool:
    named = settings.platform_admin_email
    return bool(
        named and settings.platform_admin_code_key and named.strip().casefold() == email.casefold()
    )


async def find_operator(
    database: Database, settings: Settings, *, user_id: UUID, session_id: UUID
) -> Operator | None:
    async with database.system_session() as session:
        found = (
            await session.execute(
                select(User.email, UserSession.admin_until)
                .join(UserSession, UserSession.user_id == User.id)
                .where(
                    UserSession.id == session_id,
                    User.id == user_id,
                    User.email_verified_at.is_not(None),
                )
            )
        ).first()
    if found is None or not is_operator(settings, found.email):
        return None
    until = found.admin_until
    return Operator(user_id, session_id, until if until and until > datetime.now(UTC) else None)


async def unlock(
    database: Database,
    settings: Settings,
    limiter: RateLimiter,
    operator: Operator,
    *,
    password: str,
    code: str,
) -> datetime:
    await limiter.hit(ADMIN_UNLOCK, str(operator.user_id))
    async with database.system_session() as session:
        password_hash = await session.scalar(
            select(User.password_hash).where(User.id == operator.user_id)
        )
    assert settings.platform_admin_code_key is not None  # noqa: S101 - is_operator checked it
    key = totp.decode_key(settings.platform_admin_code_key.get_secret_value())
    right_password = await verify_password(password_hash, password)
    step = totp.matching_step(key, code)
    # A code is spent once used, so one seen over a shoulder is worthless.
    if (
        not right_password
        or step is None
        or not await limiter.first(ADMIN_CODE, f"{operator.user_id}:{step}")
    ):
        log.warning("admin_unlock_refused", user_id=str(operator.user_id))
        raise AppError(
            403, "wrong_password_or_code", "The password or code is wrong, or the code was used."
        )
    await limiter.clear(ADMIN_UNLOCK, str(operator.user_id))
    until = datetime.now(UTC) + UNLOCKED_FOR
    async with database.system_session() as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.id == operator.session_id)
            .values(admin_until=until)
        )
        session.add(PlatformAccess(user_id=operator.user_id, action="unlock"))
    log.info("admin_unlocked", user_id=str(operator.user_id))
    return until


async def lock(database: Database, operator: Operator) -> None:
    async with database.system_session() as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.id == operator.session_id)
            .values(admin_until=None)
        )


async def board(database: Database, operator: Operator) -> Board:
    async with database.system_session() as session:
        # The function writes the log entry.
        rows = await session.execute(
            text("SELECT * FROM platform_businesses(:session)"), {"session": operator.session_id}
        )
        spent = await session.scalar(
            select(PlatformSpend.cost_micros).where(PlatformSpend.day == datetime.now(UTC).date())
        )
        return Board(
            [Listed(**row) for row in rows.mappings()],
            (await session.scalars(select(Plan).order_by(Plan.position))).all(),
            spent or 0,
        )


async def details(
    database: Database, operator: Operator, business_id: UUID, reason: str
) -> Details:
    reason = plans.clean_reason(reason)
    async with database.tenant_session(business_id) as session:
        business = await session.scalar(select(Tenant))
        if business is None:
            raise AppError(404, "no_such_business", "There is no business with that id.")
        # In the same transaction as the reading, so neither happens alone.
        session.add(
            PlatformAccess(
                user_id=operator.user_id, action="view", business_id=business_id, reason=reason
            )
        )
        found = await plans.overview(session)
        owners = await session.execute(
            select(User.full_name, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.role == "owner", Membership.status == "active")
            .order_by(User.email)
        )
        numbers = await session.scalars(
            select(PhoneNumber.e164).where(PhoneNumber.status == "active").order_by(PhoneNumber.id)
        )
        month = func.date_trunc("month", TenantSpend.day)
        costs = await session.execute(
            select(month, func.sum(TenantSpend.cost_micros))
            .group_by(month)
            .order_by(month.desc())
            .limit(6)
        )
        changes = await session.scalars(
            select(AuditEntry)
            .where(AuditEntry.actor_type == "platform_admin")
            .order_by(AuditEntry.created_at.desc())
            .limit(20)
        )
        return Details(
            business.id,
            business.name,
            business.status,
            business.is_demo,
            business.created_at,
            business.suspended_at,
            business.erase_after,
            found.plan,
            found.standing,
            found.pays,
            found.usage,
            [Owner(*row) for row in owners],
            [number[-4:] for number in numbers],
            [MonthCost(at.date(), int(cost)) for at, cost in costs],
            [Change(c.created_at, c.action, (c.changes or {}).get("reason")) for c in changes],
            await newsletter_delivery.paused(session),
        )


async def change_plan(
    database: Database, operator: Operator, key: str, values: dict[str, Any], reason: str
) -> None:
    reason = plans.clean_reason(reason)
    if (values["call_minutes"] == 0) != (values["extra_minute_cents"] is None):
        raise AppError(
            422,
            "extra_minute",
            "A plan with call minutes needs a price for extra ones, and a plan without has none.",
        )
    async with database.system_session() as session:
        # The application role can't change plans itself. The function writes the log entry.
        changed = await session.scalar(
            text(
                "SELECT platform_change_plan(:session, :key, :price_cents, :call_minutes, :chats, "
                ":extra_minute_cents, :daily_ai_limit_micros, :newsletter_emails, "
                ":more_businesses, :automations, :supplies, :quickbooks, :zapier, "
                ":outbound_calls, :colleagues, :reason)"
            ),
            values | {"session": operator.session_id, "key": key, "reason": reason},
        )
    if not changed:
        raise AppError(404, "no_such_plan", "There is no such plan.")


async def access_log(database: Database) -> Sequence[PlatformAccess]:
    async with database.system_session() as session:
        rows = await session.scalars(
            select(PlatformAccess).order_by(PlatformAccess.created_at.desc()).limit(200)
        )
        return rows.all()
