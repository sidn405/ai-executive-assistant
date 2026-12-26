"""The Integrations page: what is connected, and connecting QuickBooks and Zapier. Owners and admins
see it; only an owner connects or disconnects, since each opens the business's records."""

from datetime import datetime
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.auth import rate_limit
from app.auth.dependencies import AppSettings, CurrentUser, Limiter
from app.auth.tenancy import Access, CurrentBusiness, SelectedBusiness
from app.errors import AppError
from app.integrations.zapier import Zapier as ZapierApp
from app.models import CalendarConnection, PhoneNumber
from app.services import plans, quickbooks, zapier
from app.services.integration_events import ZapierEvent
from app.services.quickbooks import Problem, QuickBooksAccess

router = APIRouter(prefix="/integrations", tags=["integrations"])

NONCE_COOKIE = "vea_quickbooks_sign_in"
COOKIE_PATH = "/api/v1/integrations/quickbooks"


class FailedInvoice(BaseModel):
    document_id: UUID
    number: str | None
    problem: Problem
    code: str | None = Field(description="QuickBooks' own number for it")


class QuickBooks(BaseModel):
    included: bool = Field(description="Whether the business's plan has it")
    plans: list[str] = Field(description="Names of the plans that do")
    mode: Literal["off", "mock", "sandbox", "live"] = Field(
        description="off: not set up on this site. Only `live` reaches real books"
    )
    connected: bool
    company_name: str | None
    connected_at: datetime | None
    last_sent_at: datetime | None
    problem: Literal["signed_out"] | None
    waiting: int = Field(description="Invoices, or changes to them, not there yet")
    failed: list[FailedInvoice] = Field(description="The latest 20")
    failures: int


class Zapier(BaseModel):
    included: bool
    plans: list[str]
    app_url: str | None = Field(description="Where to add the app in Zapier; null: not set up here")
    connected: bool = Field(description="Whether there is a key")
    key_ending: str | None
    created_at: datetime | None
    last_used_at: datetime | None = Field(description="Null: made, but Zapier hasn't used it yet")
    events: list[ZapierEvent] = Field(description="What it is told of: one for each Zap turned on")


class Integrations(BaseModel):
    quickbooks: QuickBooks
    zapier: Zapier
    calendars: int = Field(description="Calendar accounts connected")
    calendar_problems: int
    phone_numbers: int


class Link(BaseModel):
    url: str = Field(description="Send the browser here")


class ZapierKey(BaseModel):
    key: str = Field(description="Shown this once: only its hash is kept")


def _plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


def _quickbooks(request: Request) -> QuickBooksAccess | None:
    found: QuickBooksAccess | None = request.app.state.resources.quickbooks
    return found


def _set_up(request: Request) -> QuickBooksAccess:
    found = _quickbooks(request)
    if found is None:
        raise AppError(409, "quickbooks_not_set_up", "QuickBooks isn't set up on this site yet.")
    return found


async def _present(access: Access, request: Request) -> Integrations:
    session, on = access.session, _plans_on(request)
    books = _quickbooks(request)
    has = await plans.includes(session, "quickbooks", plans_on=on)
    found = await quickbooks.status(access, books)
    c = found.connection
    zap_has = await plans.includes(session, "zapier", plans_on=on)
    zap = await zapier.status(access)
    app: ZapierApp | None = request.app.state.resources.zapier
    calendars = (await session.scalars(select(CalendarConnection.problem))).all()
    return Integrations(
        quickbooks=QuickBooks(
            included=has.allowed,
            plans=has.plans,
            mode=books.books.mode if books else "off",
            connected=c is not None,
            company_name=c.company_name if c else None,
            connected_at=c.connected_at if c else None,
            last_sent_at=c.last_sent_at if c else None,
            problem="signed_out" if c and c.problem else None,
            waiting=found.waiting,
            failed=[FailedInvoice.model_validate(f, from_attributes=True) for f in found.failed],
            failures=found.failures,
        ),
        zapier=Zapier(
            included=zap_has.allowed,
            plans=zap_has.plans,
            app_url=app.app_url if app else None,
            connected=zap.connection is not None,
            key_ending=zap.connection.key_ending if zap.connection else None,
            created_at=zap.connection.created_at if zap.connection else None,
            last_used_at=zap.connection.last_used_at if zap.connection else None,
            events=list(zap.events),
        ),
        calendars=len(calendars),
        calendar_problems=sum(p is not None for p in calendars),
        phone_numbers=await session.scalar(
            select(func.count()).select_from(PhoneNumber).where(PhoneNumber.status == "active")
        )
        or 0,
    )


@router.get("")
async def get_integrations(current: CurrentBusiness, request: Request) -> Integrations:
    async with current.open("admin") as access:
        return await _present(access, request)


def _redirect_uri(settings: AppSettings) -> str:
    return f"{settings.origin}{COOKIE_PATH}/callback"


@router.post("/quickbooks/sign-in")
async def start_quickbooks(
    current: CurrentBusiness,
    request: Request,
    response: Response,
    settings: AppSettings,
    limiter: Limiter,
) -> Link:
    """The browser goes to `url`, and Intuit sends it back to the callback below. `402
    plan_no_quickbooks`; `409 quickbooks_not_set_up`, `quickbooks_connected`."""
    await limiter.hit(rate_limit.INTEGRATION_CONNECT, str(current.tenant_id))
    async with current.open("owner") as access:
        url, nonce = await quickbooks.start_sign_in(
            access, _set_up(request), _redirect_uri(settings), plans_on=_plans_on(request)
        )
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=600,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",  # sent when Intuit sends the browser back
    )
    return Link(url=url)


@router.get("/quickbooks/callback", include_in_schema=False)
async def finish_quickbooks(
    request: Request,
    user: CurrentUser,
    settings: AppSettings,
    state: str = "",
    code: str = "",
    realmId: str = "",  # Intuit's name for the company
    error: str = "",
) -> RedirectResponse:
    """The signed state names the business and user; the cookie ties it to this browser; the
    membership check still applies."""
    try:
        books = _set_up(request)
        found = quickbooks.read_sign_in(books, state, request.cookies.get(NONCE_COOKIE))
        if found.user_id != user.user_id:
            raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")
        if error or not code:
            raise AppError(400, "sign_in_cancelled", "The sign-in was cancelled.")
        current = SelectedBusiness(
            request.app.state.resources.database, found.tenant_id, user.user_id, None
        )
        async with current.open("owner") as access:
            await quickbooks.finish_sign_in(
                access,
                books,
                code=code,
                company_id=realmId,
                redirect_uri=_redirect_uri(settings),
                plans_on=_plans_on(request),
            )
        came = {"connected": "quickbooks"}
    except AppError as refused:
        came = {"quickbooks_error": refused.code}
    redirect = RedirectResponse(
        f"{settings.origin}/integrations?{urlencode(came)}", status_code=303
    )
    redirect.delete_cookie(NONCE_COOKIE, path=COOKIE_PATH)
    return redirect


@router.post("/quickbooks/send", status_code=202)
async def send_to_quickbooks(current: CurrentBusiness, request: Request) -> Integrations:
    """Tries every invoice that isn't there yet again. `409 not_connected`."""
    async with current.open("admin") as access:
        await quickbooks.send_again(access, _quickbooks(request), plans_on=_plans_on(request))
        return await _present(access, request)


@router.delete("/quickbooks", status_code=204)
async def disconnect_quickbooks(current: CurrentBusiness, request: Request) -> None:
    """Works on any plan. What was sent stays in QuickBooks."""
    async with current.open("owner") as access:
        await quickbooks.disconnect(access, _quickbooks(request))


@router.post("/zapier/key", status_code=201)
async def make_zapier_key(
    current: CurrentBusiness, request: Request, limiter: Limiter
) -> ZapierKey:
    """Replaces any earlier key, whose Zaps stop. `402 plan_no_zapier`; `409 zapier_not_set_up`."""
    await limiter.hit(rate_limit.INTEGRATION_CONNECT, str(current.tenant_id))
    if request.app.state.resources.zapier is None:
        raise AppError(409, "zapier_not_set_up", "Zapier isn't set up on this site yet.")
    async with current.open("owner") as access:
        return ZapierKey(key=await zapier.new_key(access, plans_on=_plans_on(request)))


@router.delete("/zapier", status_code=204)
async def disconnect_zapier(current: CurrentBusiness) -> None:
    """Works on any plan. The key stops at once, and so does every Zap."""
    async with current.open("owner") as access:
        await zapier.disconnect(access)
