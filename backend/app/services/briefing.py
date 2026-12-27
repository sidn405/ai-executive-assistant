"""The morning briefing: today's appointments and tasks, recent calls, decisions waiting.

The dashboard shows it as it stands now (`gather`), and the owners can have it emailed each day.

Written from stored records only, without Claude, so it can't say anything that isn't there.

One email job a day per business (queued by `queue_briefings`) makes one email job per owner. Each
sends one email under a key naming the day and the owner, so a repeat never sends a second one
and one owner's failure doesn't hold up another's.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import Select, func, select

from app.auth.tenancy import Access
from app.database import Database
from app.integrations.ports import TransactionalMailer
from app.models import (
    Appointment,
    ApprovalRequest,
    BillingDocument,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
    Membership,
    OutboundCall,
    SupplyOrder,
    Task,
    User,
)
from app.services.calls import CallerLine
from app.services.outbox import enqueue_briefing_email

log = structlog.get_logger()

MOST = 20  # of each list; the rest are counted
DAY = timedelta(hours=24)


@dataclass(frozen=True)
class Entry:
    when: str
    title: str
    customer: str | None


@dataclass(frozen=True)
class Items:
    entries: Sequence[Entry]
    total: int


@dataclass(frozen=True)
class Briefing:
    business: str
    day: date
    appointments: Items
    overdue: Items
    due_today: Items
    calls: int
    silent: int
    spam: int
    messages: int
    new_customers: int
    held: int
    requests: int
    quotes: int
    orders: int  # to suppliers
    calls_to_approve: int  # to customers


async def queue_emails(database: Database, tenant_id: UUID, day: date) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        for user_id in (await access.session.scalars(_owners())).all():
            await enqueue_briefing_email(access.session, tenant_id, user_id, day)


async def send(
    database: Database,
    mailer: TransactionalMailer,
    origin: str,
    tenant_id: UUID,
    user_id: UUID,
    day: date,
    *,
    now: datetime | None = None,
) -> None:
    now = now or datetime.now(UTC)
    async with CallerLine(database, tenant_id).open("member") as access:
        profile = (await access.session.scalars(select(BusinessProfile))).one()
        local = now.astimezone(ZoneInfo(profile.timezone))
        email = await access.session.scalar(
            _owners().with_only_columns(User.email).where(User.id == user_id)
        )
        if profile.briefing_at is None or local.date() != day or email is None:
            log.info("briefing_skipped")  # turned off since, a day late, or no longer an owner
            return
        briefing = await gather(access, profile, local)
    subject, text = write(briefing, origin)
    await mailer.send(
        to=email,
        subject=subject,
        text=text,
        idempotency_key=f"briefing-{tenant_id}-{day}-{user_id}",
    )
    log.info("briefing_sent")


def _owners() -> Select[UUID]:
    return (
        select(User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.role == "owner", Membership.status == "active", User.status == "active")
    )


async def gather(access: Access, profile: BusinessProfile, local: datetime) -> Briefing:
    """`local` is the time now, in the business's time zone."""
    session = access.session
    start = datetime.combine(local.date(), time(), local.tzinfo)
    end = datetime.combine(local.date() + timedelta(days=1), time(), local.tzinfo)

    appointments = (
        await session.execute(
            select(Appointment.starts_at, Appointment.title, Customer.display_name)
            .outerjoin(Customer, Customer.id == Appointment.customer_id)
            .where(
                Appointment.status == "confirmed",
                Appointment.starts_at >= start,
                Appointment.starts_at < end,
            )
            .order_by(Appointment.starts_at)
        )
    ).all()
    tasks = (
        await session.execute(
            select(Task.due_at, Task.title, Customer.display_name)
            .outerjoin(Customer, Customer.id == Task.customer_id)
            .where(Task.done_at.is_(None), Task.due_at < end)
            .order_by(Task.due_at, Task.id)
        )
    ).all()
    zone = local.tzinfo
    late: list[tuple[str, str, str | None]] = []
    today: list[tuple[str, str, str | None]] = []
    for due, title, customer in tasks:
        assert due is not None  # noqa: S101 - the query leaves out tasks with no due time
        at = due.astimezone(zone)
        if due < local:
            late.append((_day(at), title, customer))
        else:
            today.append((_clock(at), title, customer))

    since = local - DAY
    calls, spam, silent, messages = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Call.screened_as_spam),
                func.count().filter(~Call.screened_as_spam, CallSummary.source == "silent"),
                func.count().filter(~Call.screened_as_spam, CallSummary.message.is_not(None)),
            )
            .select_from(Call)
            .outerjoin(CallSummary, CallSummary.call_id == Call.id)
            .where(Call.created_at >= since, Call.owner_id.is_(None), Call.direction == "inbound")
        )
    ).one()
    new_customers = await session.scalar(
        select(func.count()).where(
            Customer.created_at >= since,
            Customer.source == "phone",
            Customer.merged_into_id.is_(None),
        )
    )
    held = await session.scalar(
        select(func.count()).where(Appointment.status == "pending", Appointment.ends_at > local)
    )
    requests = await session.scalar(select(func.count()).where(ApprovalRequest.status == "pending"))
    quotes = await session.scalar(
        select(func.count()).where(
            BillingDocument.kind == "quote",
            BillingDocument.status == "draft",
            BillingDocument.source == "assistant",
        )
    )
    orders = await session.scalar(select(func.count()).where(SupplyOrder.status == "draft"))
    calls_to_approve = await session.scalar(
        select(func.count()).where(OutboundCall.status == "waiting")
    )
    return Briefing(
        business=profile.display_name,
        day=local.date(),
        appointments=_items([(_clock(at.astimezone(zone)), t, c) for at, t, c in appointments]),
        overdue=_items(late),
        due_today=_items(today),
        calls=calls,
        silent=silent,
        spam=spam,
        messages=messages,
        new_customers=new_customers or 0,
        held=held or 0,
        requests=requests or 0,
        quotes=quotes or 0,
        orders=orders or 0,
        calls_to_approve=calls_to_approve or 0,
    )


def _clock(at: datetime) -> str:
    return f"{at:%-I:%M %p}"


def _day(at: datetime) -> str:
    return f"was due {at:%a %b %-d}, {_clock(at)}"


def _items(rows: Sequence[tuple[str, str, str | None]]) -> Items:
    # Titles and names may hold a caller's words: one line each.
    entries = [
        Entry(when, " ".join(title.split()), " ".join(who.split()) if who else None)
        for when, title, who in rows[:MOST]
    ]
    return Items(entries, len(rows))


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def write(b: Briefing, origin: str) -> tuple[str, str]:
    day = f"{b.day:%A, %B %-d}"
    lines = [f"{b.business}: {day}"]

    def section(title: str, items: Items, page: str) -> None:
        lines.extend(["", f"{title} ({items.total}):"])
        for entry in items.entries:
            who = f" ({entry.customer})" if entry.customer else ""
            lines.append(f"- {entry.when}: {entry.title}{who}")
        if items.total > len(items.entries):
            lines.append(f"- and {items.total - len(items.entries)} more: {origin}/{page}")

    if b.appointments.total:
        section("Today's appointments", b.appointments, "calendar")
    else:
        lines += ["", "No confirmed appointments today."]
    if b.overdue.total:
        section("Overdue tasks", b.overdue, "tasks")
    if b.due_today.total:
        section("Tasks due today", b.due_today, "tasks")
    if not b.overdue.total and not b.due_today.total:
        lines += ["", "No tasks are due today or overdue."]

    waiting = [
        (
            b.held,
            "appointment time held for a caller",
            "appointment times held for callers",
            "calendar",
        ),
        (b.requests, "request from a call", "requests from calls", "messages"),
        (b.quotes, "quote the assistant drafted", "quotes the assistant drafted", "quotes"),
        (b.orders, "supply order", "supply orders", "supplies"),
        (b.calls_to_approve, "call to a customer", "calls to customers", "outbound"),
    ]
    if any(number for number, *_ in waiting):
        lines += ["", "Waiting for your decision:"]
        lines += [
            f"- {_count(number, one, many)}: {origin}/{page}"
            for number, one, many, page in waiting
            if number
        ]
    else:
        lines += ["", "Nothing is waiting for your decision."]

    if b.calls:
        lines += ["", f"Calls in the last 24 hours: {b.calls}"]
        lines += [
            f"- {text}"
            for number, text in (
                (b.messages, _count(b.messages, "caller", "callers") + " left a message"),
                (b.new_customers, _count(b.new_customers, "new customer", "new customers")),
                (b.silent, _count(b.silent, "caller", "callers") + " said nothing"),
                (b.spam, f"{b.spam} screened as spam"),
            )
            if number
        ]
    else:
        lines += ["", "No calls in the last 24 hours."]
    lines += [
        "",
        f"Change the time or turn this off on your dashboard: {origin}/",
    ]
    return f"Your briefing for {day}", "\n".join(lines)
