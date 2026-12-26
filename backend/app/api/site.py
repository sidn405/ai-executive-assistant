"""What the public home page shows. No sign-in: nothing here is about any business."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.subscription import Plan, present_plan
from app.auth.dependencies import AppDatabase
from app.integrations.ports import BillingProvider
from app.services import plans

router = APIRouter(prefix="/site", tags=["site"])


class Site(BaseModel):
    plans: list[Plan] = Field(description="Every plan, cheapest first, as stored now")
    payments: Literal["off", "mock", "test", "live"] = Field(
        description="Only `live` takes real cards; the page says so for the others"
    )


@router.get("")
async def get_site(database: AppDatabase, request: Request) -> Site:
    provider: BillingProvider | None = request.app.state.resources.billing
    async with database.system_session() as session:
        found = [present_plan(p, request) for p in await plans.every_plan(session)]
    return Site(plans=found, payments=provider.mode if provider else "off")
