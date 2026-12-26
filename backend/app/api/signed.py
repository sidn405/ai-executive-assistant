"""For notices from providers, which are trusted only after their signature checks out."""

from collections.abc import Callable

import structlog
from fastapi import Request

from app.errors import AppError
from app.integrations.ports import InvalidSignature

log = structlog.get_logger()

MOST_BYTES = 262_144


async def signed[Notice](
    request: Request, provider: str, read: Callable[[bytes], Notice | None]
) -> Notice | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MOST_BYTES:
            raise AppError(413, "too_large", "The request is too large.")
    try:
        return read(bytes(body))
    except InvalidSignature as error:
        log.warning("webhook_rejected", provider=provider, path=request.url.path)
        raise AppError(403, "invalid_signature", "The request signature is not valid.") from error
