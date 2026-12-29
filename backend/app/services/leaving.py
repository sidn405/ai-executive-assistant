"""Closing a business and leaving: suspending, deleting with 30 days to undo it, and erasing; and
deleting a person's account.

A closed business answers no calls, takes no payments and does no work; see `tenancy.CLOSED`. Its
plan stops renewing (`payments.sync`), and jobs it had waiting stay waiting until it is open again.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import hash_password
from app.auth.tenancy import Access
from app.auth.tokens import new_token
from app.database import Database
from app.errors import AppError
from app.integrations.calendars import CalendarProviders
from app.integrations.ports import BillingProvider, CallProvider, TransactionalMailer
from app.models import (
    AuditEntry,
    BillingAccount,
    BusinessProfile,
    CalendarConnection,
    EmailToken,
    Membership,
    PlatformAccess,
    QuickBooksConnection,
    RecoveryCode,
    SecondStep,
    Subscription,
    Tenant,
    TermsAgreement,
    User,
    UserSession,
)
from app.services import audit, calendar_sync, numbers, outbox, payments, people, plans, quickbooks
from app.services.quickbooks import QuickBooksAccess

log = structlog.get_logger()

KEPT_FOR = timedelta(days=30)
LAST_WARNING = timedelta(days=5)
Letter = Literal["deleting", "erased_soon", "kept", "suspended", "reinstated"]


async def _locked(session: AsyncSession) -> Tenant:
    business: Tenant | None = await session.scalar(select(Tenant).with_for_update())
    if business is None:
        raise AppError(404, "no_such_business", "There is no business with that id.")
    return business


async def _changed(session: AsyncSession, business: Tenant, *letters: Letter) -> None:
    """Has the plan stop or go on renewing, and tells every owner."""
    now = datetime.now(UTC)
    if await session.scalar(select(BillingAccount.id)) is not None:
        await outbox.enqueue_billing(
            session, business.id, outbox.BILLING_SYNC, key=f"closing:{now.isoformat()}"
        )
    owners = await session.scalars(
        select(User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.role == "owner", Membership.status == "active", User.status == "active")
    )
    until = business.erase_after.isoformat() if business.erase_after else None
    for user_id in owners.all():
        for letter in letters:
            wait = KEPT_FOR - LAST_WARNING if letter == "erased_soon" else timedelta(0)
            await outbox.enqueue_billing(
                session,
                business.id,
                outbox.BUSINESS_NOTICE,
                key=f"{letter}:{now.isoformat()}:{user_id}",
                payload={"letter": letter, "user_id": str(user_id), "erase_after": until},
                delay=wait,
            )


# ----- What the site's operator does -----


async def set_suspended(
    database: Database,
    *,
    tenant_id: UUID,
    suspended: bool,
    reason: str,
    operator_id: UUID,
    request_id: str | None,
) -> None:
    reason = plans.clean_reason(reason)
    action = "suspend" if suspended else "reinstate"
    async with database.tenant_session(tenant_id) as session:
        business = await _locked(session)
        if (business.suspended_at is not None) == suspended:
            raise AppError(
                409,
                "already_so",
                "That business is already suspended." if suspended else "It isn't suspended.",
            )
        business.suspended_at = datetime.now(UTC) if suspended else None
        if business.status != "deleting":  # which stays as it is, and can still be undone
            business.status = "suspended" if suspended else "active"
        session.add(
            AuditEntry(
                tenant_id=tenant_id,
                actor_type="platform_admin",
                actor_id=operator_id,
                action=f"business.{action}",
                target_type="business",
                target_id=tenant_id,
                changes={"reason": reason},
                request_id=request_id,
            )
        )
        session.add(
            PlatformAccess(user_id=operator_id, action=action, business_id=tenant_id, reason=reason)
        )
        await session.flush()
        if business.status != "deleting":
            await _changed(session, business, "suspended" if suspended else "reinstated")
    log.info("business_suspended" if suspended else "business_reinstated", tenant_id=str(tenant_id))


# ----- What an owner does -----


async def start_deleting(access: Access) -> datetime:
    """It closes now and is erased after 30 days."""
    business = await _locked(access.session)
    if business.status == "deleting":
        raise AppError(409, "already_deleting", "This business is already being deleted.")
    business.status = "deleting"
    business.erase_after = erase_after = datetime.now(UTC) + KEPT_FOR
    audit.record(access, "business.delete", target=access.tenant_id)
    await access.session.flush()
    await _changed(access.session, business, "deleting", "erased_soon")
    log.info("business_deleting", tenant_id=str(access.tenant_id))
    return erase_after


async def keep(access: Access) -> None:
    """Undoes it. A business that was suspended is suspended again."""
    business = await _locked(access.session)
    if business.erase_after is None:
        raise AppError(409, "not_deleting", "This business isn't being deleted.")
    if business.erase_after <= datetime.now(UTC):
        raise AppError(409, "too_late", "The 30 days are over, so this can't be undone any more.")
    business.erase_after = None
    business.status = "suspended" if business.suspended_at else "active"
    audit.record(access, "business.keep", target=access.tenant_id)
    await access.session.flush()
    await _changed(access.session, business, "kept")
    log.info("business_kept", tenant_id=str(access.tenant_id))


# ----- What owners are told -----


async def send_notice(
    database: Database,
    mailer: TransactionalMailer,
    origin: str,
    tenant_id: UUID,
    event_id: UUID,
    payload: dict[str, Any],
) -> None:
    async with database.tenant_session(tenant_id) as session:
        email = await session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                User.id == UUID(payload["user_id"]),
                User.status == "active",
                Membership.role == "owner",
                Membership.status == "active",
            )
        )
        business = (await session.scalars(select(Tenant))).one()
        name = await session.scalar(select(BusinessProfile.display_name))
    written = _write(payload, business, " ".join((name or "Your business").split()), origin)
    if email is None or written is None:
        log.info("business_notice_skipped", letter=payload["letter"])
        return
    subject, body = written
    await mailer.send(
        to=email, subject=subject, text=body, idempotency_key=f"business-{tenant_id}-{event_id}"
    )
    log.info("business_notice_sent", letter=payload["letter"])


def _write(
    payload: dict[str, Any], business: Tenant, name: str, origin: str
) -> tuple[str, str] | None:
    """None when it is no longer so."""
    letter: Letter = payload["letter"]
    until = business.erase_after
    if letter in ("deleting", "erased_soon"):
        if until is None or until.isoformat() != payload["erase_after"]:
            return None
        day = f"{until:%B} {until.day}, {until.year}"
        undo = (
            f"To keep it, sign in before then and choose Keep this business:\n\n{origin}\n\n"
            "You can download everything it has there too."
        )
        if letter == "deleting":
            return (
                f"{name} is being deleted",
                f"An owner of {name} asked to delete it. It has stopped working: calls aren't "
                "answered, nothing is sent, and its plan won't renew.\n\n"
                f"On {day} (UTC) everything in it is erased for good. {undo}\n\n"
                "If this was not you or another owner, someone knows a password: keep the "
                f"business, then change yours:\n\n{origin}/forgot-password",
            )
        return (
            f"{name} will be erased on {until:%B} {until.day}",
            f"Everything in {name} will be erased for good on {day} (UTC). This can't be undone "
            f"after that.\n\n{undo}",
        )
    if letter == "kept":
        if until is not None:
            return None
        return (
            f"{name} is no longer being deleted",
            f"An owner of {name} chose to keep it, and nothing was erased.\n\n"
            "If its plan ended meanwhile, choose one again to have calls answered live:"
            f"\n\n{origin}{payments.PAGE}",
        )
    if letter == "suspended":
        if business.status != "suspended":
            return None
        return (
            f"{name} has been suspended",
            f"{name} has been suspended by the people who run this service. Calls aren't answered, "
            "nothing is sent, and its plan won't renew while it is suspended.\n\n"
            "Its records are kept. An owner can sign in to download them, or to delete the "
            f"business:\n\n{origin}\n\n"
            f"If you think this is a mistake, write to us:\n\n{origin}/contact",
        )
    if business.status != "active":
        return None
    return (
        f"{name} is working again",
        f"{name} is no longer suspended, and works as before.\n\n"
        "If its plan ended meanwhile, choose one again to have calls answered live:"
        f"\n\n{origin}{payments.PAGE}",
    )


# ----- Erasing -----


async def erase(
    database: Database,
    tenant_id: UUID,
    *,
    billing: BillingProvider | None,
    calendars: CalendarProviders | None,
    books: QuickBooksAccess | None,
    calls: CallProvider | None = None,
) -> None:
    """Once the 30 days are over. The database function checks that again, and does the erasing.
    A failure before it leaves everything in place for another try."""
    async with database.tenant_session(tenant_id) as session:
        due = await session.scalar(select(Tenant.erase_after).where(Tenant.status == "deleting"))
    if due is None or due > datetime.now(UTC):
        return
    if billing:
        await payments.sync(database, billing, tenant_id)
    async with database.tenant_session(tenant_id) as session:
        plan = await session.scalar(select(Subscription))
        if plan is not None and plans.paying(plan) and plan.ends_at is None:
            # Nobody could stop it once we have forgotten whose it is.
            raise LookupError("its plan would go on being charged")
        connections = (await session.scalars(select(CalendarConnection.id))).all()
        has_books = await session.scalar(
            select(QuickBooksConnection.id).where(QuickBooksConnection.credentials.is_not(None))
        )
    if calendars:
        for connection_id in connections:
            async with database.tenant_session(tenant_id) as session:
                access = Access(session, tenant_id, None, None, "owner")
                await calendar_sync.disconnect(access, calendars, connection_id)
    if has_books is not None:
        async with database.tenant_session(tenant_id) as session:
            await quickbooks.disconnect(Access(session, tenant_id, None, None, "owner"), books)
    await numbers.give_up_all(database, calls, tenant_id)
    async with database.system_session() as session:
        erased = await session.scalar(select(func.erase_business(tenant_id)))
    if erased:
        log.info("business_erased", tenant_id=str(tenant_id))


async def queue_erasures(database: Database) -> None:
    async with database.system_session() as session:
        await session.execute(select(func.queue_erasures()))


# ----- Deleting an account -----


async def delete_account(database: Database, user_id: UUID, *, request_id: str | None) -> None:
    """Erases the person's name, address, password and sign-ins. What they did in a business stays
    with it, as the work of a deleted account. Refused while a business has no other owner, unless
    that business is itself being deleted."""
    mine = await _belongs_to(database, user_id)
    needed = []
    for tenant_id in mine:
        async with database.tenant_session(tenant_id, user_id=user_id) as session:
            business = (await session.scalars(select(Tenant))).one()
            if business.status != "deleting" and await _only_owner(session, user_id):
                needed.append(business.name)
    if needed:
        raise AppError(
            409,
            "only_owner",
            f"You are the only owner of {' and '.join(needed)}. Make someone else an owner, or "
            "delete it, first.",
        )
    for tenant_id in mine:
        async with database.tenant_session(tenant_id, user_id=user_id) as session:
            access = Access(session, tenant_id, user_id, request_id, "member")
            business = await _locked(session)
            if business.status == "deleting" and await _only_owner(session, user_id):
                await session.execute(delete(Membership).where(Membership.user_id == user_id))
                audit.record(access, "membership.leave", target=user_id)
            else:
                await people.remove(access, user_id)
    unusable = await hash_password(new_token())
    async with database.user_session(user_id) as session:
        user = (
            await session.scalars(select(User).where(User.id == user_id).with_for_update())
        ).one()
        if await session.scalar(select(Membership.id).limit(1)) is not None:
            raise AppError(409, "joined_meanwhile", "You just joined a business. Try again.")
        await outbox.enqueue_account_email(session, user.email, "account_deleted")
        for table in (UserSession, EmailToken, RecoveryCode, SecondStep, TermsAgreement):
            await session.execute(delete(table).where(table.user_id == user_id))
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                email=f"{user_id.hex}@deleted.invalid",
                full_name="Deleted account",
                password_hash=unusable,
                email_verified_at=None,
                status="deleted",
            )
        )
    log.info("account_deleted", user_id=str(user_id))


async def _belongs_to(database: Database, user_id: UUID) -> Sequence[UUID]:
    async with database.user_session(user_id) as session:
        return (await session.scalars(select(Membership.tenant_id))).all()


async def _only_owner(session: AsyncSession, user_id: UUID) -> bool:
    owners = await session.scalars(
        select(Membership.user_id).where(Membership.role == "owner", Membership.status == "active")
    )
    return set(owners) == {user_id}
