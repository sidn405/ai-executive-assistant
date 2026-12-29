"""Who can open a business: inviting colleagues, their roles, and removing them.

Only owners change anything here. A business always keeps at least one owner. Someone removed is
refused from their next request on, on every device, because `SelectedBusiness.open` reads the
membership each time.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import hash_password
from app.auth.service import (
    Device,
    check_new_password,
    end_links,
    invalid_link,
    record_agreement,
    start_session,
)
from app.auth.tenancy import Access, Role, is_closed
from app.auth.tokens import hash_token, new_token
from app.database import Database
from app.errors import AppError
from app.integrations.ports import BreachedPasswords, TransactionalMailer
from app.models import BusinessProfile, Invitation, Membership, User
from app.services import audit, plans
from app.services.outbox import enqueue_invitation

log = structlog.get_logger()

LIFETIME = timedelta(days=7)
MOST_WAITING = 50
InvitedRole = Literal["admin", "member"]
WHAT: dict[str, str] = {
    "admin": "an admin, who can see and change almost everything",
    "member": "a member, who can use the assistant and see the business's details",
}


@dataclass(frozen=True)
class Colleague:
    user_id: UUID
    full_name: str
    email: str
    role: Role
    since: datetime


@dataclass(frozen=True)
class Team:
    people: list[Colleague]
    invitations: Sequence[Invitation]
    included: plans.Included


def _role(name: str) -> Role:
    return "owner" if name == "owner" else "admin" if name == "admin" else "member"


async def team(access: Access, *, plans_on: bool) -> Team:
    rows = await access.session.execute(
        select(User.id, User.full_name, User.email, Membership.role, Membership.created_at)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.status == "active")
        .order_by(Membership.created_at, User.id)
    )
    return Team(
        [Colleague(row[0], row[1], row[2], _role(row[3]), row[4]) for row in rows],
        (await access.session.scalars(select(Invitation).order_by(Invitation.created_at))).all(),
        await plans.includes(access.session, "colleagues", plans_on=plans_on),
    )


async def _check_plan(access: Access, *, plans_on: bool) -> None:
    has = await plans.includes(access.session, "colleagues", plans_on=plans_on)
    if not has.allowed:
        raise AppError(
            402, "plan_no_colleagues", f"Inviting colleagues comes with {plans.named(has.plans)}."
        )


async def invite(access: Access, *, email: str, role: InvitedRole, plans_on: bool) -> UUID:
    """Also sends an earlier invitation again, with a new link and the role given now."""
    await _check_plan(access, plans_on=plans_on)
    already = await access.session.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(User.email == email, Membership.status == "active")
    )
    if already is not None:
        raise AppError(409, "already_here", "They already belong to this business.")
    waiting = await access.session.scalar(
        select(func.count()).select_from(Invitation).where(Invitation.email != email)
    )
    if (waiting or 0) >= MOST_WAITING:
        raise AppError(409, "too_many", f"At most {MOST_WAITING} invitations can wait at once.")
    values = {
        "role": role,
        "token_hash": None,  # a link sent earlier stops working
        "expires_at": datetime.now(UTC) + LIFETIME,
        "invited_by": access.user_id,
    }
    invitation_id: UUID = (
        await access.session.scalars(
            insert(Invitation)
            .values(tenant_id=access.tenant_id, email=email, **values)
            .on_conflict_do_update(index_elements=["tenant_id", "email"], set_=values)
            .returning(Invitation.id)
        )
    ).one()
    await enqueue_invitation(access.session, access.tenant_id, invitation_id)
    audit.record(access, "invitation.send", target=invitation_id, changes={"role": role})
    return invitation_id


async def take_back(access: Access, invitation_id: UUID) -> None:
    gone = await access.session.scalar(
        delete(Invitation).where(Invitation.id == invitation_id).returning(Invitation.id)
    )
    if gone is None:
        raise AppError(404, "not_found", "That invitation was not found. It may have been used.")
    audit.record(access, "invitation.take_back", target=invitation_id)


async def _owners(session: AsyncSession) -> set[UUID]:
    """Locked, so that two owners who remove each other at once can't leave nobody."""
    rows = await session.scalars(
        select(Membership.user_id)
        .where(Membership.role == "owner", Membership.status == "active")
        .order_by(Membership.id)
        .with_for_update()
    )
    return set(rows)


def _last_owner() -> AppError:
    return AppError(
        409, "last_owner", "A business needs at least one owner. Make someone else an owner first."
    )


async def change_role(access: Access, user_id: UUID, role: Role, *, plans_on: bool) -> None:
    owners = await _owners(access.session)
    if role != "owner" and owners == {user_id}:
        raise _last_owner()
    if role == "owner" and user_id not in owners:
        await _check_plan(access, plans_on=plans_on)
    before = await access.session.scalar(
        select(Membership.role).where(Membership.user_id == user_id)
    )
    if before is None:
        raise AppError(404, "not_found", "They don't belong to this business any more.")
    if before == role:
        return
    await access.session.execute(
        update(Membership).where(Membership.user_id == user_id).values(role=role)
    )
    audit.record(
        access, "membership.change_role", target=user_id, changes={"from": before, "to": role}
    )


async def remove(access: Access, user_id: UUID) -> None:
    """What they did stays. Their phone and PIN for calling the assistant go with them."""
    if await _owners(access.session) == {user_id}:
        raise _last_owner()
    role = await access.session.scalar(
        delete(Membership).where(Membership.user_id == user_id).returning(Membership.role)
    )
    if role is None:
        raise AppError(404, "not_found", "They don't belong to this business any more.")
    left = user_id == access.user_id
    audit.record(
        access,
        "membership.leave" if left else "membership.remove",
        target=user_id,
        changes={"role": role},
    )


# ----- The invitation itself: a link, opened by someone who doesn't belong yet -----


async def send_invitation(
    database: Database,
    mailer: TransactionalMailer,
    origin: str,
    tenant_id: UUID,
    invitation_id: UUID,
) -> None:
    """The link is made now, at sending time, so no usable link is ever queued."""
    token = new_token()
    async with database.tenant_session(tenant_id) as session:
        found = (
            await session.execute(
                update(Invitation)
                .where(Invitation.id == invitation_id, Invitation.expires_at > func.now())
                .values(token_hash=hash_token(token))
                .returning(Invitation.email, Invitation.role)
            )
        ).first()
        if found is None:
            return  # taken back, used, or too late
        business = _plain(
            (await session.scalars(select(BusinessProfile.display_name))).one_or_none() or ""
        )
    await mailer.send(
        to=found.email,
        subject=f"You're invited to join {business}",
        text=(
            f"{business} has invited you to join them here as {WHAT[found.role]}.\n\n"
            # After "#" so that browsers never send the token to a server or in a Referer header.
            f"{origin}/invitation#{tenant_id.hex}{token}\n\n"
            "The link works once, for 7 days. If you don't know this business, ignore this email."
        ),
    )


def _plain(name: str) -> str:
    """The one part of the email its sender chooses. Short, on one line, and nothing that a mail
    program would turn into a link."""
    return " ".join(re.sub(r"[/:@<>]|\.(?=\w)", " ", name).split())[:80] or "A business"


def _read(link: str) -> tuple[UUID, bytes]:
    match = re.fullmatch(r"([0-9a-f]{32})([\w-]{43})", link)
    if match is None:
        raise invalid_link()
    return UUID(match[1]), hash_token(match[2])


async def _waiting(session: AsyncSession, token_hash: bytes, *, lock: bool = False) -> Invitation:
    query = select(Invitation).where(
        Invitation.token_hash == token_hash, Invitation.expires_at > func.now()
    )
    found: Invitation | None = await session.scalar(query.with_for_update() if lock else query)
    if found is None or await is_closed(session):
        raise invalid_link()
    return found


@dataclass(frozen=True)
class Offer:
    business_name: str
    email: str
    role: str
    has_account: bool


async def look(database: Database, link: str) -> Offer:
    """What the link is for. The business named in it is opened only to find an invitation by its
    256-bit token, so a made-up link reaches nothing."""
    tenant_id, token_hash = _read(link)
    async with database.tenant_session(tenant_id) as session:
        found = await _waiting(session, token_hash)
        name = (await session.scalars(select(BusinessProfile.display_name))).one()
        account = await session.scalar(
            select(User.id).where(User.email == found.email, User.email_verified_at.is_not(None))
        )
        return Offer(name, found.email, found.role, account is not None)


async def accept(
    database: Database, link: str, *, user_id: UUID, plans_on: bool, request_id: str | None
) -> UUID:
    tenant_id, token_hash = _read(link)
    async with database.tenant_session(tenant_id, user_id=user_id) as session:
        found = await _waiting(session, token_hash, lock=True)
        email = (await session.scalars(select(User.email).where(User.id == user_id))).one()
        if email.casefold() != found.email.casefold():
            raise AppError(
                403,
                "other_account",
                f"This invitation is for {found.email}. Sign in with that address to accept it.",
            )
        await _join(session, found, user_id, plans_on=plans_on, request_id=request_id)
    return tenant_id


async def accept_as_new(
    database: Database,
    breached: BreachedPasswords | None,
    link: str,
    *,
    full_name: str,
    password: str,
    device: Device,
    replaces: str | None,
    plans_on: bool,
    request_id: str | None,
) -> tuple[UUID, str]:
    """Makes the account too, and signs in: the link was emailed, so it proves the address.
    Returns the business and the cookie.

    An account someone registered with this address but never confirmed is taken over, password and
    all: whoever made it hasn't shown that the address is theirs.
    """
    tenant_id, token_hash = _read(link)
    async with database.tenant_session(tenant_id) as session:
        email = (await _waiting(session, token_hash)).email
    await check_new_password(breached, password, email)
    password_hash = await hash_password(password)
    async with database.tenant_session(tenant_id) as session:
        found = await _waiting(session, token_hash, lock=True)
        values = {
            "password_hash": password_hash,
            "full_name": full_name,
            "email_verified_at": func.now(),
        }
        user_id = await session.scalar(
            insert(User)
            .values(email=found.email, **values)
            .on_conflict_do_update(
                index_elements=[User.email],
                set_=values,
                where=(User.email_verified_at.is_(None)) & (User.status == "active"),
            )
            .returning(User.id)
        )
        if user_id is None:
            raise AppError(
                409, "has_account", "You already have an account. Sign in to accept the invitation."
            )
        await end_links(session, user_id)
        await record_agreement(session, user_id)
        await _join(session, found, user_id, plans_on=plans_on, request_id=request_id)
        cookie = await start_session(
            session, user_id, password_hash, code_checked=False, device=device, replaces=replaces
        )
    return tenant_id, cookie


async def _join(
    session: AsyncSession,
    invitation: Invitation,
    user_id: UUID,
    *,
    plans_on: bool,
    request_id: str | None,
) -> None:
    role = _role(invitation.role)
    access = Access(session, invitation.tenant_id, user_id, request_id, role)
    await _check_plan(access, plans_on=plans_on)
    await session.execute(
        insert(Membership)
        .values(tenant_id=invitation.tenant_id, user_id=user_id, role=role)
        # Someone who already belongs keeps the role they have.
        .on_conflict_do_nothing(index_elements=["tenant_id", "user_id"])
    )
    await session.delete(invitation)
    audit.record(access, "invitation.accept", target=invitation.id, changes={"role": role})
    log.info("invitation_accepted", tenant_id=str(invitation.tenant_id))
