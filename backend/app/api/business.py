from datetime import date, time
from typing import Annotated, ClassVar, Self
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.api.fields import (
    Changes,
    ClockTime,
    Input,
    Name,
    OptionalEmail,
    OptionalName,
    OptionalPhone,
    OptionalText,
    OptionalWebsite,
    TimeZone,
)
from app.auth import rate_limit
from app.auth import service as accounts
from app.auth.dependencies import AppDatabase, CurrentUser, Limiter
from app.auth.tenancy import CurrentBusiness
from app.errors import AppError
from app.services import business, demo, plans

router = APIRouter(tags=["business"])


class SuggestedService(BaseModel):
    name: str
    description: str


class Template(BaseModel):
    key: str
    name: str
    summary: str
    services: list[SuggestedService]
    questions: list[str]
    intake_questions: list[str] = Field(
        description="What the assistant asks callers from the start"
    )
    emergency: str | None = Field(description="What counts as an emergency from the start")
    style: str | None = Field(description="How the assistant is told to speak from the start")
    buffer_minutes: int = Field(description="Kept free after each appointment from the start")
    booking_days_ahead: int = Field(description="How far ahead can be booked from the start")


class NewBusiness(Input):
    name: Name
    industry_key: str
    timezone: TimeZone


class CreatedBusiness(BaseModel):
    id: UUID


class Address(Input):
    street: OptionalName = None
    unit: OptionalName = None
    city: OptionalName = None
    region: OptionalName = None
    postal_code: OptionalName = None
    country: OptionalName = None


class Policies(Input):
    """What the assistant may tell customers about how the business works."""

    appointments: OptionalText = None
    cancellation: OptionalText = None
    refund: OptionalText = None
    payment: OptionalText = None


class Hours(Input):
    """Closing at or before opening means closing the next day. 00:00 to 00:00 is all day."""

    model_config = ConfigDict(from_attributes=True)

    weekday: Annotated[int, Field(ge=0, le=6, description="0 is Monday")]
    opens_at: ClockTime
    closes_at: ClockTime


class Closure(Input):
    model_config = ConfigDict(from_attributes=True)

    starts_on: date
    ends_on: date
    reason: OptionalName = None

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.ends_on < self.starts_on:
            raise ValueError("the last day can't be before the first")
        return self


def _briefing_time(value: time) -> time:
    if not time(4) <= value <= time(12) or value.minute not in (0, 30):
        raise ValueError("choose a time on the hour or half hour, from 4:00 AM to noon")
    return value


class Profile(BaseModel):
    display_name: str
    legal_name: str | None
    industry_key: str | None
    phone: str | None
    email: str | None
    website: str | None
    address: Address
    timezone: str
    description: str | None
    service_areas: list[str]
    policies: Policies
    emergency_procedure: str | None
    call_transcript_days: int = Field(description="Days what callers said is kept")
    email_silent_calls: bool = Field(
        description="Email the owners about calls where the caller said nothing"
    )
    briefing_at: time | None = Field(
        description="When the owners' morning email goes out, in the business's time zone; "
        "null for none"
    )
    hours: list[Hours]
    closures: list[Closure]
    version: int


class ProfileChanges(Changes):
    not_null: ClassVar = frozenset(
        {
            "display_name",
            "timezone",
            "address",
            "service_areas",
            "policies",
            "hours",
            "closures",
            "call_transcript_days",
            "email_silent_calls",
        }
    )

    version: int = Field(description="The version these changes were made to")
    display_name: Name | None = None
    legal_name: OptionalName = None
    industry_key: str | None = None
    phone: OptionalPhone = None
    email: OptionalEmail = None
    website: OptionalWebsite = None
    address: Address | None = None
    timezone: TimeZone | None = None
    description: OptionalText = None
    service_areas: Annotated[list[Name], Field(max_length=50)] | None = None
    policies: Policies | None = None
    emergency_procedure: OptionalText = None
    call_transcript_days: Annotated[int, Field(ge=1, le=365)] | None = None
    email_silent_calls: StrictBool | None = None
    briefing_at: Annotated[ClockTime, AfterValidator(_briefing_time)] | None = None
    hours: Annotated[list[Hours], Field(max_length=70)] | None = None
    closures: Annotated[list[Closure], Field(max_length=100)] | None = None


def present(profile: business.Profile) -> Profile:
    details = profile.details
    return Profile(
        display_name=details.display_name,
        legal_name=details.legal_name,
        industry_key=details.industry_key,
        phone=details.phone,
        email=details.email,
        website=details.website,
        address=Address.model_validate(details.address or {}),
        timezone=details.timezone,
        description=details.description,
        service_areas=details.service_areas,
        policies=Policies.model_validate(details.policies),
        emergency_procedure=details.emergency_procedure,
        call_transcript_days=details.call_transcript_days,
        email_silent_calls=details.email_silent_calls,
        briefing_at=details.briefing_at,
        hours=[Hours.model_validate(h) for h in profile.hours],
        closures=[Closure.model_validate(c) for c in profile.closures],
        version=details.version,
    )


@router.get("/industry-templates")
async def industry_templates(user: CurrentUser, database: AppDatabase) -> list[Template]:
    return [
        Template(
            key=t.key,
            name=t.name,
            summary=t.content["summary"],
            services=t.content["services"],
            questions=t.content["faqs"],
            intake_questions=t.content.get("intake", []),
            emergency=t.content.get("emergency"),
            style=t.content.get("style"),
            buffer_minutes=t.content.get("buffer_minutes", 0),
            booking_days_ahead=t.content.get("booking_days_ahead", 30),
        )
        for t in await business.list_templates(database)
    ]


class MayAdd(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    allowed: bool
    plans: list[str] = Field(description="Names of the plans that allow more than one business")


async def _may_add(request: Request, database: AppDatabase, user: CurrentUser) -> plans.MayAdd:
    if request.app.state.resources.billing is None:
        return plans.MayAdd(True, [])  # nobody can buy a plan, so none is asked for
    _, businesses = await accounts.account(database, user.user_id)
    # One being deleted doesn't count: its owner may be starting again.
    owned = [
        b for b in businesses if b.role == "owner" and not b.is_demo and b.status != "deleting"
    ]
    working = [b.id for b in owned if b.status != "suspended"]
    return await plans.may_add_business(database, [b.id for b in owned], working)


@router.get("/tenants/may-add")
async def may_add_business(request: Request, user: CurrentUser, database: AppDatabase) -> MayAdd:
    return MayAdd.model_validate(await _may_add(request, database, user))


@router.post("/tenants", status_code=201)
async def create_business(
    body: NewBusiness, request: Request, user: CurrentUser, database: AppDatabase, limiter: Limiter
) -> CreatedBusiness:
    # Signing in already requires a confirmed email address.
    await limiter.hit(rate_limit.CREATE_BUSINESS, str(user.user_id))
    may = await _may_add(request, database, user)
    if not may.allowed:
        raise AppError(
            402,
            "plan_one_business",
            f"Adding another business comes with {plans.named(may.plans)}.",
        )
    tenant_id = await business.create(
        database,
        user_id=user.user_id,
        name=body.name,
        template_key=body.industry_key,
        timezone=body.timezone,
        # A demo needs no plan. Nor does a business from before payments were switched on.
        plan_required=request.app.state.resources.billing is not None,
        request_id=getattr(request.state, "request_id", None),
    )
    return CreatedBusiness(id=tenant_id)


@router.post("/tenants/demo", status_code=201)
async def create_demo_business(
    request: Request, user: CurrentUser, database: AppDatabase, limiter: Limiter
) -> CreatedBusiness:
    """A fictional business to explore, already filled in."""
    await limiter.hit(rate_limit.CREATE_BUSINESS, str(user.user_id))
    request_id = getattr(request.state, "request_id", None)
    return CreatedBusiness(
        id=await demo.create(database, user_id=user.user_id, request_id=request_id)
    )


@router.get("/business-profile")
async def get_profile(current: CurrentBusiness) -> Profile:
    async with current.open("member") as access:
        return present(await business.get_profile(access))


@router.patch("/business-profile")
async def update_profile(body: ProfileChanges, current: CurrentBusiness) -> Profile:
    details = body.sent()
    for name in ("version", "hours", "closures"):
        details.pop(name, None)
    for name in ("address", "policies"):
        if name in details:
            details[name] = details[name].model_dump(exclude_none=True)
    async with current.open("admin") as access:
        return present(
            await business.update_profile(
                access,
                version=body.version,
                details=details,
                hours=None
                if body.hours is None
                else [(h.weekday, h.opens_at, h.closes_at) for h in body.hours],
                closures=None
                if body.closures is None
                else [(c.starts_on, c.ends_on, c.reason) for c in body.closures],
            )
        )
