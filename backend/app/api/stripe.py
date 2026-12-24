"""Notices from Stripe. No cookie: each is trusted only after its signature checks out."""

from collections.abc import Callable

import structlog
from fastapi import APIRouter, Request, Response

from app.api.payments import Provider
from app.api.subscription import Billing
from app.auth.dependencies import AppDatabase
from app.errors import AppError
from app.integrations.ports import InvalidSignature
from app.services import card_payments, payments

router = APIRouter(prefix="/webhooks/stripe", tags=["webhooks"], include_in_schema=False)
log = structlog.get_logger()

MOST_BYTES = 262_144


@router.post("", status_code=204)
async def notice(request: Request, database: AppDatabase, provider: Billing) -> Response:
    found = await _signed(request, provider.read_notice)
    if found:
        await payments.receive(database, found)
    return Response(status_code=204)


@router.post("/connect", status_code=204)
async def account_notice(request: Request, database: AppDatabase, provider: Provider) -> Response:
    """About businesses' own accounts. Stripe signs these with another secret."""
    found = await _signed(request, provider.read_notice)
    if found:
        await card_payments.receive(database, found)
    return Response(status_code=204)


async def _signed[Notice](
    request: Request, read: Callable[[bytes, str], Notice | None]
) -> Notice | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MOST_BYTES:
            raise AppError(413, "too_large", "The request is too large.")
    try:
        return read(bytes(body), request.headers.get("stripe-signature", ""))
    except InvalidSignature as error:
        log.warning("webhook_rejected", provider="stripe", path=request.url.path)
        raise AppError(403, "invalid_signature", "The request signature is not valid.") from error
