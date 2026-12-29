"""For the site's operator only. Anyone else gets the answer for a page that doesn't exist."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool, StringConstraints

from app.api.auth import Password
from app.api.newsletters import Pause
from app.api.subscription import FromService, Usage
from app.api.subscription import Plan as PublicPlan
from app.auth.dependencies import AppDatabase, AppSettings, CurrentUser, Limiter
from app.database import Database
from app.errors import AppError
from app.integrations.ports import BillingProvider
from app.services import leaving, newsletter_delivery
from app.services import plans as plan_service
from app.services import platform as service
from app.services.spending import Limits

router = APIRouter(prefix="/platform-admin", tags=["platform admin"])

Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{6}$")]
Reason = Annotated[str, StringConstraints(min_length=1, max_length=400)]


async def require_operator(
    user: CurrentUser, database: AppDatabase, settings: AppSettings
) -> service.Operator:
    operator = await service.find_operator(
        database, settings, user_id=user.user_id, session_id=user.session_id
    )
    if operator is None:
        raise AppError(404, "not_found", "Not found.")
    return operator


Operator = Annotated[service.Operator, Depends(require_operator)]


async def require_unlocked(operator: Operator) -> service.Operator:
    if operator.unlocked_until is None:
        raise AppError(403, "admin_locked", "Enter your password and code to open the admin page.")
    return operator


Unlocked = Annotated[service.Operator, Depends(require_unlocked)]


class Unlock(BaseModel):
    password: Password
    code: Code


class Lock(BaseModel):
    unlocked_until: datetime | None


class AdminPlan(PublicPlan):
    daily_ai_limit_micros: int = Field(description="The most Claude may cost a business in a day")


class ListedBusiness(FromService):
    id: UUID
    name: str
    status: str
    is_demo: bool
    created_at: datetime
    plan_key: str | None
    plan_status: Literal["active", "past_due", "ended"] | None
    pays: bool = Field(description="Through the payment provider; false for a plan you gave")
    period_starts_at: datetime
    call_minutes: int
    chats: int
    month_cost_micros: int = Field(description="Claude's cost this calendar month (UTC)")
    newsletters_paused: bool


class Board(BaseModel):
    businesses: list[ListedBusiness]
    plans: list[AdminPlan]
    spent_today_micros: int
    daily_limit_micros: int = Field(description="The site's limit for every business together")
    payments: Literal["off", "mock", "test", "live"] = Field(
        description="Only `live` takes real money"
    )
    newsletter_tracking: bool = Field(
        description="Whether bounces and spam complaints are being reported to the site"
    )


class Owner(FromService):
    full_name: str
    email: str


class MonthCost(FromService):
    month: date
    cost_micros: int


class Change(FromService):
    at: datetime
    action: str
    reason: str | None


class BusinessDetails(FromService):
    id: UUID
    name: str
    status: str
    is_demo: bool
    created_at: datetime
    suspended_at: datetime | None
    erase_after: datetime | None = Field(description="Set while its owner is deleting it")
    plan: AdminPlan | None
    standing: plan_service.Standing
    pays: bool
    usage: Usage
    owners: list[Owner]
    numbers: list[str] = Field(description="Last four digits only")
    costs: list[MonthCost]
    changes: list[Change]
    newsletter_pause: Pause | None


class Why(BaseModel):
    reason: Reason


class PlanChoice(BaseModel):
    plan: str | None
    reason: Reason


class PlanValues(BaseModel):
    price_cents: int = Field(ge=0, le=1_000_000, strict=True)
    call_minutes: int = Field(ge=0, le=100_000, strict=True)
    chats: int = Field(ge=0, le=100_000, strict=True)
    extra_minute_cents: int | None = Field(ge=1, le=10_000, strict=True)
    daily_ai_limit_micros: int = Field(ge=100_000, le=1_000_000_000, strict=True)
    newsletter_emails: int = Field(ge=0, le=1_000_000, strict=True)
    more_businesses: StrictBool
    automations: StrictBool
    supplies: StrictBool
    quickbooks: StrictBool
    zapier: StrictBool
    outbound_calls: StrictBool
    colleagues: StrictBool
    reason: Reason


class LogEntry(FromService):
    id: UUID
    created_at: datetime
    action: str
    business_id: UUID | None
    reason: str | None
    changes: dict[str, Any] | None


@router.get("/lock")
async def get_lock(operator: Operator) -> Lock:
    return Lock(unlocked_until=operator.unlocked_until)


@router.post("/unlock")
async def unlock(
    body: Unlock,
    operator: Operator,
    database: AppDatabase,
    settings: AppSettings,
    limiter: Limiter,
) -> Lock:
    until = await service.unlock(
        database, settings, limiter, operator, password=body.password, code=body.code
    )
    return Lock(unlocked_until=until)


@router.post("/lock", status_code=204)
async def lock(operator: Operator, database: AppDatabase) -> None:
    await service.lock(database, operator)


@router.get("/businesses")
async def businesses(
    operator: Unlocked, database: AppDatabase, settings: AppSettings, request: Request
) -> Board:
    billing: BillingProvider | None = request.app.state.resources.billing
    found = await service.board(database, operator)
    return Board(
        businesses=[ListedBusiness.model_validate(b) for b in found.businesses],
        plans=[AdminPlan.model_validate(p) for p in found.plans],
        spent_today_micros=found.spent_today_micros,
        daily_limit_micros=Limits.from_settings(settings).platform_micros,
        payments=billing.mode if billing else "off",
        newsletter_tracking=request.app.state.resources.mail_notices is not None,
    )


@router.post("/businesses/{business_id}/view")
async def view(
    business_id: UUID, body: Why, operator: Unlocked, database: AppDatabase
) -> BusinessDetails:
    """Not a GET: the reason is part of the request, and each look is recorded."""
    return BusinessDetails.model_validate(
        await service.details(database, operator, business_id, body.reason)
    )


@router.put("/businesses/{business_id}/plan", status_code=204)
async def set_plan(
    business_id: UUID,
    body: PlanChoice,
    request: Request,
    operator: Unlocked,
    database: AppDatabase,
) -> None:
    await plan_service.set_plan(
        database,
        tenant_id=business_id,
        plan_key=body.plan,
        reason=body.reason,
        operator_id=operator.user_id,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/businesses/{business_id}/resume-newsletters", status_code=204)
async def resume_newsletters(
    business_id: UUID, body: Why, request: Request, operator: Unlocked, database: AppDatabase
) -> None:
    """Ends a pause. `409 not_paused` if there is none."""
    await newsletter_delivery.resume(
        database,
        tenant_id=business_id,
        reason=body.reason,
        operator_id=operator.user_id,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/businesses/{business_id}/suspend", status_code=204)
async def suspend(
    business_id: UUID, body: Why, request: Request, operator: Unlocked, database: AppDatabase
) -> None:
    """It stops working until it is reinstated. Its owners are told, but not the reason."""
    await _set_suspended(business_id, body, request, operator, database, suspended=True)


@router.post("/businesses/{business_id}/reinstate", status_code=204)
async def reinstate(
    business_id: UUID, body: Why, request: Request, operator: Unlocked, database: AppDatabase
) -> None:
    await _set_suspended(business_id, body, request, operator, database, suspended=False)


async def _set_suspended(
    business_id: UUID,
    body: Why,
    request: Request,
    operator: service.Operator,
    database: Database,
    *,
    suspended: bool,
) -> None:
    await leaving.set_suspended(
        database,
        tenant_id=business_id,
        suspended=suspended,
        reason=body.reason,
        operator_id=operator.user_id,
        request_id=getattr(request.state, "request_id", None),
    )


@router.put("/plans/{key}", status_code=204)
async def change_plan(
    key: str, body: PlanValues, operator: Unlocked, database: AppDatabase
) -> None:
    await service.change_plan(
        database, operator, key, body.model_dump(exclude={"reason"}), body.reason
    )


@router.get("/log")
async def access_log(operator: Unlocked, database: AppDatabase) -> list[LogEntry]:
    return [LogEntry.model_validate(entry) for entry in await service.access_log(database)]
