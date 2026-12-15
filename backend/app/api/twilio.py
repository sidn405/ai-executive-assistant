"""Requests from Twilio. No cookie: each is trusted only after its signature checks out."""

import re
from typing import Annotated
from urllib.parse import parse_qsl

import structlog
from fastapi import APIRouter, Depends, Request, Response

from app.auth.dependencies import AppDatabase, AppSettings
from app.errors import AppError
from app.integrations.ports import CallProvider
from app.services import calls

router = APIRouter(prefix="/webhooks/twilio", tags=["webhooks"], include_in_schema=False)
log = structlog.get_logger()

MOST_BYTES = 16_384  # Twilio's call requests are about 1 KB
CALL_SID = re.compile(r"^CA[0-9a-f]{32}$")


def get_calls(request: Request) -> CallProvider:
    provider: CallProvider = request.app.state.resources.calls
    return provider


Calls = Annotated[CallProvider, Depends(get_calls)]


async def signed_params(request: Request, settings: AppSettings, provider: Calls) -> dict[str, str]:
    """The form fields, once the signature proves they came from our Twilio account unchanged."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MOST_BYTES:
            raise AppError(413, "too_large", "The request is too large.")
    try:
        params = dict(parse_qsl(body.decode(), keep_blank_values=True, strict_parsing=bool(body)))
    except (UnicodeDecodeError, ValueError):
        params = None
    # Twilio signs the address it was given, which is the public one, not what the proxy forwards.
    url = (
        settings.origin + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    )
    signature = request.headers.get("x-twilio-signature", "")
    if params is None or not provider.is_genuine(url, params, signature):
        log.warning("webhook_rejected", provider=provider.name, path=request.url.path)
        raise AppError(403, "invalid_signature", "The request signature is not valid.")
    return params


SignedParams = Annotated[dict[str, str], Depends(signed_params)]


@router.post("/voice")
async def incoming_call(params: SignedParams, database: AppDatabase, provider: Calls) -> Response:
    call_sid, dialled = params.get("CallSid", ""), params.get("To", "")
    if not CALL_SID.match(call_sid) or not dialled:
        raise AppError(400, "invalid_request", "CallSid and To are required.")
    # Twilio may send the same call again if we were slow, so the reply must not change.
    first = await calls.first_time(database, provider.name, f"voice:{call_sid}")
    answer = await calls.answer(database, dialled)
    if first:
        log.info(
            "call_received", known_number=answer.tenant_id is not None, tenant_id=answer.tenant_id
        )
    xml = provider.say_and_hang_up(answer.text, language=answer.language)
    return Response(xml, media_type="application/xml")
