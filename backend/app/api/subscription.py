from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.fields import Input
from app.auth import rate_limit
from app.auth.dependencies import AppSettings, Limiter
from app.auth.tenancy import CurrentBusiness
from app.errors import AppError
from app.integrations.ports import BillingError, BillingProvider
from app.models import Plan as PlanModel
from app.services import payments
from app.services import plans as service

router = APIRouter(prefix="/subscription", tags=["subscription"])


class FromService(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Plan(FromService):
    key: str
    name: str
    price_cents: int = Field(description="A month, in US dollars, for a new subscription")
    call_minutes: int = Field(description="Included each month; 0 means no live calls")
    chats: int = Field(description="Questions to the assistant from the dashboard, each month")
    extra_minute_cents: int | None = Field(description="For each call minute past the allowance")
    more_businesses: bool = Field(
        description="Whether its owner may add another business, on a plan of its own"
    )
    automations: bool = Field(description="Whether it includes automations")
    supplies: bool = Field(description="Whether it includes supply lists and orders")
    quickbooks: bool = Field(
        description="Whether invoices can be copied to QuickBooks; false while this site can't"
    )
    zapier: bool = Field(
        description="Whether it can be connected to Zapier; false while this site can't"
    )
    outbound_calls: bool = Field(
        description="Whether the assistant can call customers; false while this site can't"
    )
    colleagues: bool = Field(description="Whether its owner can invite other people")
    newsletter_emails: int = Field(
        description="Emails of newsletters and flyers each month, one for each person; 0 for none"
    )


def present_plan(plan: PlanModel, request: Request) -> Plan:
    """What a plan offers on this site: never a service that nobody can connect here yet."""
    resources = request.app.state.resources
    books = resources.quickbooks
    ready = books is not None and books.books.mode != "sandbox"  # test companies are no offer
    return Plan.model_validate(plan).model_copy(
        update={
            "quickbooks": plan.quickbooks and ready,
            "zapier": plan.zapier and resources.zapier is not None,
            "outbound_calls": plan.outbound_calls and resources.outbound,
        }
    )


class Usage(FromService):
    starts_at: datetime
    ends_at: datetime
    call_minutes: int = Field(description="Total length of the period's calls, rounded up once")
    chats: int


class Subscription(BaseModel):
    plan: Plan | None = Field(description="None: only the site's safety limits apply")
    usage: Usage = Field(description="This period, or the calendar month (UTC) without a plan")
    plans: list[Plan] = Field(description="Every plan, cheapest first")
    payments: Literal["off", "mock", "test", "live"] = Field(
        description="Whether plans can be paid for here; only `live` takes real money"
    )
    standing: service.Standing = Field(
        description="ok and past_due work as usual; the others have no live calls or chats"
    )
    pays: bool = Field(description="False for a plan the site's operator gave")
    price_cents: int | None = Field(description="What it pays a month; the plan may cost more now")
    works_until: datetime | None = Field(
        description="After a declined payment: when live calls and chats stop, or stopped"
    )
    ends_at: datetime | None = Field(description="When a cancelled subscription stops, or stopped")
    next_plan: str | None = Field(description="Key of the smaller plan that starts next period")
    extra_minutes_cap: int | None = Field(
        description="Extra minutes a period, after which callers leave a message; null for no limit"
    )


class Choice(Input):
    plan: Annotated[str, Field(max_length=50)]


class Cap(Input):
    minutes: Annotated[int, Field(ge=0, le=100_000, strict=True)] | None


class Cost(BaseModel):
    due_now_cents: int


class Link(BaseModel):
    url: str


def get_billing(request: Request) -> BillingProvider:
    provider: BillingProvider | None = request.app.state.resources.billing
    if provider is None:
        raise AppError(409, "payments_off", "Paying for a plan isn't available yet.")
    return provider


Billing = Annotated[BillingProvider, Depends(get_billing)]


async def _limited(current: CurrentBusiness, limiter: Limiter) -> None:
    await limiter.hit(rate_limit.BILLING, str(current.user_id))


LIMITED = [Depends(_limited)]


async def _present(current: CurrentBusiness, request: Request) -> Subscription:
    async with current.open("admin") as access:
        found = await service.overview(access.session)
    provider: BillingProvider | None = request.app.state.resources.billing
    row = found.subscription
    return Subscription(
        plan=present_plan(found.plan, request) if found.plan else None,
        usage=Usage.model_validate(found.usage),
        plans=[present_plan(p, request) for p in found.plans],
        payments=provider.mode if provider else "off",
        standing=found.standing,
        pays=found.pays,
        price_cents=row.price_cents if row else None,
        works_until=found.works_until,
        ends_at=row.ends_at if row else None,
        next_plan=row.next_plan_key if row else None,
        extra_minutes_cap=row.extra_minutes_cap if row else None,
    )


@router.get("")
async def get_subscription(current: CurrentBusiness, request: Request) -> Subscription:
    return await _present(current, request)


@router.post("/checkout", dependencies=LIMITED)
async def start_checkout(
    body: Choice, current: CurrentBusiness, provider: Billing, settings: AppSettings
) -> Link:
    """The provider's payment page. The plan starts once it is paid there."""
    try:
        url = await payments.start_checkout(current, provider, body.plan, settings.origin)
    except BillingError as error:
        raise payments.refusal(error) from error
    return Link(url=url)


@router.post("/refresh", dependencies=LIMITED)
async def refresh(current: CurrentBusiness, provider: Billing, request: Request) -> Subscription:
    """Asks the provider now, for someone just back from its payment page."""
    try:
        await payments.refresh(current, provider)
    except BillingError as error:
        raise payments.refusal(error) from error
    return await _present(current, request)


@router.post("/upgrade-cost", dependencies=LIMITED)
async def upgrade_cost(body: Choice, current: CurrentBusiness, provider: Billing) -> Cost:
    try:
        async with current.open("owner") as access:
            return Cost(due_now_cents=await payments.upgrade_cost(access, provider, body.plan))
    except BillingError as error:
        raise payments.refusal(error) from error


@router.post("/change", dependencies=LIMITED)
async def change_plan(
    body: Choice, current: CurrentBusiness, provider: Billing, request: Request
) -> Subscription:
    """A bigger plan starts and is paid now; a smaller one starts next period."""
    try:
        async with current.open("owner") as access:
            await payments.change_plan(access, provider, body.plan)
    except BillingError as error:
        raise payments.refusal(error) from error
    return await _present(current, request)


@router.post("/cancel", dependencies=LIMITED)
async def cancel(current: CurrentBusiness, provider: Billing, request: Request) -> Subscription:
    """At the end of the period already paid for."""
    return await _set_cancelled(current, provider, request, True)


@router.post("/resume", dependencies=LIMITED)
async def resume(current: CurrentBusiness, provider: Billing, request: Request) -> Subscription:
    return await _set_cancelled(current, provider, request, False)


async def _set_cancelled(
    current: CurrentBusiness, provider: Billing, request: Request, cancelled: bool
) -> Subscription:
    try:
        async with current.open("owner") as access:
            await payments.set_cancelled(access, provider, cancelled)
    except BillingError as error:
        raise payments.refusal(error) from error
    return await _present(current, request)


@router.post("/portal", dependencies=LIMITED)
async def portal(current: CurrentBusiness, provider: Billing, settings: AppSettings) -> Link:
    """The provider's page for the card and invoices."""
    try:
        async with current.open("owner") as access:
            return Link(url=await payments.portal(access, provider, settings.origin))
    except BillingError as error:
        raise payments.refusal(error) from error


@router.put("/extra-minutes-cap")
async def set_extra_minutes_cap(
    body: Cap, current: CurrentBusiness, request: Request
) -> Subscription:
    async with current.open("owner") as access:
        await payments.set_extra_minutes_cap(access, body.minutes)
    return await _present(current, request)
