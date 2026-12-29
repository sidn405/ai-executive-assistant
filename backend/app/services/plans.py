"""What a business's plan includes, and how much of it has been used this period.

Usage is counted from the stored calls and messages, so it can't drift from them. A business
can't choose its own plan: the site's operator sets it, with a reason, and that is audited.
Past the call allowance, calls are still answered, unless the owner set a limit on extra minutes.
Whatever happens to a plan, a caller can always leave a message.

`app/services/payments.py` keeps the subscription in step with the payment provider.
"""

from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.models import (
    AuditEntry,
    Call,
    Conversation,
    Message,
    Plan,
    PlatformAccess,
    Subscription,
    Tenant,
)

# How long everything keeps working after a card is declined.
GRACE = timedelta(days=5)
# ok: works as usual. past_due: works, but only for GRACE. The rest have no live answering or chats.
Standing = Literal["ok", "past_due", "unpaid", "ended", "plan_needed"]
WORKING: tuple[Standing, ...] = ("ok", "past_due")
WHY_STOPPED: dict[Standing, str] = {
    "unpaid": "Your last payment didn't go through, so chats and live call answering are paused. "
    "Update your card under Subscription and Billing.",
    "ended": "Your subscription has ended. Choose a plan under Subscription and Billing to use "
    "your assistant again.",
    "plan_needed": "Choose a plan under Subscription and Billing to start using your assistant.",
}


@dataclass(frozen=True)
class Usage:
    starts_at: datetime
    ends_at: datetime
    call_minutes: int
    chats: int


@dataclass(frozen=True)
class Overview:
    plan: Plan | None
    usage: Usage
    plans: Sequence[Plan]
    standing: Standing
    subscription: Subscription | None

    @property
    def pays(self) -> bool:
        return paying(self.subscription)

    @property
    def works_until(self) -> datetime | None:
        """After a declined payment: when live answering and chats stop, or stopped."""
        since = self.subscription.past_due_since if self.subscription else None
        return since + GRACE if since else None


def named(names: Sequence[str]) -> str:
    """To follow "comes with": which plans have something can change at any time."""
    if not names:
        return "no plan at the moment"
    *rest, last = names
    return f"the {', '.join(rest)} and {last} plans" if rest else f"the {last} plan"


async def every_plan(session: AsyncSession) -> Sequence[Plan]:
    return (await session.scalars(select(Plan).order_by(Plan.position))).all()


@dataclass(frozen=True)
class MayAdd:
    allowed: bool
    plans: list[str]  # names of the plans that allow it


async def may_add_business(
    database: Database, owned: Sequence[UUID], working: Sequence[UUID]
) -> MayAdd:
    """Whether the owner of these businesses may add another: the first is always allowed, and
    then one of the `working` ones, which aren't closed, must be on a plan that allows more, and in
    force.

    Two added at the same moment can both pass. Each still needs a plan of its own to do anything.
    """
    async with database.system_session() as session:
        names = [p.name for p in await every_plan(session) if p.more_businesses]
    for tenant_id in working:
        async with database.tenant_session(tenant_id) as session:
            found = await current(session)
            if (
                found
                and found[0].more_businesses
                and await standing_of(session, found[1]) in WORKING
            ):
                return MayAdd(True, names)
    return MayAdd(not owned, names)


def paying(subscription: Subscription | None) -> bool:
    """Through the payment provider; not a plan the operator gave."""
    return bool(
        subscription and subscription.provider_subscription_id and subscription.status != "ended"
    )


def _months_after(start: datetime, months: int) -> datetime:
    """The same day and time, or the last day of a month too short to have that day."""
    month = start.month - 1 + months
    year, month = start.year + month // 12, month % 12 + 1
    return start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))


def period(started_at: datetime, now: datetime) -> tuple[datetime, datetime]:
    """The monthly period that `now` falls in. Counted from the first day each time, so a plan
    started on the 31st goes back to the 31st after a short month."""
    start, now = started_at.astimezone(UTC), now.astimezone(UTC)
    months = (now.year - start.year) * 12 + now.month - start.month
    if _months_after(start, months) > now:
        months -= 1
    return _months_after(start, months), _months_after(start, months + 1)


async def current(session: AsyncSession) -> tuple[Plan, Subscription] | None:
    """The plan of the business this session is open for."""
    found = (
        await session.execute(
            select(Plan, Subscription).join(Subscription, Subscription.plan_key == Plan.key)
        )
    ).first()
    return (found[0], found[1]) if found else None


async def standing_of(session: AsyncSession, subscription: Subscription | None) -> Standing:
    if subscription is None:
        needed = await session.scalar(select(Tenant.plan_required))
        return "plan_needed" if needed else "ok"
    if subscription.status == "ended":
        return "ended"
    if subscription.past_due_since is None:
        return "ok"
    return "unpaid" if subscription.past_due_since + GRACE <= datetime.now(UTC) else "past_due"


@dataclass(frozen=True)
class Included:
    allowed: bool
    plans: list[str]  # names of the plans that have it


async def includes(
    session: AsyncSession,
    feature: Literal["quickbooks", "zapier", "outbound_calls", "colleagues"],
    *,
    plans_on: bool,
) -> Included:
    """Only while a plan that has it is in force. While nobody can buy a plan, none is asked for."""
    if not plans_on:
        return Included(True, [])
    names = [p.name for p in await every_plan(session) if getattr(p, feature)]
    found = await current(session)
    allowed = bool(
        found and getattr(found[0], feature) and await standing_of(session, found[1]) in WORKING
    )
    return Included(allowed, names)


async def daily_ai_limit(session: AsyncSession, otherwise: int) -> int:
    limit: int | None = await session.scalar(
        select(Plan.daily_ai_limit_micros).join(Subscription, Subscription.plan_key == Plan.key)
    )
    return otherwise if limit is None else limit


async def _chats(session: AsyncSession, since: datetime) -> int:
    """Questions from the dashboard that got a reply; a failed one stores nothing. Results of
    the assistant's lookups are stored as the user's too, but aren't text."""
    return (
        await session.scalar(
            select(func.count())
            .select_from(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.channel == "dashboard",
                Message.role == "user",
                Message.content[0]["type"].astext == "text",
                Message.created_at >= since,
            )
        )
        or 0
    )


async def call_minutes(
    session: AsyncSession, since: datetime, until: datetime | None = None
) -> int:
    query = select(func.coalesce(func.sum(Call.duration_seconds), 0)).where(
        Call.created_at >= since
    )
    seconds = await session.scalar(query if until is None else query.where(Call.created_at < until))
    return -(-int(seconds or 0) // 60)


async def overview(session: AsyncSession) -> Overview:
    now = datetime.now(UTC)
    found = await current(session)
    # Without a plan there is no period, so usage is shown for the calendar month.
    anchor = found[1].started_at if found else datetime(now.year, now.month, 1, tzinfo=UTC)
    starts_at, ends_at = period(anchor, now)
    return Overview(
        found[0] if found else None,
        Usage(
            starts_at,
            ends_at,
            await call_minutes(session, starts_at),
            await _chats(session, starts_at),
        ),
        await every_plan(session),
        await standing_of(session, found[1] if found else None),
        found[1] if found else None,
    )


async def check_chat(access: Access) -> None:
    """Refuses a question once the period's chats are used. Two asked at the same moment can both
    take the last one; the daily limit on cost still holds."""
    found = await current(access.session)
    standing = await standing_of(access.session, found[1] if found else None)
    if standing not in WORKING:
        raise AppError(402, f"plan_{standing.removeprefix('plan_')}", WHY_STOPPED[standing])
    if found is None:
        return
    plan, subscription = found
    starts_at, ends_at = period(subscription.started_at, datetime.now(UTC))
    if await _chats(access.session, starts_at) >= plan.chats:
        raise AppError(
            429,
            "plan_chats_used",
            f"You've used the {plan.chats} chats in your {plan.name} plan for this period. "
            f"More become available on {ends_at:%B} {ends_at.day} (UTC). "
            "Calls are not affected.",
        )


async def takes_calls(session: AsyncSession) -> bool:
    """Whether the live assistant answers. If not, callers are asked to leave a message."""
    found = await current(session)
    if await standing_of(session, found[1] if found else None) not in WORKING:
        return False
    if found is None:
        return True
    plan, subscription = found
    if plan.call_minutes == 0 or subscription.extra_minutes_cap is None:
        return plan.call_minutes > 0
    starts_at, _ = period(subscription.started_at, datetime.now(UTC))
    used = await call_minutes(session, starts_at)
    return used < plan.call_minutes + subscription.extra_minutes_cap


def clean_reason(reason: str) -> str:
    reason = " ".join(reason.split())
    if not 5 <= len(reason) <= 200:
        raise AppError(422, "reason_needed", "Say why, in 5 to 200 characters.")
    return reason


async def set_plan(
    database: Database,
    *,
    tenant_id: UUID,
    plan_key: str | None,
    reason: str,
    operator_id: UUID | None = None,
    request_id: str | None = None,
) -> None:
    """For the site's operator, from the admin page (`operator_id`) or the command line. A change
    of plan keeps the period; None takes the plan away."""
    reason = clean_reason(reason)
    async with database.tenant_session(tenant_id) as session:
        if await session.scalar(select(Tenant.id).with_for_update()) is None:
            raise AppError(404, "no_such_business", "There is no business with that id.")
        keys = (await session.scalars(select(Plan.key).order_by(Plan.position))).all()
        if plan_key is not None and plan_key not in keys:
            raise AppError(422, "no_such_plan", f"The plans are: {', '.join(keys)}.")
        found = await session.scalar(select(Subscription).with_for_update())
        if paying(found):
            raise AppError(
                409,
                "pays_for_its_plan",
                "That business pays for its plan. Its owner changes or cancels it.",
            )
        before = found.plan_key if found else None
        if plan_key is None:
            await session.execute(delete(Subscription))
        else:
            await session.execute(
                insert(Subscription)
                .values(tenant_id=tenant_id, plan_key=plan_key, started_at=func.now())
                .on_conflict_do_update(
                    index_elements=["tenant_id"],
                    set_={
                        "plan_key": plan_key,
                        "status": "active",
                        "updated_at": func.now(),
                        # Nothing is left of one that was paid for and has ended.
                        "provider_subscription_id": None,
                        "price_cents": None,
                        "period_starts_at": None,
                        "period_ends_at": None,
                        "ends_at": None,
                        "next_plan_key": None,
                    },
                )
            )
        session.add(
            AuditEntry(
                tenant_id=tenant_id,
                actor_type="platform_admin",
                actor_id=operator_id,
                action="subscription.set_plan",
                target_type="subscription",
                target_id=None,
                changes={"reason": reason, "from": before, "to": plan_key},
                request_id=request_id,
            )
        )
        if operator_id is not None:
            session.add(
                PlatformAccess(
                    user_id=operator_id,
                    action="set_plan",
                    business_id=tenant_id,
                    reason=reason,
                    changes={"from": before, "to": plan_key},
                )
            )
