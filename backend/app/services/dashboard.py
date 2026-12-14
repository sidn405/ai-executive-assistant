"""The owner's overview, counted from stored records when it is opened."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.models import (
    BusinessClosure,
    BusinessHours,
    BusinessProfile,
    Conversation,
    Faq,
    Service,
    TenantSpend,
)
from app.services import conversations
from app.services.lookups import is_open
from app.services.spending import Limits

RECENT = 5

Opening = Literal["open", "closed", "not_set"]
Metric = Literal[
    "calls_today",
    "calls_answered",
    "calls_missed",
    "new_prospects",
    "awaiting_approval",
    "phone_minutes",
    "appointments",
    "important_emails",
    "pending_tasks",
    "outstanding_invoices",
    "revenue",
    "estimated_lead_value",
    "time_saved",
]

# What cannot be counted yet, and the phase that brings it. Never sent as zero: a zero would say
# that nobody called. Revenue and the estimated value of leads stay separate figures.
NOT_AVAILABLE: dict[Metric, int] = {
    "calls_today": 2,
    "calls_answered": 2,
    "calls_missed": 2,
    "new_prospects": 2,
    "awaiting_approval": 2,
    "phone_minutes": 2,
    "appointments": 3,
    "important_emails": 3,
    "pending_tasks": 3,
    "outstanding_invoices": 3,
    "revenue": 3,
    "estimated_lead_value": 3,
    "time_saved": 4,
}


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
class Summary:
    opening: Opening
    knowledge: Knowledge
    conversations_today: int
    recent_conversations: Sequence[Conversation]
    spending: Spending | None


async def summary(access: Access, limits: Limits, *, now: datetime | None = None) -> Summary:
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
    )


async def _conversations_since(access: Access, start: datetime) -> int:
    """Only the reader's own, like the list of conversations itself."""
    return (
        await access.session.scalar(
            select(func.count()).where(
                Conversation.user_id == access.user_id,
                Conversation.title.is_not(None),
                Conversation.created_at >= start,
            )
        )
        or 0
    )


async def _spending(access: Access, limits: Limits, now: datetime) -> Spending:
    """The limits count UTC days, so this does too."""
    today = TenantSpend.day == now.astimezone(UTC).date()
    used = await access.session.scalar(select(TenantSpend.cost_micros).where(today))
    return Spending(used or 0, limits.business_micros)
