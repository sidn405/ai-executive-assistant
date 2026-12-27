"""Calls the assistant makes to a business's customers.

Nobody is called unless every check in `_problem` passes: the plan, a number to call from, an
allowed reason that still stands, the customer's agreement, and how often they and everyone have
been called. The time must also be within the calling hours where the customer is. The checks run
when the owner approves and again at the moment of dialling, and the agreement once more when
someone answers.

Only an owner approves, one call at a time, and what they approve is what they saw: the page sends
back `seen`, a fingerprint of the number, the reason and the opening words.

A call is dialled at most once. The provider can't tell a repeat from a new call, so the row is
marked as dialled, and saved, before the provider is asked. If the answer is lost, the call is
never tried again by itself.

Names, numbers and reasons are never logged or audited.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.agents.instructions import outbound_opening, voicemail_words
from app.agents.purpose import CHECK_RULES, DESCRIPTION, TOOL, Check
from app.auth.tenancy import Access, OpensBusiness
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    CallProvider,
    CallRefused,
    LanguageModel,
    ModelError,
    ModelReply,
    ModelRequest,
    ToolDefinition,
)
from app.models import (
    Appointment,
    Assistant,
    BillingDocument,
    BusinessProfile,
    Call,
    Customer,
    CustomerContact,
    OutboundCall,
    OutboundRules,
    PhoneNumber,
    Tenant,
)
from app.services import audit, call_consents, outbox, plans, spending
from app.services.billing import number_text
from app.services.call_consents import ZONES
from app.services.calls import CLOSED_STATUSES, Business, CallerLine
from app.services.document_pdf import day, money, phone
from app.services.lookups import WEEKDAYS
from app.services.model_failures import FAILURES

log = structlog.get_logger()

Purpose = Literal["appointment", "invoice", "information", "other"]
Status = Literal[
    "waiting",
    "approved",
    "dialling",
    "answered",
    "done",
    "missed",
    "failed",
    "stopped",
    "cancelled",
]
ANSWER_PATH = "/api/v1/webhooks/twilio/outbound"
STATUS_PATH = "/api/v1/webhooks/twilio/outbound-status"
WAITING_MOST = 100
SHOWN = 100
# For one number, whatever the reason. Fewer than debt collection rules allow.
BETWEEN_CALLS = timedelta(hours=20)
WEEK_MOST = 3
# An approval is for now or the next time calls are allowed, not for ever.
APPROVAL_LASTS = timedelta(days=5)
# With no word from the provider by then, nobody knows how a call went.
UNHEARD_AFTER = timedelta(minutes=30)
TOOLS = [ToolDefinition(TOOL, DESCRIPTION, Check.model_json_schema())]

PROBLEMS = {
    "off": "Calls to customers aren't switched on for this site yet.",
    "plan": "Calls to customers come with the Premier plan.",
    "minutes": "Your plan isn't active, or your call minutes and extra minutes are used up.",
    "no_line": "Your assistant needs a phone number of its own first.",
    "closed": "This business can't make calls right now.",
    "no_consent": "There is no record that they agreed to calls from the assistant.",
    "opted_out": "They asked for no more calls.",
    "number_moved": "This number no longer belongs to this customer.",
    "no_name": "Add the customer's name first, so the assistant can ask for them.",
    "not_us": "The assistant can call only US phone numbers.",
    "own_number": "That is one of your assistant's own numbers.",
    "invoice_settled": "This invoice has been paid or voided.",
    "appointment_gone": "This appointment has passed or was cancelled.",
    "called_recently": "They were called in the last day. Try again tomorrow.",
    "called_enough": f"They were called {WEEK_MOST} times in the last 7 days.",
    "day_full": "You have reached your limit of calls for one day.",
    "expired": "It was approved too long ago. Prepare it again if it is still needed.",
}
# How a call that was dialled ended, when nobody talked to the assistant.
ENDINGS = {
    "voicemail": "A voicemail answered. It heard who called and your number, but not why.",
    "busy": "The line was busy.",
    "no_answer": "Nobody answered.",
    "unreachable": "The number couldn't be reached.",
    "refused": "The phone company refused the call.",
}
REFUSED = {
    "selling": (
        "This looks like selling or advertising. The assistant never calls customers for that."
    ),
    "harmful": "The assistant can't make this call. Say plainly and politely what you need.",
    "unclear": "Say a little more about what the call is for.",
}


@dataclass(frozen=True)
class Described:
    call: OutboundCall
    customer_name: str | None
    about: str | None  # the invoice or appointment, from the records
    opening: str | None  # while it waits: the assistant's first words
    seen: str | None  # while it waits: what approving it must send back
    problem: str | None  # while it waits: why it can't be made
    timezone: str | None
    unheard: bool  # given to the provider, which never said how it went


@dataclass(frozen=True)
class Subject:
    """An appointment or invoice that a call can be about."""

    kind: Literal["appointment", "invoice"]
    id: UUID
    text: str


# When calls may be made


async def rules(access: Access) -> OutboundRules:
    """The owner's, or the defaults until they choose."""
    found = await access.session.scalar(select(OutboundRules))
    return found or OutboundRules(
        starts_at=time(9), ends_at=time(18), weekends=False, daily_most=10
    )


async def set_rules(
    access: Access, *, starts_at: time, ends_at: time, weekends: bool, daily_most: int
) -> OutboundRules:
    values = {
        "starts_at": starts_at,
        "ends_at": ends_at,
        "weekends": weekends,
        "daily_most": daily_most,
    }
    await access.session.execute(
        insert(OutboundRules)
        .values(tenant_id=access.tenant_id, **values)
        .on_conflict_do_update(index_elements=["tenant_id"], set_=values)
    )
    audit.record(
        access,
        "outbound_rules.update",
        changes={k: str(v) if isinstance(v, time) else v for k, v in values.items()},
    )
    return await rules(access)


def next_time(allowed: OutboundRules, timezone: str, now: datetime) -> datetime:
    """`now` if calls are allowed at this moment where the customer is, or else the next time
    they are."""
    zone = ZoneInfo(timezone)
    local = now.astimezone(zone)
    for ahead in range(8):
        on = local.date() + timedelta(days=ahead)
        if on.weekday() >= 5 and not allowed.weekends:
            continue
        opens = datetime.combine(on, allowed.starts_at, zone)
        closes = datetime.combine(on, allowed.ends_at, zone)
        if local < closes:
            return now if local >= opens else opens.astimezone(UTC)
    raise ValueError("no calling hours")  # there is a weekday in any 8 days


# Preparing a call


async def check_objective(
    business: OpensBusiness, model: LanguageModel, limits: spending.Limits, objective: str
) -> None:
    """Claude reads what was typed, and selling is refused. If it can't be checked, it isn't
    accepted."""
    request = ModelRequest(
        CHECK_RULES,
        "",
        TOOLS,
        [
            {
                "role": "user",
                "content": [{"type": "text", "text": f"<reason>\n{objective}\n</reason>"}],
            }
        ],
    )
    async with business.open("admin") as access:
        hold = await spending.reserve(access, model.most_it_can_cost(request), limits)

    async def settle(reply: ModelReply | None) -> None:
        async with business.open("admin") as access:
            await spending.settle(
                access,
                hold,
                reply.charges if reply else [],
                provider=model.provider,
                source=None,
                kind="outbound_call",
            )

    reply: ModelReply | None = None
    try:
        async for event in model.stream(request):
            if isinstance(event, ModelReply):
                reply = event
        if reply is None:
            raise ModelError("unavailable", may_have_cost=True)
        await settle(reply)
        uses = [b for b in reply.content if b["type"] == "tool_use" and b["name"] == TOOL]
        if reply.stop == "refusal" or len(uses) != 1:
            raise ModelError("unavailable", may_have_cost=True)
        verdict = Check.model_validate(uses[0]["input"]).verdict
    except ModelError as error:
        if not error.may_have_cost:
            await settle(None)
        log.warning("outbound_check_failed", code=error.failure)
        raise AppError(502, f"assistant_{error.failure}", FAILURES[error.failure]) from error
    except ValidationError as error:
        log.warning("outbound_check_failed", code="unusable")
        raise AppError(502, "assistant_unavailable", FAILURES["unavailable"]) from error
    log.info("outbound_objective_checked", verdict=verdict)
    if verdict != "service":
        raise AppError(422, f"objective_{verdict}", REFUSED[verdict])


async def subjects(access: Access, customer_id: UUID) -> list[Subject]:
    """What a call to this customer can be about: coming appointments and unpaid invoices."""
    profile = await _profile(access)
    coming = await access.session.scalars(
        select(Appointment)
        .where(
            Appointment.customer_id == customer_id,
            Appointment.status.in_(("pending", "confirmed")),
            Appointment.starts_at > func.now(),
        )
        .order_by(Appointment.starts_at)
        .limit(20)
    )
    unpaid = await access.session.scalars(
        select(BillingDocument)
        .where(
            BillingDocument.customer_id == customer_id,
            BillingDocument.kind == "invoice",
            BillingDocument.status == "issued",
        )
        .order_by(BillingDocument.due_on, BillingDocument.number)
        .limit(20)
    )
    return [
        *(Subject("appointment", a.id, _appointment(a, profile)) for a in coming),
        *(Subject("invoice", d.id, _invoice(d)) for d in unpaid),
    ]


async def prepare(
    access: Access,
    *,
    customer_id: UUID,
    number: str,
    purpose: Purpose,
    objective: str | None,
    appointment_id: UUID | None,
    document_id: UUID | None,
    calls_on: bool,
    plans_on: bool,
) -> UUID:
    """A call for the owner to approve. `objective` must have passed `check_objective`."""
    if purpose == "invoice" and document_id is None:
        raise AppError(422, "invoice_needed", "Choose the invoice the call is about.")
    if purpose == "appointment" and appointment_id is None and objective is None:
        raise AppError(
            422, "objective_needed", "Choose the appointment, or say what the call is for."
        )
    if purpose in ("information", "other") and objective is None:
        raise AppError(422, "objective_needed", "Say what the assistant should ask or tell them.")
    waiting = await access.session.scalar(
        select(func.count(OutboundCall.id)).where(OutboundCall.status == "waiting")
    )
    if (waiting or 0) >= WAITING_MOST:
        raise AppError(409, "too_many", "Too many calls are waiting. Decide some of them first.")
    if await access.session.scalar(
        select(OutboundCall.id).where(
            OutboundCall.number == number, OutboundCall.status.in_(("waiting", "approved"))
        )
    ):
        raise AppError(409, "already_waiting", "A call to this number is already waiting.")
    call = OutboundCall(
        tenant_id=access.tenant_id,
        customer_id=customer_id,
        number=number,
        purpose=purpose,
        objective=objective,
        objective_checked_at=func.now() if objective else None,
        appointment_id=appointment_id if purpose == "appointment" else None,
        document_id=document_id if purpose == "invoice" else None,
        status="waiting",
        created_by=access.user_id,
    )
    problem = await _problem(access, call, calls_on=calls_on, plans_on=plans_on, frequency=False)
    if problem:
        raise refused(problem)
    access.session.add(call)
    await access.session.flush()
    audit.record(access, "outbound_call.create", target=call.id, changes={"purpose": purpose})
    return call.id


def refused(problem: str) -> AppError:
    return AppError(402 if problem == "plan" else 409, f"call_{problem}", PROBLEMS[problem])


async def _problem(
    access: Access, call: OutboundCall, *, calls_on: bool, plans_on: bool, frequency: bool = True
) -> str | None:
    """Why this call may not be made, or None. Everything but the time of day."""
    session = access.session
    if not calls_on:
        return "off"
    if call.purpose not in ("appointment", "invoice", "information", "other"):
        return "closed"
    if not (await plans.includes(session, "outbound_calls", plans_on=plans_on)).allowed:
        return "plan"
    status = await session.scalar(select(Tenant.status).where(Tenant.id == access.tenant_id))
    if status is None or status in CLOSED_STATUSES:
        return "closed"
    if not await plans.takes_calls(session):
        return "minutes"
    lines = await _lines(access)
    if not lines:
        return "no_line"
    if call.number in lines:
        return "own_number"
    if not call_consents.in_us(call.number):
        return "not_us"
    consent = await call_consents.find(access, call.number)
    if consent is None or consent.status != "agreed" or consent.timezone not in ZONES:
        gone = consent is not None and consent.ended_by == "customer"
        return "opted_out" if gone else "no_consent"
    customer = await session.get(Customer, call.customer_id)
    owns = await session.scalar(
        select(CustomerContact.id).where(
            CustomerContact.customer_id == call.customer_id,
            CustomerContact.kind == "phone",
            CustomerContact.value == call.number,
        )
    )
    if customer is None or owns is None:
        return "number_moved"
    if not customer.display_name:
        return "no_name"
    if call.document_id and not await session.scalar(
        select(BillingDocument.id).where(
            BillingDocument.id == call.document_id,
            BillingDocument.customer_id == call.customer_id,
            BillingDocument.kind == "invoice",
            BillingDocument.status == "issued",
        )
    ):
        return "invoice_settled"
    if call.appointment_id and not await session.scalar(
        select(Appointment.id).where(
            Appointment.id == call.appointment_id,
            Appointment.customer_id == call.customer_id,
            Appointment.status.in_(("pending", "confirmed")),
            Appointment.starts_at > func.now(),
        )
    ):
        return "appointment_gone"
    return await _too_often(access, call.number) if frequency else None


async def _too_often(access: Access, number: str) -> str | None:
    dialled = OutboundCall.dialled_at
    last_day, last_week, everyone = (
        await access.session.execute(
            select(
                func.count().filter(
                    OutboundCall.number == number, dialled > func.now() - BETWEEN_CALLS
                ),
                func.count().filter(OutboundCall.number == number),
                func.count().filter(dialled > func.now() - timedelta(days=1)),
            ).where(dialled > func.now() - timedelta(days=7))
        )
    ).one()
    if last_day:
        return "called_recently"
    if last_week >= WEEK_MOST:
        return "called_enough"
    return "day_full" if everyone >= (await rules(access)).daily_most else None


async def _lines(access: Access) -> Sequence[str]:
    found = await access.session.scalars(
        select(PhoneNumber.e164)
        .where(PhoneNumber.status == "active")
        .order_by(PhoneNumber.created_at, PhoneNumber.id)
    )
    return found.all()


async def line(access: Access) -> str | None:
    """The number calls are made from, which customers see and can call back."""
    return next(iter(await _lines(access)), None)


# What waits, and the owner's decision


async def listed(access: Access, *, calls_on: bool, plans_on: bool) -> list[Described]:
    """Those still to be made first, then the latest others."""
    to_come = OutboundCall.status.in_(("waiting", "approved"))
    query = select(OutboundCall).order_by(OutboundCall.created_at.desc(), OutboundCall.id.desc())
    found = [
        *await access.session.scalars(query.where(to_come)),
        *await access.session.scalars(query.where(~to_come).limit(SHOWN)),
    ]
    return [await _described(access, c, calls_on=calls_on, plans_on=plans_on) for c in found]


async def get(access: Access, call_id: UUID, *, calls_on: bool, plans_on: bool) -> Described:
    return await _described(
        access, await _locked(access, call_id), calls_on=calls_on, plans_on=plans_on
    )


async def _locked(access: Access, call_id: UUID) -> OutboundCall:
    found = await access.session.scalar(
        select(OutboundCall)
        .where(OutboundCall.id == call_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such call.")
    return found


async def _described(
    access: Access, call: OutboundCall, *, calls_on: bool, plans_on: bool
) -> Described:
    customer = await access.session.get(Customer, call.customer_id)
    name = customer.display_name if customer else None
    about = await _about(access, call)
    consent = await call_consents.find(access, call.number)
    zone = consent.timezone if consent else None
    unheard = (
        call.status in ("dialling", "answered")
        and call.dialled_at is not None
        and call.dialled_at < datetime.now(UTC) - UNHEARD_AFTER
    )
    if call.status != "waiting":
        return Described(call, name, about, None, None, None, zone, unheard)
    problem = await _problem(access, call, calls_on=calls_on, plans_on=plans_on)
    opening = await _opening(access, name or "")
    everything = json.dumps(
        [call.number, name, call.purpose, call.objective, about, opening, zone], default=str
    )
    seen = hashlib.sha256(everything.encode()).hexdigest()
    return Described(call, name, about, opening, seen, problem, zone, unheard)


async def _profile(access: Access) -> BusinessProfile:
    return (await access.session.scalars(select(BusinessProfile))).one()


async def _assistant(access: Access) -> Assistant:
    return (await access.session.scalars(select(Assistant))).one()


async def _opening(access: Access, customer_name: str) -> str:
    return outbound_opening(await _assistant(access), await _profile(access), customer_name)


def _appointment(appointment: Appointment, profile: BusinessProfile) -> str:
    local = appointment.starts_at.astimezone(ZoneInfo(profile.timezone))
    title = " ".join(appointment.title.split())
    held = "" if appointment.status == "confirmed" else ", not confirmed yet"
    return f"{title}, {WEEKDAYS[local.weekday()]} {local:%B %-d, %-I:%M %p}{held}"


def _invoice(document: BillingDocument) -> str:
    amount = money(document.total_cents, document.currency)
    due = f", due {day(document.due_on)}" if document.due_on else ""
    return f"Invoice {number_text(document)}, {amount}{due}"


async def _about(access: Access, call: OutboundCall) -> str | None:
    if call.document_id:
        document = await access.session.get(BillingDocument, call.document_id)
        return _invoice(document) if document else None
    if call.appointment_id:
        appointment = await access.session.get(Appointment, call.appointment_id)
        return _appointment(appointment, await _profile(access)) if appointment else None
    return None


async def approve(
    access: Access, call_id: UUID, seen: str, *, calls_on: bool, plans_on: bool
) -> None:
    """The owner's yes to this one call: now, or when the customer's calling hours next open."""
    found = await get(access, call_id, calls_on=calls_on, plans_on=plans_on)
    call = found.call
    if call.status != "waiting":
        raise AppError(409, "already_decided", "This call was already approved or cancelled.")
    if found.seen != seen:
        raise AppError(
            409, "call_changed", "This call changed since you opened it. Check it and try again."
        )
    if found.problem:
        raise refused(found.problem)
    assert found.timezone is not None  # noqa: S101 - no agreement is a problem
    due_at = next_time(await rules(access), found.timezone, datetime.now(UTC))
    call.status, call.due_at = "approved", due_at
    call.approved_by, call.approved_at = access.user_id, func.now()
    await outbox.enqueue_outbound_call(access.session, access.tenant_id, call_id, due_at)
    audit.record(access, "outbound_call.approve", target=call_id, changes={"purpose": call.purpose})
    await access.session.flush()


async def cancel(access: Access, call_id: UUID) -> None:
    call = await _locked(access, call_id)
    if call.status not in ("waiting", "approved"):
        raise AppError(409, "already_decided", "This call was already made or cancelled.")
    call.status = "cancelled"
    audit.record(access, "outbound_call.cancel", target=call_id)


# Making it


async def dial(
    database: Database,
    provider: CallProvider | None,
    origin: str,
    tenant_id: UUID,
    call_id: UUID,
    *,
    plans_on: bool,
    now: datetime | None = None,
) -> None:
    """The background job. Every check again, then at most one attempt, whatever happens."""
    now = now or datetime.now(UTC)
    business = CallerLine(database, tenant_id)
    async with business.open("member") as access:
        # One at a time for each business, so two at once can't both be the day's last.
        await access.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"dial:{tenant_id}", 0)))
        )
        call = await _locked(access, call_id)
        if call.status != "approved" or call.due_at is None or call.due_at > now:
            return  # cancelled, moved to another time, or already dialled
        problem = await _problem(access, call, calls_on=provider is not None, plans_on=plans_on)
        if call.approved_at is None or call.approved_at < now - APPROVAL_LASTS:
            problem = problem or "expired"
        if problem or provider is None:
            call.status, call.reason = "stopped", problem or "off"
            log.info("outbound_call_stopped", reason=call.reason)
            return
        consent = await call_consents.find(access, call.number)
        assert consent is not None and consent.timezone is not None  # noqa: S101 - checked above
        allowed_at = next_time(await rules(access), consent.timezone, now)
        if allowed_at > now:  # the job ran late, or the hours changed
            call.due_at = allowed_at
            await outbox.enqueue_outbound_call(access.session, tenant_id, call_id, allowed_at)
            log.info("outbound_call_moved")
            return
        own = await line(access)
        assert own is not None  # noqa: S101 - checked above
        number = call.number
        call.status, call.dialled_at = "dialling", func.now()
        audit.record(access, "outbound_call.dial", target=call_id, actor_type="system")
    # Saved. From here on nothing may lead to a second attempt.
    try:
        provider_id = await provider.place_call(
            to=number,
            line=own,
            answer_url=f"{origin}{ANSWER_PATH}/{call_id}",
            status_url=f"{origin}{STATUS_PATH}/{call_id}",
        )
    except CallRefused:
        log.warning("outbound_call_refused")
        await _finish(business, call_id, "failed", "refused")
        return
    except Exception as error:
        # It may be ringing all the same: the provider's own requests will say.
        log.warning("outbound_call_unclear", error_type=type(error).__name__)
        return
    async with business.open("member") as access:
        await access.session.execute(
            update(OutboundCall)
            .where(OutboundCall.id == call_id, OutboundCall.provider_call_id.is_(None))
            .values(provider_call_id=provider_id)
        )
    log.info("outbound_call_placed", provider=provider.name)


async def _finish(business: CallerLine, call_id: UUID, status: Status, reason: str | None) -> None:
    async with business.open("member") as access:
        await access.session.execute(
            update(OutboundCall)
            .where(OutboundCall.id == call_id, OutboundCall.status.in_(("dialling", "answered")))
            .values(status=status, reason=reason)
        )


@dataclass(frozen=True)
class Answered:
    greeting: str | None = None  # opens the live conversation
    voicemail: str | None = None  # said to a machine


async def answered(
    database: Database,
    business: Business,
    call_id: UUID,
    *,
    own: str,
    provider_call_id: str,
    number: str,
    by: str,
) -> Answered | None:
    """The provider says that someone, or a machine, picked up. None: hang up at once. A repeat
    of the same request gets the same reply."""
    async with CallerLine(database, business.tenant_id).open("member") as access:
        session = access.session
        call = await session.scalar(
            select(OutboundCall).where(OutboundCall.id == call_id).with_for_update()
        )
        if (
            call is None
            or call.number != number
            or not (
                call.status in ("dialling", "answered")
                or (call.status == "missed" and call.reason == "voicemail")
            )
            or call.provider_call_id not in (None, "CA-MOCK", provider_call_id)
        ):
            log.warning("outbound_call_unknown")
            return None
        call.provider_call_id = provider_call_id
        consent = await call_consents.find(access, number)
        if consent is None or consent.status != "agreed":
            call.status, call.reason = "stopped", "opted_out"
            return None
        assistant, profile = await _assistant(access), await _profile(access)
        if by.startswith("machine") or by == "fax":
            call.status, call.reason = "missed", "voicemail"
            words = voicemail_words(assistant, profile, own) if by != "fax" else None
            return Answered(voicemail=words) if words else None
        customer = await session.get(Customer, call.customer_id)
        await session.execute(
            insert(Call)
            .values(
                tenant_id=access.tenant_id,
                phone_number_id=business.phone_number_id,
                customer_id=call.customer_id,
                provider_call_id=provider_call_id,
                direction="outbound",
                from_number=number,
                transcript_expires_at=func.now()
                + func.make_interval(0, 0, 0, 0, 24 * business.transcript_days),
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "provider_call_id"])
        )
        call.call_id = await session.scalar(
            select(Call.id).where(Call.provider_call_id == provider_call_id)
        )
        call.status = "answered"
        name = (customer.display_name if customer else None) or ""
        return Answered(greeting=outbound_opening(assistant, profile, name))


ENDED: dict[str, tuple[Status, str | None]] = {
    "busy": ("missed", "busy"),
    "no-answer": ("missed", "no_answer"),
    "canceled": ("missed", "no_answer"),
    "failed": ("failed", "unreachable"),
}


async def ended(database: Database, tenant_id: UUID, call_id: UUID, status: str) -> None:
    """How the provider says it ended. One marked as voicemail stays so."""
    business = CallerLine(database, tenant_id)
    if status == "completed":
        async with business.open("member") as access:
            state = await access.session.scalar(
                select(OutboundCall.status).where(OutboundCall.id == call_id)
            )
        # Completed with nobody ever put through: they hung up while it was being answered.
        found: tuple[Status, str | None]
        found = ("missed", "no_answer") if state == "dialling" else ("done", None)
    elif status in ENDED:
        found = ENDED[status]
    else:
        return
    await _finish(business, call_id, *found)
    log.info("outbound_call_ended", status=status)


# What the assistant knows during the call


async def on_conversation(access: Access, conversation_id: UUID | None) -> OutboundCall | None:
    if conversation_id is None:
        return None
    found: OutboundCall | None = await access.session.scalar(
        select(OutboundCall)
        .join(Call, Call.id == OutboundCall.call_id)
        .where(Call.conversation_id == conversation_id)
    )
    return found


async def details(
    access: Access, conversation_id: UUID | None, *, speaking_with_customer: bool
) -> dict[str, Any]:
    """For the assistant: who it called and, once it is them, the facts from the records. A debt or
    an appointment is nobody else's business."""
    call = await on_conversation(access, conversation_id)
    if call is None:
        return {"note": "Nothing is on record about this call. Apologise and end it politely."}
    customer = await access.session.get(Customer, call.customer_id)
    facts: dict[str, Any] = {"customer": customer.display_name if customer else None}
    if not speaking_with_customer:
        facts["note"] = (
            "Ask whether you are speaking with this customer. Tell anyone else nothing about the "
            "reason: ask only that the customer calls the business back."
        )
        return facts
    own = await line(access)
    facts["number_to_call_back"] = phone(own) if own else None
    if call.document_id:
        document = await access.session.get(BillingDocument, call.document_id)
        if document is None or document.status != "issued":
            facts["note"] = "The invoice has been settled. Apologise for the call and end it."
        else:
            facts["invoice"] = _invoice(document)
    if call.appointment_id:
        appointment = await access.session.get(Appointment, call.appointment_id)
        if appointment is None or appointment.status not in ("pending", "confirmed"):
            facts["note"] = "The appointment is no longer on the calendar. Say the owner will call."
        else:
            facts["appointment"] = _appointment(appointment, await _profile(access))
    return facts
