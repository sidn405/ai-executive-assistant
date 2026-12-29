"""FastAPI dependencies shared by all signed-in routes."""

from typing import Annotated

from fastapi import Depends, Request

from app.auth import service
from app.auth.rate_limit import RateLimiter, network
from app.auth.sealed import Sealer
from app.config import Settings
from app.database import Database
from app.errors import AppError
from app.integrations.ports import BreachedPasswords

SESSION_COOKIE = "vea_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_database(request: Request) -> Database:
    database: Database | None = request.app.state.resources.database
    if database is None:
        raise AppError(503, "temporarily_unavailable", "The database is not set up.")
    return database


def get_limiter(request: Request) -> RateLimiter:
    return RateLimiter(request.app.state.resources.redis)


def get_device(request: Request) -> service.Device:
    # Behind a hosting proxy every connection comes from the proxy itself.
    header = get_settings(request).client_ip_header
    address = request.headers.get(header) if header else None
    if address is None and request.client:
        address = request.client.host
    return service.Device(
        ip_prefix=network(address),
        user_agent=request.headers.get("user-agent"),
    )


def get_sealer(request: Request) -> Sealer | None:
    sealer: Sealer | None = request.app.state.resources.sealer
    return sealer


def get_breached(request: Request) -> BreachedPasswords | None:
    breached: BreachedPasswords | None = request.app.state.resources.breached
    return breached


AppSealer = Annotated[Sealer | None, Depends(get_sealer)]
Breached = Annotated[BreachedPasswords | None, Depends(get_breached)]
AppSettings = Annotated[Settings, Depends(get_settings)]
AppDatabase = Annotated[Database, Depends(get_database)]
Limiter = Annotated[RateLimiter, Depends(get_limiter)]
CurrentDevice = Annotated[service.Device, Depends(get_device)]


def require_same_origin(request: Request, settings: AppSettings) -> None:
    """Refuse state changes that another website made the browser send."""
    if request.method in SAFE_METHODS:
        return
    if (
        request.headers.get("origin") != settings.origin
        or request.headers.get("x-requested-with") != "vea"
    ):
        raise AppError(403, "cross_site_request", "This request did not come from the app.")


async def require_user(request: Request, database: AppDatabase) -> service.SignedIn:
    cookie = request.cookies.get(SESSION_COOKIE)
    signed_in = await service.authenticate(database, cookie) if cookie else None
    if signed_in is None:
        raise AppError(401, "not_signed_in", "Sign in to continue.")
    return signed_in


CurrentUser = Annotated[service.SignedIn, Depends(require_user)]
