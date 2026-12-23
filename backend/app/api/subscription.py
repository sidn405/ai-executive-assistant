from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.auth.tenancy import CurrentBusiness
from app.services import plans as service

router = APIRouter(prefix="/subscription", tags=["subscription"])


class FromService(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Plan(FromService):
    key: str
    name: str
    price_cents: int = Field(description="A month, in US dollars")
    call_minutes: int = Field(description="Included each month; 0 means no live calls")
    chats: int = Field(description="Questions to the assistant from the dashboard, each month")
    extra_minute_cents: int | None = Field(description="For each call minute past the allowance")


class Usage(FromService):
    starts_at: datetime
    ends_at: datetime
    call_minutes: int = Field(description="Total length of the period's calls, rounded up once")
    chats: int


class Subscription(FromService):
    plan: Plan | None = Field(description="None: only the site's safety limits apply")
    usage: Usage = Field(description="This period, or the calendar month (UTC) without a plan")
    plans: list[Plan] = Field(description="Every plan, cheapest first")


@router.get("")
async def get_subscription(current: CurrentBusiness) -> Subscription:
    async with current.open("admin") as access:
        return Subscription.model_validate(await service.overview(access.session))
