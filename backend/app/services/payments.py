"""Paying for a plan.

The payment provider's record is the truth and the `subscriptions` row is a copy of it. Every
change, notice and hourly check ends in `_sync`, which asks the provider for the subscription as it
is now, one at a time per business. So notices may come late, twice or out of order.

Webhooks and jobs open a business's data without a signed-in member: a webhook only after its
signature is checked, a job only for the business its row belongs to.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tenancy import CLOSED, Access, OpensBusiness, is_closed
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    BillingError,
    BillingNotice,
    BillingProvider,
    PaidSubscription,
    TransactionalMailer,
)
from app.models import (
    BillingAccount,
    BusinessProfile,
    ExtraMinuteCharge,
    Membership,
    Plan,
    Subscription,
    Tenant,
    User,
)
from app.services import audit, outbox, plans

log = structlog.get_logger()

PAGE = "/billing"
# A call that began in the old period may still be going on when it ends.
COUNT_AFTER = timedelta(minutes=10)
WARN_AT = (100, 80)  # percent of an allowance, the highest reached first
Letter = Literal["usage", "payment_failed", "paused", "ended"]


def refusal(error: BillingError) -> AppError:
    if error.failure == "declined":
        return AppError(
            402,
            "card_declined",
            "Your card was declined, so nothing was changed or charged. Update your card and try "
            "again.",
        )
    return AppError(
        503, "billing_unavailable", "The payment service can't be reached. Try again shortly."
    )


# What the owner does


async def start_checkout(
    business: OpensBusiness, provider: BillingProvider, plan_key: str, origin: str
) -> str:
    """The address of the provider's payment page. Nothing changes here until it is paid."""
    async with business.open("owner") as access:
        account = await _sync(access.session, access.tenant_id, provider)
        plan = await _plan(access.session, plan_key)
        if plans.paying(await access.session.scalar(select(Subscription))):
            raise AppError(409, "already_subscribed", "You already have a subscription.")
        if account is None:
            owner = await access.session.scalar(select(User).where(User.id == access.user_id))
            name = await access.session.scalar(select(BusinessProfile.display_name))
            assert owner and name  # noqa: S101 - `open` checked the membership
            account = await provider.create_customer(
                tenant_id=access.tenant_id, name=name, email=owner.email
            )
            access.session.add(BillingAccount(tenant_id=access.tenant_id, customer_id=account))
        audit.record(access, "subscription.checkout", changes={"plan": plan_key})
    # The customer is saved by now, so a failure below can't leave a second one behind.
    return await provider.checkout(
        customer_id=account,
        tenant_id=access.tenant_id,
        plan_key=plan.key,
        plan_name=plan.name,
        price_cents=plan.price_cents,
        paid_url=f"{origin}{PAGE}?paid=1",
        back_url=origin + PAGE,
    )


async def refresh(business: OpensBusiness, provider: BillingProvider) -> None:
    async with business.open("owner") as access:
        await _sync(access.session, access.tenant_id, provider)


async def upgrade_cost(access: Access, provider: BillingProvider, plan_key: str) -> int:
    current, target, subscription = await _changing(access, provider, plan_key)
    if target.position <= current.position:
        return 0
    assert subscription.provider_subscription_id  # noqa: S101 - `_changing` checked it
    return await provider.upgrade_cost(
        subscription.provider_subscription_id,
        plan_key=target.key,
        plan_name=target.name,
        price_cents=target.price_cents,
    )


async def change_plan(access: Access, provider: BillingProvider, plan_key: str) -> None:
    """A bigger plan starts now and the difference is paid now. A smaller one starts with the
    next period. Choosing the current plan again undoes a smaller one that is waiting."""
    current, target, subscription = await _changing(access, provider, plan_key)
    assert subscription.provider_subscription_id  # noqa: S101 - `_changing` checked it
    same = target.key == current.key
    if same and subscription.next_plan_key is None:
        return
    price = subscription.price_cents if same else target.price_cents
    assert price is not None  # noqa: S101 - set with the provider's id
    await provider.change_plan(
        subscription.provider_subscription_id,
        plan_key=target.key,
        plan_name=target.name,
        price_cents=price,
        charge_now=target.position > current.position,
    )
    audit.record(
        access, "subscription.change_plan", changes={"from": current.key, "to": target.key}
    )
    await _sync(access.session, access.tenant_id, provider)


async def set_cancelled(access: Access, provider: BillingProvider, cancelled: bool) -> None:
    await _sync(access.session, access.tenant_id, provider)
    subscription = await _paid(access.session)
    assert subscription.provider_subscription_id  # noqa: S101 - `_paid` checked it
    await provider.set_cancelled(subscription.provider_subscription_id, cancelled)
    audit.record(access, "subscription.cancel" if cancelled else "subscription.resume")
    await _sync(access.session, access.tenant_id, provider)


async def set_extra_minutes_cap(access: Access, cap: int | None) -> None:
    subscription = await access.session.scalar(select(Subscription).with_for_update())
    if subscription is None:
        raise AppError(409, "no_subscription", "Choose a plan first.")
    audit.record(
        access,
        "subscription.extra_minutes_cap",
        changes={"from": subscription.extra_minutes_cap, "to": cap},
    )
    subscription.extra_minutes_cap = cap


async def portal(access: Access, provider: BillingProvider, origin: str) -> str:
    customer = await access.session.scalar(select(BillingAccount.customer_id))
    if customer is None:
        raise AppError(409, "no_subscription", "Choose a plan first.")
    return await provider.portal(customer, origin + PAGE)


async def _changing(
    access: Access, provider: BillingProvider, plan_key: str
) -> tuple[Plan, Plan, Subscription]:
    await _sync(access.session, access.tenant_id, provider)
    subscription = await _paid(access.session)
    current = await _plan(access.session, subscription.plan_key)
    target = await _plan(access.session, plan_key)
    if subscription.status != "active":
        raise AppError(409, "payment_due", "Update your card first: a payment is due.")
    if subscription.ends_at is not None:
        raise AppError(409, "cancelled", "Keep your subscription first, then change the plan.")
    if subscription.next_plan_key is not None and target.key != current.key:
        # The price already waiting at the provider would make the difference come out wrong.
        raise AppError(409, "change_waiting", f"Keep the {current.name} plan first.")
    return current, target, subscription


async def _paid(session: AsyncSession) -> Subscription:
    subscription: Subscription | None = await session.scalar(select(Subscription))
    if subscription is None or not plans.paying(subscription):
        raise AppError(409, "no_subscription", "You have no paid subscription.")
    return subscription


async def _plan(session: AsyncSession, key: str) -> Plan:
    plan = await session.scalar(select(Plan).where(Plan.key == key))
    if plan is None:
        raise AppError(422, "no_such_plan", "There is no such plan.")
    return plan


# What the provider says


async def receive(database: Database, notice: BillingNotice) -> None:
    """Queues a check of the business a signed notice is about. A repeat queues nothing."""
    try:
        tenant_id = UUID(notice.tenant_id)
    except ValueError:
        return
    async with database.tenant_session(tenant_id) as session:
        if await session.get(Tenant, tenant_id) is None:
            log.warning("billing_notice_unknown_business")
            return
        await outbox.enqueue_billing(session, tenant_id, outbox.BILLING_SYNC, key=notice.id)


async def sync(database: Database, provider: BillingProvider, tenant_id: UUID) -> None:
    """Also sees to it that a closed business's plan doesn't renew, and does again once it is open.
    A plan its owner had already cancelled is left as it is."""
    async with database.tenant_session(tenant_id) as session:
        await _sync(session, tenant_id, provider)
        business = (await session.scalars(select(Tenant))).one()
        plan = await session.scalar(select(Subscription))
        ending = bool(plan and plan.ends_at)
        pays = plan is not None and plans.paying(plan)
        if business.status in CLOSED:
            cancel = pays and not ending
            # Noted before the provider is asked. Not noting one that was stopped would leave it
            # stopped for good.
            business.renewal_stopped = business.renewal_stopped or cancel
            resume = False
        else:
            cancel, resume = False, business.renewal_stopped and pays and ending
            if not resume:
                business.renewal_stopped = False
    if not (cancel or resume):
        return
    async with database.tenant_session(tenant_id) as session:
        await _sync(session, tenant_id, provider)
        plan = await _paid(session)
        assert plan.provider_subscription_id  # noqa: S101 - `_paid` checked it
        if await is_closed(session) != cancel:
            return  # opened or closed meanwhile, which queued another of these
        await provider.set_cancelled(plan.provider_subscription_id, cancel)
        if resume:
            (await session.scalars(select(Tenant))).one().renewal_stopped = False
        await _sync(session, tenant_id, provider)
    log.info("renewal_stopped" if cancel else "renewal_resumed", tenant_id=str(tenant_id))


async def _sync(session: AsyncSession, tenant_id: UUID, provider: BillingProvider) -> str | None:
    """Copies the provider's current record. Returns the business's customer id, if it has one."""
    # Held while the provider is asked, so an older answer can't be written over a newer one.
    # Not a lock on the business's row: that would hold up its calls.
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"billing:{tenant_id}", 0)))
    )
    customer: str | None = await session.scalar(select(BillingAccount.customer_id))
    if customer is None:
        return None
    remote = await provider.subscription(customer)
    if remote is None:
        return customer
    if remote.tenant_id != str(tenant_id):
        log.error("billing_wrong_business", tenant_id=str(tenant_id))
        return customer
    await _apply(session, tenant_id, remote, datetime.now(UTC))
    return customer


async def _apply(
    session: AsyncSession, tenant_id: UUID, remote: PaidSubscription, now: datetime
) -> None:
    local = await session.scalar(
        select(Subscription).with_for_update().execution_options(populate_existing=True)
    )
    ended = remote.status == "ended"
    if local is None or local.provider_subscription_id != remote.id:
        if ended:
            return  # an old one, already replaced or removed
        if plans.paying(local):
            assert local  # noqa: S101 - `paying` is false for None
            await _settle(session, local, min(now, local.period_ends_at or now))
        await _begin(session, tenant_id, remote)
        log.info("subscription_started", tenant_id=str(tenant_id), plan=remote.plan_key)
        return

    old_end = local.period_ends_at or remote.period_starts_at
    renewed = local.period_starts_at is None or remote.period_starts_at > local.period_starts_at
    if local.status != "ended":
        if renewed:
            await _settle(session, local, old_end)
        elif ended:
            await _settle(session, local, min(remote.ends_at or now, old_end))

    if ended and local.status != "ended":
        await _write_owners(session, tenant_id, "ended", key=remote.id)
    declined = remote.status == "past_due" and local.status != "past_due"
    if declined:
        await _write_owners(session, tenant_id, "payment_failed", key=now.isoformat())
    positions = {p.key: p.position for p in await session.scalars(select(Plan))}

    # Every query is done by here: the row must not be saved half changed.
    if declined:
        local.past_due_since = now
    elif remote.status != "past_due":
        local.past_due_since = None
    local.status = remote.status
    # A smaller plan chosen during a period waits for the next one: this one is paid for.
    wanted = remote.plan_key if remote.plan_key in positions else local.plan_key
    if not renewed and positions[wanted] < positions[local.plan_key]:
        local.next_plan_key = wanted
    else:
        local.plan_key, local.next_plan_key = wanted, None
        local.price_cents = remote.price_cents
    local.started_at = remote.started_at
    local.period_starts_at = remote.period_starts_at
    local.period_ends_at = remote.period_ends_at
    local.ends_at = remote.ends_at


async def _begin(session: AsyncSession, tenant_id: UUID, remote: PaidSubscription) -> None:
    if await session.scalar(select(Plan.id).where(Plan.key == remote.plan_key)) is None:
        raise LookupError("the subscription names no plan of ours")
    values: dict[str, Any] = {
        "plan_key": remote.plan_key,
        "started_at": remote.started_at,
        "status": remote.status,
        "past_due_since": func.now() if remote.status == "past_due" else None,
        "provider_subscription_id": remote.id,
        "price_cents": remote.price_cents,
        "period_starts_at": remote.period_starts_at,
        "period_ends_at": remote.period_ends_at,
        "ends_at": remote.ends_at,
        "next_plan_key": None,
    }
    await session.execute(
        insert(Subscription)
        .values(tenant_id=tenant_id, **values)
        .on_conflict_do_update(
            index_elements=["tenant_id"], set_=values | {"updated_at": func.now()}
        )
        .execution_options(synchronize_session=False)
    )
    session.expire_all()


# Extra minutes


async def _settle(session: AsyncSession, local: Subscription, ends_at: datetime) -> None:
    """Notes that a period has ended, on the plan's terms at that moment. They are counted and
    charged a little later by a job."""
    plan = await _plan(session, local.plan_key)
    if plan.extra_minute_cents is None or local.period_starts_at is None:
        return
    charge_id = await session.scalar(
        insert(ExtraMinuteCharge)
        .values(
            tenant_id=local.tenant_id,
            provider_subscription_id=local.provider_subscription_id,
            period_starts_at=local.period_starts_at,
            period_ends_at=ends_at,
            included_minutes=plan.call_minutes,
            cap=local.extra_minutes_cap,
            minute_cents=plan.extra_minute_cents,
        )
        .on_conflict_do_nothing(constraint="uq_extra_minute_charges_period")
        .returning(ExtraMinuteCharge.id)
    )
    if charge_id is not None:
        await outbox.enqueue_billing(
            session,
            local.tenant_id,
            outbox.EXTRA_MINUTES,
            key=str(charge_id),
            payload={"charge_id": str(charge_id)},
            delay=COUNT_AFTER,
        )


async def charge_extra_minutes(
    database: Database, provider: BillingProvider, tenant_id: UUID, charge_id: UUID
) -> None:
    async with database.tenant_session(tenant_id) as session:
        charge = await session.get(ExtraMinuteCharge, charge_id, with_for_update=True)
        if charge is None or charge.status != "pending":
            return
        if charge.extra_minutes is None:
            used = await plans.call_minutes(session, charge.period_starts_at, charge.period_ends_at)
            extra = max(0, used - charge.included_minutes)
            # A call can run past the owner's limit. The owner still isn't charged past it.
            charge.extra_minutes = extra if charge.cap is None else min(extra, charge.cap)
        minutes = charge.extra_minutes
        if minutes == 0:
            charge.status = "nothing"
            return
        customer = await session.scalar(select(BillingAccount.customer_id))
        assert customer is not None  # noqa: S101 - it paid for the subscription
    last_day = charge.period_ends_at.astimezone(UTC)
    first_day = charge.period_starts_at.astimezone(UTC)
    item = await provider.charge_extra_minutes(
        charge_id=charge_id,
        customer_id=customer,
        subscription_id=charge.provider_subscription_id,
        minutes=minutes,
        minute_cents=charge.minute_cents,
        description=f"Extra call minutes, {first_day:%b} {first_day.day} to "
        f"{last_day:%b} {last_day.day}, {last_day.year}",
    )
    async with database.tenant_session(tenant_id) as session:
        await session.execute(
            update(ExtraMinuteCharge)
            .where(ExtraMinuteCharge.id == charge_id)
            .values(status="charged", provider_item_id=item)
        )
    log.info("extra_minutes_charged", tenant_id=str(tenant_id), minutes=minutes)


# The hourly check, and what owners are told


async def check(database: Database, provider: BillingProvider | None, tenant_id: UUID) -> None:
    """Warns about allowances nearly used, and catches up if a notice never came."""
    async with database.tenant_session(tenant_id) as session:
        found = await plans.overview(session)
        if found.plan and found.standing in plans.WORKING:
            for kind, used, included in (
                ("minutes", found.usage.call_minutes, found.plan.call_minutes),
                ("chats", found.usage.chats, found.plan.chats),
            ):
                level = next((n for n in WARN_AT if included and used * 100 >= included * n), None)
                if level:
                    await _write_owners(
                        session,
                        tenant_id,
                        "usage",
                        key=f"{found.usage.starts_at.isoformat()}:{kind}:{included}:{level}",
                        kind=kind,
                        level=level,
                    )
    if provider and found.pays:
        await sync(database, provider, tenant_id)
    async with database.tenant_session(tenant_id) as session:
        now = await plans.overview(session)
        # Told once: the finished email's record sees to that, but it isn't kept for good.
        if (
            now.standing == "unpaid"
            and now.works_until
            and datetime.now(UTC) - now.works_until < outbox.KEEP_FINISHED / 2
        ):
            await _write_owners(session, tenant_id, "paused", key=now.works_until.isoformat())


async def _write_owners(
    session: AsyncSession, tenant_id: UUID, letter: Letter, *, key: str, **details: str | int
) -> None:
    owners = await session.scalars(
        select(User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.role == "owner", Membership.status == "active", User.status == "active")
    )
    for user_id in owners.all():
        await outbox.enqueue_billing(
            session,
            tenant_id,
            outbox.BILLING_EMAIL,
            key=f"{letter}:{key}:{user_id}",
            payload={"letter": letter, "user_id": str(user_id), **details},
        )


async def send_email(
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
        name = await session.scalar(select(BusinessProfile.display_name))
        found = await plans.overview(session)
        shut = await is_closed(session)  # its owners were told about that, and what it means
    written = (
        None
        if shut
        else _letter(payload, found, " ".join((name or "Your business").split()), origin + PAGE)
    )
    if email is None or written is None:
        log.info("billing_email_skipped", letter=payload["letter"])
        return
    subject, body = written
    await mailer.send(
        to=email, subject=subject, text=body, idempotency_key=f"billing-{tenant_id}-{event_id}"
    )
    log.info("billing_email_sent", letter=payload["letter"])


def _letter(
    payload: dict[str, Any], found: plans.Overview, business: str, page: str
) -> tuple[str, str] | None:
    """None when it is no longer true, for example because the card has since been updated."""
    letter: Letter = payload["letter"]
    messages = "Callers can still leave a message, and your records are kept."
    if letter == "payment_failed":
        if found.standing != "past_due" or found.works_until is None:
            return None
        day = f"{found.works_until:%B} {found.works_until.day}"
        return (
            "Your payment didn't go through",
            f"The latest payment for {business} was declined.\n\n"
            f"Everything keeps working until {day}. After that, live call answering and chats "
            f"pause until the payment goes through. {messages}\n\n"
            f"Update your card here:\n\n{page}",
        )
    if letter == "paused":
        if found.standing != "unpaid":
            return None
        return (
            "Your assistant is paused",
            f"The payment for {business} still hasn't gone through, so live call answering and "
            f"chats are paused. {messages}\n\n"
            f"Update your card to turn them back on:\n\n{page}",
        )
    if letter == "ended":
        if found.standing != "ended":
            return None
        return (
            "Your subscription has ended",
            f"The subscription for {business} has ended, so live call answering and chats have "
            f"stopped. {messages}\n\nChoose a plan to start again:\n\n{page}",
        )
    if found.plan is None or found.standing not in plans.WORKING:
        return None
    minutes = payload["kind"] == "minutes"
    used = found.usage.call_minutes if minutes else found.usage.chats
    included = found.plan.call_minutes if minutes else found.plan.chats
    if used * 100 < included * payload["level"]:
        return None  # a bigger plan or a new period since
    what = "call minutes" if minutes else "chats"
    renews = f"{found.usage.ends_at:%B} {found.usage.ends_at.day}"
    everything = payload["level"] == 100
    lines = [
        f"{business} has used {used:,} of the {included:,} {what} in its {found.plan.name} plan. "
        f"The allowance starts again on {renews} (UTC)."
    ]
    if minutes:
        lines.append(_past_the_minutes(found, everything))
    elif everything:
        lines.append("Chatting from the dashboard has stopped until then. Calls aren't affected.")
    else:
        lines.append("Once they are used, chatting from the dashboard stops until then.")
    lines.append(f"See your usage or change your plan:\n\n{page}")
    subject = f"You've used all your {what}" if everything else f"You've used most of your {what}"
    return subject, "\n\n".join(lines)


def _past_the_minutes(found: plans.Overview, everything: bool) -> str:
    assert found.plan and found.subscription  # noqa: S101 - the caller checked the plan
    cap, cents = found.subscription.extra_minutes_cap, found.plan.extra_minute_cents or 0
    if cap == 0:
        return (
            "Callers are now asked to leave a message, because you allow no extra minutes."
            if everything
            else "After that, callers are asked to leave a message: you allow no extra minutes."
        )
    text = "Calls are still answered" if everything else "After that, calls are still answered"
    if found.pays:
        text += f", at ${cents / 100:.2f} for each extra minute"
    if cap is not None:
        text += f", up to your limit of {cap:,}. Past it, callers are asked to leave a message"
    return text + "."
