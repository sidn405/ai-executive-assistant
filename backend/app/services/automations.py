"""Automations: when something happens, or on a schedule, add a task, email a customer or prepare
a document. An owner sets each one up; the assistant has no part in them.

An event is saved as one run per automation, in the same transaction as the change that caused it
(`app.services.automation_events`). Each run is one job, and does all its work in one transaction:
it locks the run, acts only while it is waiting, and marks it finished along with what it made. So
a repeated event or job makes nothing twice. A run set off by another automation counts one deeper,
and past the limit it is kept as stopped.

What a run may do is narrow. A document is always a draft at today's stored prices. An email holds
the owner's own words, with values filled in from stored records; it waits as a draft unless the
owner chose to let it go by itself, and then it counts towards the same hourly limit as the
appointment emails. A run whose reason has gone (the quote was answered, the invoice paid) does
nothing and says so.
"""

import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from pydantic import BaseModel
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.models import (
    Appointment,
    Automation,
    AutomationRun,
    BillingDocument,
    BusinessProfile,
    Call,
    Customer,
    EmailMessage,
    IndustryTemplate,
    Lead,
    Service,
    Task,
)
from app.services import audit, automation_events, billing, card_payments, customer_emails, plans
from app.services import tasks as task_service
from app.services.automation_events import Trigger, finish_key
from app.services.calls import CallerLine
from app.services.document_pdf import money
from app.services.pricing import SIZED

log = structlog.get_logger()

Action = Literal["add_task", "email_customer", "prepare_document"]
Every = Literal["day", "week", "month"]
RunStatus = Literal["waiting", "done", "skipped", "failed", "stopped"]
MOST = 20  # automations a business may have
RUNS_PER_DAY = 200  # more is a mistake, whatever set them off
RUNS_SHOWN = 100

# What an email or a task may mention, besides the customer and the business.
ALWAYS = ("customer_name", "business_name", "business_phone")
DOCUMENT = ("number", "total")
MENTIONS: dict[Trigger, tuple[str, ...]] = {
    "customer_added": ALWAYS,
    "lead_added": ALWAYS,
    "lead_won": ALWAYS,
    "appointment_finished": (*ALWAYS, "service", "appointment_date"),
    "quote_unanswered": (*ALWAYS, *DOCUMENT, "valid_until"),
    "quote_accepted": (*ALWAYS, *DOCUMENT),
    "invoice_unpaid": (*ALWAYS, *DOCUMENT, "due_date", "payment_link"),
    "invoice_paid": (*ALWAYS, *DOCUMENT),
    "caller_message": ALWAYS,
    "task_added": ALWAYS,
    "task_done": ALWAYS,
    "schedule": ALWAYS,
}
MENTION = re.compile(r"\{([^{}\n]*)\}")


# What each action needs. The API checks these on the way in, and they are read back from here.


class AddTask(BaseModel):
    title: str
    notes: str | None = None
    due_in_days: int | None = None
    remind: bool = False


class EmailCustomer(BaseModel):
    subject: str
    body: str
    mode: Literal["draft", "send"] = "draft"


class Line(BaseModel):
    service_id: UUID
    quantity: Decimal


class PrepareDocument(BaseModel):
    kind: Literal["quote", "invoice"]
    copy_quote: bool = False
    lines: list[Line] = []
    notes: str | None = None


Work = AddTask | EmailCustomer | PrepareDocument
ACTIONS: dict[Action, type[Work]] = {
    "add_task": AddTask,
    "email_customer": EmailCustomer,
    "prepare_document": PrepareDocument,
}


@dataclass(frozen=True)
class Schedule:
    every: Every
    at_time: time
    weekday: int | None = None
    month_day: int | None = None


@dataclass(frozen=True)
class Wanted:
    """An automation as the owner filled it in."""

    name: str
    enabled: bool
    trigger: Trigger
    wait_hours: int
    schedule: Schedule | None
    customer_id: UUID | None
    action: Action
    work: Work


@dataclass(frozen=True)
class AutomationRow:
    automation: Automation
    customer_name: str | None

    @property
    def work(self) -> Work:
        return ACTIONS[self.automation.action].model_validate(self.automation.settings)  # type: ignore[index]


@dataclass(frozen=True)
class RunRow:
    run: AutomationRun
    name: str
    action: str
    customer_name: str | None


# When a schedule comes round


def next_time(schedule: Schedule, zone: ZoneInfo, after: datetime) -> datetime:
    """The first time later than `after`. A day a month doesn't have is its last day instead."""
    day = after.astimezone(zone).date()
    while True:
        if _falls_on(schedule, day):
            at = datetime.combine(day, schedule.at_time, zone).astimezone(UTC)
            if at > after:
                return at
        day += timedelta(days=1)


def _falls_on(schedule: Schedule, day: date) -> bool:
    if schedule.every == "week":
        return day.weekday() == schedule.weekday
    if schedule.every == "month":
        return day.day == min(schedule.month_day or 1, monthrange(day.year, day.month)[1])
    return True


def _schedule(automation: Automation) -> Schedule | None:
    if automation.every is None or automation.at_time is None:
        return None
    return Schedule(
        automation.every,  # type: ignore[arg-type]
        automation.at_time,
        automation.weekday,
        automation.month_day,
    )


async def _zone(access: Access) -> ZoneInfo:
    return ZoneInfo(await access.session.scalar(select(BusinessProfile.timezone)) or "UTC")


async def _set_next(access: Access, automation: Automation, after: datetime) -> None:
    schedule = _schedule(automation)
    automation.next_run_at = (
        next_time(schedule, await _zone(access), after) if schedule and automation.enabled else None
    )


async def time_zone_changed(access: Access) -> None:
    """Nine o'clock is now another moment."""
    await access.session.flush()
    found = await access.session.scalars(
        select(Automation).where(Automation.next_run_at.is_not(None)).with_for_update()
    )
    for automation in found.all():
        await _set_next(access, automation, datetime.now(UTC))


# Set up by the owner


@dataclass(frozen=True)
class Included:
    allowed: bool
    plans: list[str]  # names of the plans that include automations


async def included(access: Access, *, plans_on: bool) -> Included:
    """Only while a plan that has them is in force. While nobody can buy a plan, none is asked
    for."""
    if not plans_on:
        return Included(True, [])
    session = access.session
    names = [p.name for p in await plans.every_plan(session) if p.automations]
    found = await plans.current(session)
    allowed = bool(
        found
        and found[0].automations
        and await plans.standing_of(session, found[1]) in plans.WORKING
    )
    return Included(allowed, names)


async def _check_plan(access: Access, *, plans_on: bool) -> None:
    has = await included(access, plans_on=plans_on)
    if not has.allowed:
        raise AppError(
            402,
            "plan_no_automations",
            f"Automations come with {plans.named(has.plans)}.",
        )


async def list_automations(access: Access) -> list[AutomationRow]:
    rows = await access.session.execute(_query().order_by(Automation.created_at, Automation.id))
    return [AutomationRow(*row) for row in rows.all()]


async def suggestions(access: Access) -> list[dict[str, Any]]:
    """What the business's industry template suggests. None exists until the owner adds it."""
    content = await access.session.scalar(
        select(IndustryTemplate.content).join(
            BusinessProfile, BusinessProfile.industry_key == IndustryTemplate.key
        )
    )
    return (content or {}).get("automations", [])  # type: ignore[no-any-return]


async def get_automation(access: Access, automation_id: UUID) -> AutomationRow:
    row = (await access.session.execute(_query().where(Automation.id == automation_id))).first()
    if row is None:
        raise _missing()
    return AutomationRow(*row)


def _missing() -> AppError:
    return AppError(404, "not_found", "There is no such automation.")


def _query() -> Any:
    return select(Automation, Customer.display_name).outerjoin(
        Customer, Customer.id == Automation.customer_id
    )


async def create(access: Access, wanted: Wanted, *, plans_on: bool) -> UUID:
    await _check_plan(access, plans_on=plans_on)
    if (await access.session.scalar(select(func.count(Automation.id))) or 0) >= MOST:
        raise AppError(409, "too_many", f"You can have up to {MOST} automations. Delete one first.")
    await _check(access, wanted)
    automation = Automation(
        tenant_id=access.tenant_id, trigger=wanted.trigger, created_by=access.user_id
    )
    await _fill(access, automation, wanted)
    access.session.add(automation)
    await access.session.flush()
    _record(access, "automation.create", automation)
    return automation.id


async def update(access: Access, automation_id: UUID, wanted: Wanted, *, plans_on: bool) -> None:
    """Replaces all of it but what sets it off. Runs already waiting keep their time, and use the
    new wording. Turning one off is allowed on any plan."""
    automation = await _locked(access, automation_id)
    if wanted.trigger != automation.trigger:
        raise AppError(
            422, "trigger_fixed", "What sets off an automation can't change. Add another instead."
        )
    if wanted.enabled:
        await _check_plan(access, plans_on=plans_on)
        await _check(access, wanted)
    await _fill(access, automation, wanted)
    await access.session.flush()
    _record(access, "automation.update", automation)


async def delete(access: Access, automation_id: UUID) -> None:
    """Its runs go with it, waiting ones too. What it made stays."""
    automation = await _locked(access, automation_id)
    _record(access, "automation.delete", automation)
    await access.session.delete(automation)


async def _locked(access: Access, automation_id: UUID) -> Automation:
    found = await access.session.scalar(
        select(Automation).where(Automation.id == automation_id).with_for_update()
    )
    if found is None:
        raise _missing()
    return found


async def _fill(access: Access, automation: Automation, wanted: Wanted) -> None:
    schedule = wanted.schedule
    automation.name, automation.enabled = wanted.name, wanted.enabled
    automation.wait_hours = wanted.wait_hours
    automation.every = schedule.every if schedule else None
    automation.at_time = schedule.at_time if schedule else None
    automation.weekday = schedule.weekday if schedule else None
    automation.month_day = schedule.month_day if schedule else None
    automation.customer_id = wanted.customer_id
    automation.action = wanted.action
    automation.settings = wanted.work.model_dump(mode="json")
    automation.updated_by = access.user_id
    await _set_next(access, automation, datetime.now(UTC))


def _record(access: Access, action: str, automation: Automation) -> None:
    changes: dict[str, Any] = {
        "trigger": automation.trigger,
        "action": automation.action,
        "enabled": automation.enabled,
    }
    if automation.action == "email_customer":
        changes["mode"] = automation.settings["mode"]  # whether it may send without being asked
    audit.record(access, action, target=automation.id, changes=changes)


async def _check(access: Access, wanted: Wanted) -> None:
    """What can't work is refused now, not found out at the first run."""
    scheduled = wanted.trigger == "schedule"
    if scheduled != (wanted.schedule is not None):
        raise AppError(422, "schedule", "Say when it should run.")
    if scheduled and wanted.wait_hours:
        raise AppError(422, "schedule", "A scheduled automation runs at its time, with no wait.")
    if wanted.trigger == "invoice_unpaid" and wanted.wait_hours % 24:
        raise AppError(422, "wait_days", "Count the time after the due date in whole days.")
    if not scheduled and wanted.customer_id:
        raise AppError(422, "customer", "The customer comes from what happened.")
    work = wanted.work
    if scheduled and not isinstance(work, AddTask) and wanted.customer_id is None:
        raise AppError(422, "customer_needed", "Choose the customer it is for.")
    if wanted.customer_id:
        await customer_emails.live_customer(access, wanted.customer_id)
    if isinstance(work, PrepareDocument):
        await _check_document(access, wanted.trigger, work)
        return
    texts = [work.title, work.notes] if isinstance(work, AddTask) else [work.subject, work.body]
    known = MENTIONS[wanted.trigger]
    for text in texts:
        for name in MENTION.findall(text or ""):
            if name not in known:
                raise AppError(
                    422,
                    "unknown_mention",
                    f"{{{name[:40]}}} can't be filled in here. You can use "
                    f"{', '.join(f'{{{k}}}' for k in known)}.",
                )


async def _check_document(access: Access, trigger: Trigger, work: PrepareDocument) -> None:
    if work.copy_quote:
        if trigger != "quote_accepted" or work.kind != "invoice" or work.lines:
            raise AppError(
                422, "copy_quote", "Only an invoice for an accepted quote can copy the quote."
            )
        return
    if not work.lines:
        raise AppError(422, "lines_needed", "Choose at least one service.")
    await _check_services(access, work.lines)


async def _check_services(access: Access, lines: Sequence[Line]) -> None:
    found = {
        s.id: s
        for s in await access.session.scalars(
            select(Service).where(Service.id.in_({line.service_id for line in lines}))
        )
    }
    for line in lines:
        service = found.get(line.service_id)
        if service is None or not service.active:
            raise AppError(422, "service_gone", "A service it uses is no longer offered.")
        if service.price_minor is None or service.price_type in SIZED:
            raise AppError(
                422,
                "price_needed",
                f"{service.name} has no single stored price, so it can't be filled in for you.",
            )


# Runs


async def list_runs(access: Access, automation_id: UUID | None = None) -> list[RunRow]:
    """Newest first."""
    query = (
        select(AutomationRun, Automation.name, Automation.action, Customer.display_name)
        .join(Automation, Automation.id == AutomationRun.automation_id)
        .outerjoin(Customer, Customer.id == AutomationRun.customer_id)
    )
    if automation_id is not None:
        query = query.where(AutomationRun.automation_id == automation_id)
    rows = await access.session.execute(
        query.order_by(AutomationRun.created_at.desc(), AutomationRun.id.desc()).limit(RUNS_SHOWN)
    )
    return [RunRow(*row) for row in rows.all()]


async def come_due(database: Database, tenant_id: UUID, automation_id: UUID, at: datetime) -> None:
    """A scheduled time has come: one run for it, and the next time is set. Times that passed
    while nothing was running are not made up for one by one."""
    async with CallerLine(database, tenant_id).open("member") as access:
        automation = await access.session.scalar(
            select(Automation).where(Automation.id == automation_id).with_for_update()
        )
        if automation is None or automation.next_run_at != at:
            return  # deleted, turned off, moved to another time, or already done
        now = datetime.now(UTC)
        await automation_events.start(
            access.session,
            tenant_id,
            automation_id,
            key=at.astimezone(UTC).isoformat(),
            subject_id=None,
            due_at=now,
        )
        await _set_next(access, automation, now)


class _Skip(Exception):
    """There is no longer a reason to act, or nothing to act on."""


@dataclass(frozen=True)
class _Subject:
    customer_id: UUID | None
    values: Mapping[str, str | None]


async def carry_out(
    database: Database,
    tenant_id: UUID,
    run_id: UUID,
    links: card_payments.PayLinks | None,
    *,
    plans_on: bool,
    last_try: bool,
) -> None:
    try:
        await _carry_out(database, tenant_id, run_id, links, plans_on=plans_on)
    except Exception:
        if last_try:
            async with CallerLine(database, tenant_id).open("member") as access:
                run = await _waiting(access, run_id)
                if run is not None:
                    _finish(run, "failed", "Something went wrong here, so it wasn't done.")
        raise


async def _waiting(access: Access, run_id: UUID) -> AutomationRun | None:
    return await access.session.scalar(
        select(AutomationRun)
        .where(AutomationRun.id == run_id, AutomationRun.status == "waiting")
        .with_for_update()
    )


def _finish(run: AutomationRun, status: RunStatus, note: str | None) -> None:
    run.status, run.note, run.finished_at = status, note, func.now()


async def _carry_out(
    database: Database,
    tenant_id: UUID,
    run_id: UUID,
    links: card_payments.PayLinks | None,
    *,
    plans_on: bool,
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        # Before the run, in the order that deleting an automation takes them.
        automation = await session.scalar(
            select(Automation)
            .join(AutomationRun, AutomationRun.automation_id == Automation.id)
            .where(AutomationRun.id == run_id)
            .with_for_update(read=True, key_share=True, of=Automation)
        )
        run = await _waiting(access, run_id)
        if automation is None or run is None:
            return  # done, or its automation was deleted
        automation_events.acting(session, run)
        savepoint = await session.begin_nested()  # a refusal undoes all it had begun
        try:
            await _may_run(access, automation, plans_on=plans_on)
            subject = await _subject(access, automation, run, links)
            row = AutomationRow(automation, None)
            made_id = await _act(access, automation, row.work, subject, run)
        except _Skip as why:
            await savepoint.rollback()
            _finish(run, "skipped", str(why))
        except AppError as refused:
            await savepoint.rollback()
            _finish(run, "failed", refused.detail)
        else:
            await savepoint.commit()
            run.made_id, run.customer_id = made_id, subject.customer_id
            _finish(run, "done", None)
            audit.record(
                access,
                "automation.run",
                target=automation.id,
                changes={"action": automation.action, "made": str(made_id), "depth": run.depth},
                actor_type="system",
            )
        log.info("automation_ran", action=automation.action, status=run.status, depth=run.depth)


async def _may_run(access: Access, automation: Automation, *, plans_on: bool) -> None:
    if not automation.enabled:
        raise _Skip("The automation was turned off.")
    if not (await included(access, plans_on=plans_on)).allowed:
        raise _Skip("Your plan doesn't include automations, or isn't active.")
    # Counted one at a time, or runs at the same moment would all pass the limit.
    await access.session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended(f"automations:{access.tenant_id}", 0))
        )
    )
    done = await access.session.scalar(
        select(func.count()).where(
            AutomationRun.status == "done",
            AutomationRun.finished_at > func.now() - timedelta(days=1),
        )
    )
    if (done or 0) >= RUNS_PER_DAY:
        raise _Skip(f"{RUNS_PER_DAY} automations had already run in 24 hours, which is the limit.")


async def _subject(
    access: Access,
    automation: Automation,
    run: AutomationRun,
    links: card_payments.PayLinks | None,
) -> _Subject:
    """Who and what it is about, read now. Skips if the reason for acting has gone."""
    session, trigger = access.session, automation.trigger
    profile = (await session.scalars(select(BusinessProfile))).one()
    values: dict[str, str | None] = {
        "business_name": profile.display_name,
        "business_phone": profile.phone,
    }
    customer_id: UUID | None = automation.customer_id
    if trigger == "customer_added":
        customer_id = run.subject_id
    elif trigger in ("lead_added", "lead_won"):
        lead = await session.get(Lead, run.subject_id)
        if lead is None or lead.stage in (("lost",) if trigger == "lead_won" else ("won", "lost")):
            raise _Skip("The lead was closed first.")
        if trigger == "lead_won" and lead.stage != "won":
            raise _Skip("The lead was opened again.")
        customer_id = lead.customer_id
    elif trigger == "appointment_finished":
        visit = await session.get(Appointment, run.subject_id)
        if (
            visit is None
            or visit.status != "confirmed"
            or run.event_key != finish_key(visit.id, visit.ends_at)
        ):
            raise _Skip("The appointment was cancelled or moved.")
        customer_id = visit.customer_id
        starts = visit.starts_at.astimezone(ZoneInfo(profile.timezone))
        values["appointment_date"] = f"{starts:%A, %B} {starts.day}"
        values["service"] = (
            await session.scalar(select(Service.name).where(Service.id == visit.service_id))
            if visit.service_id
            else None
        )
    elif trigger in ("quote_unanswered", "quote_accepted", "invoice_unpaid", "invoice_paid"):
        document = await session.get(BillingDocument, run.subject_id)
        if document is None:
            raise _Skip("The document is gone.")
        if trigger in ("quote_unanswered", "invoice_unpaid") and document.status != "issued":
            raise _Skip(f"The {document.kind} was {document.status} first.")
        customer_id = document.customer_id
        values |= {
            "number": billing.number_text(document),
            "total": money(document.total_cents, document.currency),
            "valid_until": _day(document.valid_until),
            "due_date": _day(document.due_on),
        }
        if trigger == "invoice_unpaid" and "{payment_link}" in str(automation.settings):
            values["payment_link"] = await card_payments.pay_url(access, links, document)
    elif trigger == "caller_message":
        call = await session.get(Call, run.subject_id)
        customer_id = call.customer_id if call else None
    elif trigger in ("task_added", "task_done"):
        task = await session.get(Task, run.subject_id)
        if task is None or (task.done_at is None) != (trigger == "task_added"):
            raise _Skip(
                "The task was deleted or done first."
                if trigger == "task_added"
                else "The task was deleted or opened again."
            )
        customer_id = task.customer_id
    if customer_id is not None:
        customer = await session.get_one(Customer, customer_id)
        if customer.merged_into_id is not None:
            customer_id = customer.merged_into_id
            customer = await session.get_one(Customer, customer_id)
        values["customer_name"] = customer.display_name
    return _Subject(customer_id, values)


def _day(value: date | None) -> str | None:
    return f"{value:%B} {value.day}, {value.year}" if value else None


def fill(text: str, values: Mapping[str, str | None]) -> tuple[str, bool]:
    """The text with its values, and whether any was missing. One pass, so a name holding braces
    is never filled in itself; and each value is one plain line, as it may be a caller's words."""
    missing = False

    def value(found: re.Match[str]) -> str:
        nonlocal missing
        given = " ".join((values.get(found[1]) or "").split())
        if not given:
            missing = True
            return found[0]
        return given

    return MENTION.sub(value, text), missing


async def _act(
    access: Access,
    automation: Automation,
    work: Work,
    subject: _Subject,
    run: AutomationRun,
) -> UUID:
    if isinstance(work, AddTask):
        return await _add_task(access, work, subject)
    if subject.customer_id is None:
        raise _Skip("There is no customer on record for this.")
    if isinstance(work, EmailCustomer):
        return await _email(access, work, subject)
    if work.copy_quote and run.subject_id:
        return await billing.invoice_from_quote(access, run.subject_id, source="automation")
    await _check_services(access, work.lines)
    return await billing.create(
        access,
        kind=work.kind,
        customer_id=subject.customer_id,
        lines=[billing.LineInput(line.quantity, line.service_id) for line in work.lines],
        notes=work.notes,
        source="automation",
    )


async def _add_task(access: Access, work: AddTask, subject: _Subject) -> UUID:
    values = {**subject.values, "customer_name": subject.values.get("customer_name") or "customer"}
    due_at = remind_at = None
    if work.due_in_days is not None:
        zone, now = await _zone(access), datetime.now(UTC)
        day = now.astimezone(zone).date() + timedelta(days=work.due_in_days)
        due_at = datetime.combine(day, time(17), zone)
        morning = datetime.combine(day, time(9), zone)
        remind_at = morning if work.remind and morning > now else None
    return await task_service.create(
        access,
        title=fill(work.title, values)[0][:200],
        notes=fill(work.notes, values)[0][:2000] if work.notes else None,
        due_at=due_at,
        remind_at=remind_at,
        customer_id=subject.customer_id,
        now=datetime.now(UTC),
        source="automation",
    )


async def _email(access: Access, work: EmailCustomer, subject: _Subject) -> UUID:
    assert subject.customer_id is not None  # noqa: S101 - checked by _act
    to = await customer_emails.customer_email(access, subject.customer_id)
    if to is None:
        raise _Skip("There is no email address on the customer's record.")
    values = {**subject.values, "customer_name": subject.values.get("customer_name") or "there"}
    title, title_missing = fill(work.subject, values)
    body, body_missing = fill(work.body, values)
    message = EmailMessage(
        tenant_id=access.tenant_id,
        category="automation",
        status="draft",
        to_email=to,
        subject=title[:200],
        body=body[:10000],
        customer_id=subject.customer_id,
    )
    mode = work.mode
    if title_missing or body_missing:
        mode = "draft"
        message.held_reason = (
            "Something in {braces} could not be filled in. Put it right before sending."
        )
    await customer_emails.add_automatic(access, message, mode)
    return message.id
