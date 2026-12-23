"""Notices from Stripe. No cookie: each is trusted only after its signature checks out."""

import structlog
from fastapi import APIRouter, Request, Response

from app.api.subscription import Billing
from app.auth.dependencies import AppDatabase
from app.errors import AppError
from app.integrations.ports import InvalidSignature
from app.services import payments

router = APIRouter(prefix="/webhooks/stripe", tags=["webhooks"], include_in_schema=False)
log = structlog.get_logger()

MOST_BYTES = 262_144


@router.post("", status_code=204)
async def notice(request: Request, database: AppDatabase, provider: Billing) -> Response:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MOST_BYTES:
            raise AppError(413, "too_large", "The request is too large.")
    try:
        found = provider.read_notice(bytes(body), request.headers.get("stripe-signature", ""))
    except InvalidSignature as error:
        log.warning("webhook_rejected", provider=provider.name, path=request.url.path)
        raise AppError(403, "invalid_signature", "The request signature is not valid.") from error
    if found:
        await payments.receive(database, found)
    return Response(status_code=204)
