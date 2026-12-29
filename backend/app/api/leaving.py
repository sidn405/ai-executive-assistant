"""Downloading everything a business has, deleting it, and deleting an account. Each works while the
business is closed, and asks for the password again."""

from collections.abc import Iterator
from datetime import datetime
from typing import IO

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.api.auth import Identity, clear_session_cookie
from app.auth import rate_limit, second_step
from app.auth.dependencies import AppDatabase, AppSealer, AppSettings, CurrentUser, Limiter
from app.auth.tenancy import CurrentBusiness
from app.errors import AppError
from app.services import business_download, leaving
from app.services.platform import is_operator

router = APIRouter(tags=["leaving"])
PIECE = 64 * 1024


class Deleting(BaseModel):
    erase_after: datetime


@router.post("/business/download", response_class=StreamingResponse)
async def download(
    body: Identity,
    current: CurrentBusiness,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
) -> StreamingResponse:
    """A zip file of every record the business has. Owners only."""
    async with current.open("owner", even_if_closed=True):
        pass  # so that a colleague's password is never asked for in vain
    await second_step.confirm_identity(
        database, sealer, limiter, user_id=current.user_id, password=body.password, code=body.code
    )
    await limiter.hit(rate_limit.DOWNLOAD, str(current.tenant_id))
    async with current.open("owner", even_if_closed=True) as access:
        file = await business_download.download(access)
    return StreamingResponse(
        _pieces(file),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="business-records.zip"',
            "Cache-Control": "no-store",
        },
    )


def _pieces(file: IO[bytes]) -> Iterator[bytes]:
    with file:
        while piece := file.read(PIECE):
            yield piece


@router.post("/business/delete")
async def delete_business(
    body: Identity,
    current: CurrentBusiness,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
) -> Deleting:
    """It stops working now and is erased after 30 days."""
    async with current.open("owner", even_if_closed=True):
        pass
    await second_step.confirm_identity(
        database, sealer, limiter, user_id=current.user_id, password=body.password, code=body.code
    )
    async with current.open("owner", even_if_closed=True) as access:
        return Deleting(erase_after=await leaving.start_deleting(access))


@router.post("/business/keep", status_code=204)
async def keep_business(current: CurrentBusiness) -> None:
    """Undoes deleting it. `409 too_late` once the 30 days are over."""
    async with current.open("owner", even_if_closed=True) as access:
        await leaving.keep(access)


@router.post("/auth/delete-account", status_code=204)
async def delete_account(
    body: Identity,
    request: Request,
    response: Response,
    user: CurrentUser,
    database: AppDatabase,
    sealer: AppSealer,
    limiter: Limiter,
    settings: AppSettings,
) -> None:
    """`409 only_owner` while a business has nobody else to own it."""
    account = await second_step.confirm_identity(
        database, sealer, limiter, user_id=user.user_id, password=body.password, code=body.code
    )
    if is_operator(settings, account.email):
        raise AppError(
            409, "operator_account", "This account opens the admin page, so it can't be deleted."
        )
    await leaving.delete_account(
        database, user.user_id, request_id=getattr(request.state, "request_id", None)
    )
    clear_session_cookie(response, settings)
