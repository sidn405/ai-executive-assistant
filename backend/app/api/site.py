"""What the public pages show. No sign-in: nothing here is about any business."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app import legal
from app.api.subscription import Plan, present_plan
from app.auth.dependencies import AppDatabase, AppSettings
from app.config import TERMS_VERSION
from app.integrations.ports import BillingProvider
from app.services import plans

router = APIRouter(prefix="/site", tags=["site"])


class Contact(BaseModel):
    name: str
    address: str
    email: str


class Site(BaseModel):
    plans: list[Plan] = Field(description="Every plan, cheapest first, as stored now")
    payments: Literal["off", "mock", "test", "live"] = Field(
        description="Only `live` takes real cards; the page says so for the others"
    )
    contact: Contact | None = Field(description="Who runs the site, once that is set")
    terms_version: str = Field(description="What someone who makes an account agrees to")


class LegalPage(BaseModel):
    title: str
    version: str = Field(description="The day it was written")
    draft: bool = Field(description="The owner of the site hasn't approved this version yet")
    text: str = Field(description="Headings, lists, tables, links and bold, in Markdown")


@router.get("")
async def get_site(database: AppDatabase, settings: AppSettings, request: Request) -> Site:
    provider: BillingProvider | None = request.app.state.resources.billing
    async with database.system_session() as session:
        found = [present_plan(p, request) for p in await plans.every_plan(session)]
    runs = legal.operator(settings)
    return Site(
        plans=found,
        payments=provider.mode if provider else "off",
        contact=Contact(name=runs.name, address=runs.address, email=runs.email) if runs else None,
        terms_version=TERMS_VERSION,
    )


@router.get("/pages/{page}")
async def get_page(page: legal.Page, settings: AppSettings) -> LegalPage:
    return LegalPage(
        title=legal.TITLES[page],
        version=TERMS_VERSION,
        draft=settings.terms_are_draft,
        text=legal.read(page, settings),
    )
