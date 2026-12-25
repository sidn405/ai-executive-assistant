"""Which numbers ring which business.

Numbers belong to the site's provider account, so a business cannot claim one itself: the site's
operator connects it, with a reason, from the command line (`python -m app.operator`). Each
change is in the business's audit log as the platform administrator's. Owners and admins see
their numbers in the dashboard.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import CallProvider
from app.models import AuditEntry, PhoneNumber, Tenant
from app.models.telephony import E164
from app.services import plans

VOICE_PATH = "/api/v1/webhooks/twilio/voice"


@dataclass(frozen=True)
class Number:
    e164: str
    label: str | None
    connected_at: datetime


async def list_numbers(access: Access) -> list[Number]:
    rows = await access.session.scalars(
        select(PhoneNumber).where(PhoneNumber.status == "active").order_by(PhoneNumber.created_at)
    )
    return [Number(n.e164, n.label, n.created_at) for n in rows]


def _audit(tenant_id: UUID, action: str, target: UUID, reason: str, e164: str) -> AuditEntry:
    return AuditEntry(
        tenant_id=tenant_id,
        actor_type="platform_admin",
        actor_id=None,
        action=action,
        target_type="phone_number",
        target_id=target,
        # Never the whole number: the log is kept for good.
        changes={"reason": reason, "number_ending": e164[-4:]},
    )


def _check(e164: str, reason: str) -> str:
    if not re.fullmatch(E164, e164):
        raise AppError(
            422, "invalid_number", "Give the number in E.164 form, such as +13125550100."
        )
    reason = " ".join(reason.split())
    if not 5 <= len(reason) <= 200:
        raise AppError(422, "reason_needed", "Say why, in 5 to 200 characters.")
    return reason


async def connect(
    database: Database,
    provider: CallProvider,
    *,
    tenant_id: UUID,
    e164: str,
    reason: str,
    origin: str,
    fallback_url: str | None,
    label: str | None = None,
) -> str:
    """Points the number at this site, then records it as the business's. Returns its id at
    the provider."""
    reason = _check(e164, reason)
    if fallback_url is not None and not fallback_url.startswith("https://"):
        raise AppError(422, "invalid_fallback", "The fallback address must use https.")
    async with database.tenant_session(tenant_id) as session:
        if await session.get(Tenant, tenant_id) is None:
            raise AppError(404, "no_such_business", "There is no business with that id.")
        if not await plans.takes_calls(session):
            raise AppError(409, "plan_has_no_calls", "That business has no plan with live calls.")
    try:
        sid = await provider.point_number(
            e164, voice_url=origin + VOICE_PATH, fallback_url=fallback_url
        )
    except LookupError as error:
        raise AppError(404, "not_our_number", "The provider account has no such number.") from error
    try:
        async with database.tenant_session(tenant_id) as session:
            number = PhoneNumber(tenant_id=tenant_id, e164=e164, provider_sid=sid, label=label)
            session.add(number)
            await session.flush()
            session.add(_audit(tenant_id, "phone_number.connect", number.id, reason, e164))
    except IntegrityError as error:
        raise AppError(409, "number_in_use", "That number already rings a business.") from error
    return sid


async def move(
    database: Database,
    provider: CallProvider,
    *,
    tenant_id: UUID,
    e164: str,
    reason: str,
    origin: str,
) -> str:
    """Points a business's number at this site's present address, after that has changed. What
    answers when the site is down stays as it was."""
    reason = _check(e164, reason)
    async with database.tenant_session(tenant_id) as session:
        number_id = await session.scalar(
            select(PhoneNumber.id).where(PhoneNumber.e164 == e164, PhoneNumber.status == "active")
        )
        if number_id is None:
            raise AppError(404, "no_such_number", "That business has no such active number.")
        try:
            sid = await provider.point_number(
                e164, voice_url=origin + VOICE_PATH, fallback_url=None, keep_fallback=True
            )
        except LookupError as error:
            raise AppError(
                404, "not_our_number", "The provider account has no such number."
            ) from error
        session.add(_audit(tenant_id, "phone_number.move", number_id, reason, e164))
    return sid


async def release(database: Database, *, tenant_id: UUID, e164: str, reason: str) -> None:
    """The number stops ringing this business. It is kept, marked released, for the record of
    its calls; the provider account still holds it."""
    reason = _check(e164, reason)
    async with database.tenant_session(tenant_id) as session:
        number_id = await session.scalar(
            update(PhoneNumber)
            .where(PhoneNumber.e164 == e164, PhoneNumber.status == "active")
            .values(status="released")
            .returning(PhoneNumber.id)
        )
        if number_id is None:
            raise AppError(404, "no_such_number", "That business has no such active number.")
        session.add(_audit(tenant_id, "phone_number.release", number_id, reason, e164))
