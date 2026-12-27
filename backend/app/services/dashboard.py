"""The owner's overview, counted from stored records when it is opened."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select

from app.auth.tenancy import Access
from app.models import (
    Appointment,
    ApprovalRequest,
    BillingDocument,
    BusinessClosure,
    BusinessHours,
    BusinessProfile,
    Call,
    Conversation,
    Customer,
    Faq,
    InvoicePayment,
    Lead,
    Service,
    Task,
    TenantSpend,
)
from app.services import briefing, conversations, leads, plans
from app.services.lookups import is_open
from app.services.spending import Limits

RECENT = 5

Opening = Literal["open", "closed", "not_set"]


@dataclass(frozen=True)
class Knowledge:
    """What the assistant has to answer from."""

    services: int
    prices: int
    answers: int
    suggestions: int
    has_hours: bool
    has_contact: bool


@dataclass(frozen=True)
class Spending:
    used_micros: int
    limit_micros: int


@dataclass(frozen=True)
class Calls:
    """Today's calls, in the business's time zone, and the decisions still waiting."""

    today: int
    completed: int
    failed: int  # ended by a technical problem
    spam: int
    minutes: int  # rounded up, from the calls' lengths
    new_customers: int
    awaiting_decision: int


@dataclass(frozen=True)
class Leads:
    """Open leads and the owner's own estimates of their value. Never revenue."""

    open: int
    estimated_value_cents: int  # of the open leads that have an estimate
    without_estimate: int
    won_last_30_days: int


@dataclass(frozen=True)
class Appointments:
    waiting: int  # held by the assistant, for the owner to approve or decline
    today: int  # confirmed, starting before midnight in the business's time zone
    next_7_days: int  # confirmed, from now


@dataclass(frozen=True)
class Amount:
    currency: str
    cents: int


@dataclass(frozen=True)
class Invoices:
    """Issued invoices, those the owner marked paid, and revenue: money customers paid by card.
    The three are never added together, nor to the estimated value of leads."""

    outstanding: int
    overdue: int  # outstanding and past their due date, in the business's time zone
    outstanding_amounts: Sequence[Amount]  # one per currency, never added together
    paid_last_30_days: Sequence[Amount]  # marked paid by the owner, so not known here
    # Paid by card, less refunds and disputes, before fees. None while cards can't be taken.
    received_last_30_days: Sequence[Amount] | None
    quotes_to_check: int  # drafted by the assistant, still drafts


@dataclass(frozen=True)
class Tasks:
    open: int
    overdue: int
    due_today: int  # still open, due before midnight in the business's time zone


@dataclass(frozen=True)
class Summary:
    opening: Opening
    knowledge: Knowledge
    conversations_today: int
    recent_conversations: Sequence[Conversation]
    spending: Spending | None
    calls: Calls | None  # None for members: callers' details are for owners and admins
    leads: Leads | None  # the same
    tasks: Tasks | None  # the same: tasks from calls name callers
    appointments: Appointments | None  # the same
    invoices: Invoices | None  # the same
    briefing: briefing.Briefing | None  # the same


async def summary(
    access: Access,
    limits: Limits,
    *,
    now: datetime | None = None,
    card_mode: str | None = None,
) -> Summary:
    session = access.session
    now = now or datetime.now(UTC)
    profile = (await session.scalars(select(BusinessProfile))).one()
    local = now.astimezone(ZoneInfo(profile.timezone))
    hours = (await session.scalars(select(BusinessHours))).all()
    closures = (
        await session.scalars(
            select(BusinessClosure).where(
                BusinessClosure.ends_on >= local.date() - timedelta(days=1),
                BusinessClosure.starts_on <= local.date(),
            )
        )
    ).all()
    services, prices, unused_services = (
        await session.execute(
            select(
                func.count().filter(Service.active),
                func.count().filter(
                    Service.active, Service.is_quotable, Service.price_minor.is_not(None)
                ),
                func.count().filter(~Service.active),
            )
        )
    ).one()
    answers, unused_faqs = (
        await session.execute(
            select(func.count().filter(Faq.active), func.count().filter(~Faq.active))
        )
    ).one()
    opening: Opening = "not_set"
    if hours:
        opening = "open" if is_open(local, hours, closures) else "closed"
    return Summary(
        opening=opening,
        knowledge=Knowledge(
            services=services,
            prices=prices,
            answers=answers,
            suggestions=unused_services + unused_faqs,
            has_hours=bool(hours),
            has_contact=bool(profile.phone or profile.email),
        ),
        conversations_today=await _conversations_since(
            access, datetime.combine(local.date(), time(), local.tzinfo)
        ),
        recent_conversations=(await conversations.recent(access))[:RECENT],
        spending=await _spending(access, limits, now) if access.role != "member" else None,
        calls=await _calls(access, datetime.combine(local.date(), time(), local.tzinfo))
        if access.role != "member"
        else None,
        leads=await _leads(access, now) if access.role != "member" else None,
        tasks=await _tasks(access, now, datetime.combine(local.date(), time(), local.tzinfo))
        if access.role != "member"
        else None,
        appointments=await _appointments(
            access, now, datetime.combine(local.date(), time(), local.tzinfo)
        )
        if access.role != "member"
        else None,
        invoices=await _invoices(access, local.date(), now, card_mode)
        if access.role != "member"
        else None,
        briefing=await briefing.gather(access, profile, local) if access.role != "member" else None,
    )


async def _received(access: Access, now: datetime, mode: str) -> list[Amount]:
    net = func.sum(InvoicePayment.amount_cents - InvoicePayment.refunded_cents)
    rows = await access.session.execute(
        select(InvoicePayment.currency, net)
        .where(
            InvoicePayment.mode == mode,
            InvoicePayment.status == "paid",
            ~InvoicePayment.disputed,
            InvoicePayment.paid_at > now - timedelta(days=30),
        )
        .group_by(InvoicePayment.currency)
        .order_by(InvoicePayment.currency)
    )
    return [Amount(currency, int(cents)) for currency, cents in rows if cents]


async def _invoices(access: Access, today: date, now: datetime, card_mode: str | None) -> Invoices:
    invoice = BillingDocument.kind == "invoice"
    issued = invoice & (BillingDocument.status == "issued")
    paid = (
        invoice
        & (BillingDocument.status == "paid")
        & ~BillingDocument.paid_online
        & (BillingDocument.paid_on > today - timedelta(days=30))
    )
    counts = (
        await access.session.execute(
            select(
                func.count().filter(issued),
                func.count().filter(issued, BillingDocument.due_on < today),
                func.count().filter(
                    BillingDocument.kind == "quote",
                    BillingDocument.status == "draft",
                    BillingDocument.source == "assistant",
                ),
            )
        )
    ).one()
    sums = (
        await access.session.execute(
            select(
                BillingDocument.currency,
                func.coalesce(func.sum(BillingDocument.total_cents).filter(issued), 0),
                func.coalesce(func.sum(BillingDocument.total_cents).filter(paid), 0),
            )
            .where(issued | paid)
            .group_by(BillingDocument.currency)
            .order_by(BillingDocument.currency)
        )
    ).all()
    return Invoices(
        outstanding=counts[0],
        overdue=counts[1],
        quotes_to_check=counts[2],
        outstanding_amounts=[Amount(c, owed) for c, owed, _ in sums if owed],
        paid_last_30_days=[Amount(c, got) for c, _, got in sums if got],
        received_last_30_days=await _received(access, now, card_mode) if card_mode else None,
    )


async def _appointments(access: Access, now: datetime, start: datetime) -> Appointments:
    confirmed = Appointment.status == "confirmed"
    waiting, today, week = (
        await access.session.execute(
            select(
                func.count().filter(Appointment.status == "pending", Appointment.ends_at > now),
                func.count().filter(
                    confirmed,
                    Appointment.ends_at > now,
                    Appointment.starts_at < start + timedelta(days=1),
                ),
                func.count().filter(
                    confirmed,
                    Appointment.ends_at > now,
                    Appointment.starts_at < now + timedelta(days=7),
                ),
            )
        )
    ).one()
    return Appointments(waiting=waiting, today=today, next_7_days=week)


async def _tasks(access: Access, now: datetime, start: datetime) -> Tasks:
    still_open = Task.done_at.is_(None)
    open_, overdue, today = (
        await access.session.execute(
            select(
                func.count().filter(still_open),
                func.count().filter(still_open, Task.due_at < now),
                func.count().filter(
                    still_open, Task.due_at >= now, Task.due_at < start + timedelta(days=1)
                ),
            )
        )
    ).one()
    return Tasks(open=open_, overdue=overdue, due_today=today)


async def _leads(access: Access, now: datetime) -> Leads:
    still_open = Lead.stage.in_(leads.OPEN)
    open_, value, unvalued, won = (
        await access.session.execute(
            select(
                func.count().filter(still_open),
                func.coalesce(func.sum(Lead.estimated_value_cents).filter(still_open), 0),
                func.count().filter(still_open, Lead.estimated_value_cents.is_(None)),
                func.count().filter(
                    Lead.stage == "won", Lead.closed_at >= now - timedelta(days=30)
                ),
            )
        )
    ).one()
    return Leads(
        open=open_, estimated_value_cents=value, without_estimate=unvalued, won_last_30_days=won
    )


async def _calls(access: Access, start: datetime) -> Calls:
    session = access.session
    # The owner's own calls, and those the assistant makes, use minutes but aren't callers.
    by_callers = and_(Call.owner_id.is_(None), Call.direction == "inbound")
    today, completed, failed, spam, seconds = (
        await session.execute(
            select(
                func.count().filter(by_callers),
                func.count().filter(by_callers, Call.status == "completed"),
                func.count().filter(by_callers, Call.status == "failed"),
                func.count().filter(Call.screened_as_spam),
                func.coalesce(func.sum(Call.duration_seconds), 0),
            ).where(Call.created_at >= start)
        )
    ).one()
    # First called today: made by a call, not added by hand, and not merged into another.
    new_customers = await session.scalar(
        select(func.count()).where(
            Customer.created_at >= start,
            Customer.source == "phone",
            Customer.merged_into_id.is_(None),
        )
    )
    waiting = await session.scalar(select(func.count()).where(ApprovalRequest.status == "pending"))
    return Calls(
        today, completed, failed, spam, -(-int(seconds) // 60), new_customers or 0, waiting or 0
    )


async def _conversations_since(access: Access, start: datetime) -> int:
    """Only the reader's own, like the list of conversations itself."""
    return (
        await access.session.scalar(
            select(func.count()).where(
                Conversation.user_id == access.user_id,
                Conversation.title.is_not(None),
                Conversation.channel == "dashboard",
                Conversation.created_at >= start,
            )
        )
        or 0
    )


async def _spending(access: Access, limits: Limits, now: datetime) -> Spending:
    """The limits count UTC days, so this does too."""
    today = TenantSpend.day == now.astimezone(UTC).date()
    used = await access.session.scalar(select(TenantSpend.cost_micros).where(today))
    return Spending(used or 0, await plans.daily_ai_limit(access.session, limits.business_micros))
