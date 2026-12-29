"""Which numbers ring which business.

Numbers belong to the site's provider account. A business gets one in either of two ways:

- Its owner picks one and the app buys it. That costs the site money every month, so it takes a
  plan with minutes that is paid for, is limited to one a business, and stops at a limit for the
  whole site which is 0 until the operator raises it. A background job does the buying, so that a
  lost answer from the provider is asked about again and never bought twice.
- The site's operator connects one, with a reason, from the command line (`python -m
  app.operator`). That is in the business's audit log as the platform administrator's.

Owners and admins see their numbers in the dashboard.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import Access, is_closed
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    AvailableNumber,
    CallProvider,
    NumberRefused,
    NumberUnavailable,
)
from app.models import AuditEntry, PhoneNumber, Tenant
from app.models.telephony import E164
from app.services import audit, outbox, plans

log = structlog.get_logger()

VOICE_PATH = "/api/v1/webhooks/twilio/voice"
US_LOCAL = re.compile(r"\+1[2-9]\d{2}[2-9]\d{6}")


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


async def release(
    database: Database,
    *,
    tenant_id: UUID,
    e164: str,
    reason: str,
    provider: CallProvider | None = None,
) -> bool:
    """The number stops ringing this business. It is kept, marked released, for the record of
    its calls. One the app bought is given back to the provider, for good: the answer is then
    True. Any other stays in the provider account."""
    reason = _check(e164, reason)
    async with database.tenant_session(tenant_id) as session:
        number = await session.scalar(
            select(PhoneNumber)
            .where(PhoneNumber.e164 == e164, PhoneNumber.status.in_(HELD))
            .with_for_update()
        )
        if number is None:
            raise AppError(404, "no_such_number", "That business has no such active number.")
        if number.bought:
            await _give_up(provider, number)
        number.status = "released"
        session.add(_audit(tenant_id, "phone_number.release", number.id, reason, e164))
        return number.bought


# ----- Numbers the app buys -----

HELD = ("buying", "active")
# ready: its owner may pick one. The rest say why not. plan_needed: no plan in force. no_minutes:
# the plan has no phone answering. not_paid: a plan the operator gave, or a payment that is late.
# full: the site's limit is reached. off: this site doesn't sell them; its operator connects them.
Standing = Literal[
    "ready", "buying", "connected", "plan_needed", "no_minutes", "not_paid", "full", "off"
]


@dataclass(frozen=True)
class Buying:
    provider: CallProvider
    limit: int = 0  # bought numbers the whole site may hold
    fallback_url: str | None = None  # what answers when the site is down
    sells_plans: bool = False


@dataclass(frozen=True)
class Offer:
    standing: Standing
    failed: bool  # the last one picked couldn't be bought
    pretend: bool


def _reference(number_id: UUID) -> str:
    """The name the number gets at the provider, by which we know it as ours."""
    return f"Bought by the app {number_id}"


async def _standing(session: AsyncSession, buying: Buying) -> Standing:
    held = await session.scalar(
        select(PhoneNumber.status)
        .where(PhoneNumber.status.in_(HELD))
        .order_by(PhoneNumber.status)  # an active one first
        .limit(1)
    )
    if held:
        return "connected" if held == "active" else "buying"
    if not (buying.limit and buying.sells_plans):
        return "off"
    found = await plans.current(session)
    standing = await plans.standing_of(session, found[1] if found else None)
    if found is None or standing not in plans.WORKING:
        return "plan_needed"
    if found[0].call_minutes == 0:
        return "no_minutes"
    if not plans.paying(found[1]) or standing != "ok":
        return "not_paid"
    if (await session.scalar(select(func.bought_numbers())) or 0) >= buying.limit:
        return "full"
    return "ready"


async def offer(access: Access, buying: Buying) -> Offer:
    latest = await access.session.scalar(
        select(PhoneNumber.status).order_by(PhoneNumber.created_at.desc()).limit(1)
    )
    standing = await _standing(access.session, buying)
    if standing == "full":
        log.warning("numbers_full")  # the operator is told, once a day
    return Offer(standing, latest == "failed", buying.provider.name == "mock")


REFUSALS: dict[Standing, str] = {
    "buying": "Your number is already being set up.",
    "connected": "Your business already has a number.",
    "plan_needed": "Choose a plan with call minutes first.",
    "no_minutes": "Your plan has no phone answering. Choose one with call minutes first.",
    "not_paid": "A number can be picked once a payment for your plan has gone through.",
    "full": "No more numbers can be added at the moment. Please try again later.",
    "off": "Numbers can't be picked here yet. The site's operator connects them.",
}


async def _may_buy(access: Access, buying: Buying) -> None:
    standing = await _standing(access.session, buying)
    if standing != "ready":
        raise AppError(409, f"number_{standing}", REFUSALS[standing])


def _unreachable() -> AppError:
    return AppError(
        503, "numbers_unavailable", "The phone service can't be reached. Try again shortly."
    )


async def search(access: Access, buying: Buying, area_code: str) -> list[AvailableNumber]:
    await _may_buy(access, buying)
    try:
        return await buying.provider.available_numbers(area_code=area_code)
    except Exception as error:
        log.error("number_search_failed", error_type=type(error).__name__)
        raise _unreachable() from error


async def pick(access: Access, buying: Buying, e164: str) -> None:
    """Holds the number for the business and queues the buying of it."""
    taken = AppError(409, "number_taken", "Someone has just taken that number. Choose another.")
    await _may_buy(access, buying)
    # Looked up again: only a US local number that is for sale now, whatever the browser sent.
    if not US_LOCAL.fullmatch(e164):
        raise taken
    try:
        found = await buying.provider.available_numbers(exact=e164)
    except Exception as error:
        log.error("number_search_failed", error_type=type(error).__name__)
        raise _unreachable() from error
    if e164 not in [n.e164 for n in found]:
        raise taken
    session = access.session
    # One at a time across the site, so that two together can't pass the limit.
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended("buy-number", 0)))
    )
    await _may_buy(access, buying)
    number = PhoneNumber(tenant_id=access.tenant_id, e164=e164, status="buying", bought=True)
    session.add(number)
    try:
        await session.flush()
    except IntegrityError as error:  # held for another business
        raise taken from error
    audit.record(access, "phone_number.buy", target=number.id, changes={"number_ending": e164[-4:]})
    await outbox.enqueue_number(session, access.tenant_id, number.id)


async def _give_up(provider: CallProvider | None, number: PhoneNumber) -> None:
    if provider is None:
        raise LookupError("the telephone service is not set up here")
    given = await provider.give_up_number(number.e164, reference=_reference(number.id))
    log.info("number_given_up", held=given)


async def carry_out(
    database: Database,
    buying: Buying | None,
    origin: str,
    tenant_id: UUID,
    number_id: UUID,
    *,
    last_try: bool,
) -> None:
    """Buys a number that was picked. Asking the provider again after a lost answer is safe."""
    if buying is None:
        raise LookupError("the telephone service is not set up in this worker")
    async with database.tenant_session(tenant_id) as session:
        number = await session.get(PhoneNumber, number_id)
        if number is None or number.status != "buying":
            return
        found = await plans.current(session)
        wanted = (
            found is not None
            and plans.paying(found[1])
            and await plans.standing_of(session, found[1]) in plans.WORKING
            and not await is_closed(session)
        )
        e164 = number.e164
    sid: str | None = None
    if wanted:
        try:
            sid = await buying.provider.buy_number(
                e164,
                reference=_reference(number_id),
                voice_url=origin + VOICE_PATH,
                fallback_url=buying.fallback_url,
            )
        except NumberUnavailable:
            log.info("number_unavailable")
        except NumberRefused as error:
            # About our account, such as its balance. The operator is told.
            log.error("number_refused", code=error.code)
        except Exception:
            if not last_try:
                raise
            await _fail(database, buying.provider, tenant_id, number_id)
            raise
    if sid is None:
        await _fail(database, buying.provider, tenant_id, number_id)
        return
    async with database.tenant_session(tenant_id) as session:
        number = await session.get(PhoneNumber, number_id, with_for_update=True)
        if number is not None and number.status == "active":
            return  # the same job, run twice at once: the other one got here first
        if number is None or number.status != "buying":  # released by the operator meanwhile
            await buying.provider.give_up_number(e164, reference=_reference(number_id))
            return
        number.status, number.provider_sid = "active", sid
    log.info("number_bought", tenant_id=str(tenant_id))


async def _fail(
    database: Database, provider: CallProvider, tenant_id: UUID, number_id: UUID
) -> None:
    """The owner may pick another. First, whatever an earlier try may have bought is given up: if
    that can't be done the number stays held, so that it is still counted and seen."""
    async with database.tenant_session(tenant_id) as session:
        number = await session.get(PhoneNumber, number_id, with_for_update=True)
        if number is None or number.status != "buying":
            return
        await _give_up(provider, number)
        number.status = "failed"


async def give_up_all(database: Database, provider: CallProvider | None, tenant_id: UUID) -> None:
    """Before a business is erased: the site would go on paying for a number nobody has."""
    async with database.tenant_session(tenant_id) as session:
        numbers = await session.scalars(
            select(PhoneNumber)
            .where(PhoneNumber.bought, PhoneNumber.status.in_(HELD))
            .with_for_update()
        )
        for number in numbers.all():
            await _give_up(provider, number)
            number.status = "released"
