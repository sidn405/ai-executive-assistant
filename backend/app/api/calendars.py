"""Connecting the owner's own Apple, Google or Outlook calendars: up to five accounts, one of
which takes appointments. Owners only: it holds their accounts. Passwords and tokens are sealed
on arrival and never sent back."""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from app.api.fields import Email, Input
from app.auth import rate_limit
from app.auth.dependencies import AppSettings, CurrentUser, Limiter
from app.auth.tenancy import CurrentBusiness, SelectedBusiness
from app.errors import AppError
from app.integrations.calendars import CalendarProviders
from app.services import calendar_sync as service

router = APIRouter(prefix="/calendar", tags=["calendar"])

NONCE_COOKIE = "vea_calendar_sign_in"
SignIn = Literal["google", "microsoft"]
Provider = Literal["apple", "google", "microsoft", "mock"]
AppPassword = Annotated[
    SecretStr, Field(description="Made at account.apple.com; works only for iCloud data")
]


class Providers(BaseModel):
    apple: bool
    google: bool
    microsoft: bool
    mock: bool = Field(description="A practice calendar for local work; never in production")


class CalendarConnection(BaseModel):
    id: UUID
    provider: Provider
    account_name: str
    write_calendar_id: str | None = Field(
        description="Where appointments are written; set on at most one account"
    )
    write_calendar_name: str | None
    busy_calendar_ids: list[str] = Field(description="Calendars whose events block times")
    last_synced_at: datetime | None
    problem: Literal["signed_out", "calendar_gone", "unavailable", "unexpected"] | None
    problem_at: datetime | None
    connected_at: datetime


class CalendarStatus(BaseModel):
    connections: list[CalendarConnection] = Field(description="Oldest first")
    available: Providers
    max_connections: int


class AppleSignIn(Input):
    apple_id: Email
    app_password: AppPassword


class SignInStart(BaseModel):
    url: str = Field(description="Send the browser here")


class OwnerCalendar(BaseModel):
    id: str
    name: str
    writable: bool


class CalendarChoice(Input):
    write_calendar_id: Annotated[str, StringConstraints(min_length=1, max_length=2000)] | None = (
        Field(description="Send appointments here, and to no other account; null: not here")
    )
    busy_calendar_ids: Annotated[
        list[Annotated[str, StringConstraints(min_length=1, max_length=2000)]],
        Field(default_factory=list, max_length=20, description="The write calendar always counts"),
    ]


def _providers(request: Request) -> CalendarProviders:
    providers: CalendarProviders = request.app.state.resources.calendars
    return providers


def _view(view: service.ConnectionsView) -> CalendarStatus:
    return CalendarStatus(
        connections=[
            CalendarConnection(
                id=c.id,
                provider=c.provider,
                account_name=c.account_name,
                write_calendar_id=c.write_calendar_id,
                write_calendar_name=c.write_calendar_name,
                busy_calendar_ids=list(c.busy_calendar_ids),
                last_synced_at=c.last_synced_at,
                problem=c.problem,
                problem_at=c.problem_at,
                connected_at=c.created_at,
            )
            for c in view.connections
        ],
        available=Providers(**view.available),
        max_connections=service.MAX_CONNECTIONS,
    )


def _redirect_uri(settings: AppSettings, provider: str) -> str:
    return f"{settings.origin}/api/v1/calendar/sign-in/{provider}/callback"


@router.get("/connections")
async def get_connections(current: CurrentBusiness, request: Request) -> CalendarStatus:
    async with current.open("owner") as access:
        return _view(await service.status(access, _providers(request)))


@router.post("/connections/apple", status_code=201)
async def connect_apple(
    body: AppleSignIn, current: CurrentBusiness, request: Request, limiter: Limiter
) -> CalendarStatus:
    """Checks the password with Apple first. `422 calendar_password_refused`; `409
    calendar_already_connected`, `too_many_calendars`, `calendar_not_set_up`; `503
    calendar_unavailable`."""
    await limiter.hit(rate_limit.CALENDAR_CONNECT, str(current.tenant_id))
    providers = _providers(request)
    async with current.open("owner") as access:
        await service.connect_apple(
            access, providers, body.apple_id, body.app_password.get_secret_value()
        )
        return _view(await service.status(access, providers))


@router.post("/connections/practice", status_code=201)
async def connect_practice(current: CurrentBusiness, request: Request) -> CalendarStatus:
    """The labelled practice calendar, where the site allows it (never in production)."""
    providers = _providers(request)
    async with current.open("owner") as access:
        await service.connect_mock(access, providers)
        return _view(await service.status(access, providers))


@router.post("/sign-in/{provider}")
async def start_sign_in(
    provider: SignIn,
    current: CurrentBusiness,
    request: Request,
    response: Response,
    settings: AppSettings,
    limiter: Limiter,
) -> SignInStart:
    """Google or Microsoft. The browser goes to `url`; the provider sends it back to the
    callback below, which returns it to the Calendar page."""
    await limiter.hit(rate_limit.CALENDAR_CONNECT, str(current.tenant_id))
    async with current.open("owner") as access:
        url, nonce = service.start_sign_in(
            access, _providers(request), provider, _redirect_uri(settings, provider)
        )
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=600,
        path="/api/v1/calendar/sign-in",
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",  # sent when the provider sends the browser back
    )
    return SignInStart(url=url)


@router.get("/sign-in/{provider}/callback", include_in_schema=False)
async def finish_sign_in(
    provider: SignIn,
    request: Request,
    user: CurrentUser,
    settings: AppSettings,
    state: str = "",
    code: str = "",
    error: str = "",
) -> RedirectResponse:
    """Where Google or Microsoft sends the browser back. The signed state names the business
    and user; the cookie ties it to this browser; the membership check still applies."""
    providers = _providers(request)
    back = f"{settings.origin}/calendar"
    try:
        found = service.read_sign_in(providers, state, request.cookies.get(NONCE_COOKIE))
        if found.provider != provider or found.user_id != user.user_id:
            raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")
        if error or not code:
            raise AppError(400, "sign_in_cancelled", "The sign-in was cancelled.")
        current = SelectedBusiness(
            request.app.state.resources.database, found.tenant_id, user.user_id, None
        )
        async with current.open("owner") as access:
            await service.finish_sign_in(
                access, providers, found, code, _redirect_uri(settings, provider)
            )
        target = back + "?" + urlencode({"connected": provider})
    except AppError as refused:
        target = back + "?" + urlencode({"calendar_error": refused.code})
    redirect = RedirectResponse(target, status_code=303)
    redirect.delete_cookie(NONCE_COOKIE, path="/api/v1/calendar/sign-in")
    return redirect


@router.get("/connections/{connection_id}/calendars")
async def list_calendars(
    connection_id: UUID, current: CurrentBusiness, request: Request
) -> list[OwnerCalendar]:
    """Asked of the provider now. `404 no_calendar`; `409 calendar_signed_out`; `503
    calendar_unavailable`."""
    async with current.open("owner") as access:
        found = await service.calendars(access, _providers(request), connection_id)
    return [OwnerCalendar(id=c.id, name=c.name, writable=c.writable) for c in found]


@router.put("/connections/{connection_id}/calendars")
async def choose_calendars(
    connection_id: UUID, body: CalendarChoice, current: CurrentBusiness, request: Request
) -> CalendarStatus:
    """A calendar for appointments here moves them off any other account. `404 no_calendar`;
    `422 calendar_not_writable`, `unknown_calendar`."""
    providers = _providers(request)
    async with current.open("owner") as access:
        await service.choose(
            access, providers, connection_id, body.write_calendar_id, body.busy_calendar_ids
        )
        return _view(await service.status(access, providers))


@router.post("/sync", status_code=202)
async def sync_now(current: CurrentBusiness) -> None:
    """Queues a sync of every account; it usually runs within seconds."""
    async with current.open("owner") as access:
        await service.sync_now(access)


@router.delete("/connections/{connection_id}", status_code=204)
async def disconnect(connection_id: UUID, current: CurrentBusiness, request: Request) -> None:
    """Forgets one account and its busy times. Events already written stay in its calendar."""
    async with current.open("owner") as access:
        await service.disconnect(access, _providers(request), connection_id)
