"""Requests from Twilio. No cookie: each is trusted only after its signature checks out."""

import json
import re
from contextlib import suppress
from datetime import timedelta
from typing import Annotated
from urllib.parse import parse_qsl

import structlog
from fastapi import APIRouter, Depends, Request, Response, WebSocket, WebSocketDisconnect

from app.auth.dependencies import AppDatabase, AppSettings
from app.config import Settings
from app.database import Database
from app.dependencies import Resources
from app.errors import AppError
from app.integrations.ports import CallProvider, Interrupted, Other, Said, Started
from app.integrations.twilio import relay as messages
from app.services import calls
from app.services.relay import LiveCall
from app.services.spending import Limits

router = APIRouter(prefix="/webhooks/twilio", tags=["webhooks"], include_in_schema=False)
log = structlog.get_logger()

MOST_BYTES = 16_384  # Twilio's call requests are about 1 KB
CALL_SID = re.compile(r"^CA[0-9a-f]{32}$")
RELAY_PATH = "/api/v1/webhooks/twilio/relay"
ACTION_PATH = "/api/v1/webhooks/twilio/connect-action"
DIAL_PATH = "/api/v1/webhooks/twilio/dial-action"
MESSAGE_PATH = "/api/v1/webhooks/twilio/message"
# A message taken by speech can take a minute to say, so its summary waits longer.
SPEECH_SUMMARY_AFTER = timedelta(minutes=2)
RING_SECONDS = 20  # then the caller comes back to the assistant
# Policy violation: a 4xx-style refusal, so Twilio does not keep reconnecting.
REFUSED = 1008


def get_calls(request: Request) -> CallProvider:
    provider: CallProvider = request.app.state.resources.calls
    return provider


Calls = Annotated[CallProvider, Depends(get_calls)]


def public_url(settings: Settings, path: str, query: str) -> str:
    """Twilio signs the address it was given: the public one, not what the proxy forwards."""
    return settings.origin + path + (f"?{query}" if query else "")


def socket_origin(settings: Settings) -> str:
    return settings.origin.replace("https://", "wss://", 1).replace("http://", "ws://", 1)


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
    url = public_url(settings, request.url.path, request.url.query)
    signature = request.headers.get("x-twilio-signature", "")
    if (
        params is None
        or not provider.is_signed(url, params, signature)
        or not provider.is_ours(params.get("AccountSid", ""))
    ):
        log.warning("webhook_rejected", provider=provider.name, path=request.url.path)
        raise AppError(403, "invalid_signature", "The request signature is not valid.")
    return params


SignedParams = Annotated[dict[str, str], Depends(signed_params)]


@router.post("/voice")
async def incoming_call(
    params: SignedParams, database: AppDatabase, provider: Calls, settings: AppSettings
) -> Response:
    call_sid, dialled = params.get("CallSid", ""), params.get("To", "")
    if not CALL_SID.match(call_sid) or not dialled:
        raise AppError(400, "invalid_request", "CallSid and To are required.")
    # Twilio may send the same call again if we were slow, so the reply must not change.
    first = await calls.first_time(database, provider.name, f"voice:{call_sid}")
    business = await calls.find(database, dialled)
    if first:
        known = business is not None
        log.info("call_received", known_number=known, tenant_id=business and business.tenant_id)
    if business is None:
        return xml(provider.say_and_hang_up(calls.NOT_IN_SERVICE, language="en-US"))
    caller = params.get("From", "")
    if await calls.is_blocked(database, business, caller):
        if first:
            log.info("call_blocked", tenant_id=business.tenant_id)
        short = business.language.split("-")[0]
        return xml(provider.say_and_hang_up(calls.BLOCKED[short], language=business.language))
    # On a repeat too, in case the first attempt failed part-way.
    await calls.record_call(database, business, call_id=call_sid, caller=caller)
    return xml(connect(provider, settings, business, business.greeting))


def connect(
    provider: CallProvider, settings: Settings, business: calls.Business, greeting: str
) -> str:
    return provider.connect(
        greeting=greeting,
        language=business.language,
        voice=business.voice,
        relay_url=socket_origin(settings) + RELAY_PATH,
        action_url=settings.origin + ACTION_PATH,
    )


@router.post("/connect-action")
async def conversation_ended(
    params: SignedParams, database: AppDatabase, provider: Calls, settings: AppSettings
) -> Response:
    """Twilio asks what to do once the live conversation is over."""
    status = params.get("SessionStatus", "")
    log.info("call_session_ended", status=status, error_code=params.get("ErrorCode"))
    dialled, call_sid = params.get("To", ""), params.get("CallSid", "")
    if status != "failed" and handoff(params).get("kind") == "transfer":
        number = await calls.transfer_target(database, dialled, call_sid)
        if number:
            log.info("call_transferring")
            return xml(
                provider.transfer(
                    number=number, action_url=settings.origin + DIAL_PATH, ring_seconds=RING_SECONDS
                )
            )
        return await taken_back(params, database, provider, settings)
    duration = params.get("SessionDuration", "")
    failed = status == "failed"
    await calls.call_ended(
        database,
        dialled,
        call_id=call_sid,
        failed=failed,
        seconds=int(duration) if duration.isdigit() else None,
        summary_after=SPEECH_SUMMARY_AFTER if failed else None,
    )
    if failed:
        business = await calls.find(database, dialled)
        if business is None:
            return xml(provider.say_and_hang_up(calls.NOT_IN_SERVICE, language="en-US"))
        log.warning("call_fell_back", reason="connection")
        prompt = calls.SPEECH_PROMPT[business.language.split("-")[0]]
        return xml(
            provider.take_message(
                prompt=prompt,
                language=business.language,
                action_url=settings.origin + MESSAGE_PATH,
            )
        )
    return xml(provider.hang_up())


@router.post("/message")
async def message_by_speech(
    params: SignedParams, database: AppDatabase, provider: Calls
) -> Response:
    """What the caller said after the live connection failed, as Twilio recognised it."""
    dialled, call_sid = params.get("To", ""), params.get("CallSid", "")
    words = " ".join(params.get("SpeechResult", "").split())[:4000]
    business = await calls.find(database, dialled)
    language = business.language if business else "en-US"
    short = language.split("-")[0]
    if words and await calls.first_time(database, provider.name, f"message:{call_sid}"):
        prompt = calls.SPEECH_PROMPT[short]
        await calls.left_by_speech(database, dialled, call_sid, prompt, words)
    log.info("call_message_by_speech", heard=bool(words))
    reply = calls.SPEECH_THANKS if words else calls.SPEECH_NOTHING
    return xml(provider.say_and_hang_up(reply[short], language=language))


@router.post("/dial-action")
async def transfer_ended(
    params: SignedParams, database: AppDatabase, provider: Calls, settings: AppSettings
) -> Response:
    """The owner's phone was rung. If they talked, the call is over; if not, it comes back."""
    answered = params.get("DialCallStatus") == "completed"
    log.info("call_transfer_ended", answered=answered, status=params.get("DialCallStatus"))
    dialled, call_sid = params.get("To", ""), params.get("CallSid", "")
    await calls.transfer_ended(database, dialled, call_sid, answered=answered)
    # The caller may have hung up while the owner's phone was ringing.
    if answered or params.get("CallStatus") == "completed":
        await calls.call_ended(database, dialled, call_id=call_sid, failed=False, seconds=None)
        return xml(provider.hang_up())
    return await taken_back(params, database, provider, settings)


async def taken_back(
    params: dict[str, str], database: Database, provider: CallProvider, settings: Settings
) -> Response:
    """The assistant takes the call again, to take a message."""
    dialled, call_sid = params.get("To", ""), params.get("CallSid", "")
    await calls.transfer_ended(database, dialled, call_sid, answered=False)
    business = await calls.find(database, dialled)
    if business is None:
        await calls.call_ended(database, dialled, call_id=call_sid, failed=False, seconds=None)
        return xml(provider.hang_up())
    sorry = calls.NOT_ANSWERED[business.language.split("-")[0]]
    return xml(connect(provider, settings, business, sorry))


def handoff(params: dict[str, str]) -> dict[str, object]:
    """What our own server passed when it ended the conversation. Signed by Twilio with the rest."""
    try:
        found = json.loads(params.get("HandoffData") or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


@router.websocket("/relay")
async def live_call(websocket: WebSocket) -> None:
    settings: Settings = websocket.app.state.settings
    resources: Resources = websocket.app.state.resources
    provider = resources.calls
    path, query = websocket.url.path, websocket.url.query
    # Twilio's documents do not say which form of the address it signs, so accept either.
    candidates = (
        socket_origin(settings) + path + (f"?{query}" if query else ""),
        public_url(settings, path, query),
    )
    signature = websocket.headers.get("x-twilio-signature", "")
    if not any(provider.is_signed(url, {}, signature) for url in candidates):
        log.warning("webhook_rejected", provider=provider.name, path=path)
        await websocket.close(code=REFUSED)
        return
    if settings.fault_relay_off:
        log.warning("fault_switch", fault="relay_off")
    if resources.database is None or resources.redis is None or settings.fault_relay_off:
        await websocket.close(code=1011)
        return
    await websocket.accept()

    async def speak(text: str, last: bool) -> None:
        await websocket.send_text(messages.token(text, last=last))

    async def hand_over(handoff: str) -> None:
        await websocket.send_text(messages.end(handoff))

    call = LiveCall(
        database=resources.database,
        redis=resources.redis,
        model=resources.model,
        limits=Limits.from_settings(settings),
        provider=provider,
        speak=speak,
        hand_over=hand_over,
        embedder=resources.embedder,
    )
    try:
        while True:
            try:
                event = messages.read(await websocket.receive_text())
            except messages.Malformed:
                log.warning("call_message_malformed")
                continue
            if isinstance(event, Started):
                if call.started or not await call.start(event):
                    break
            elif not call.started:
                break  # nothing may come before setup
            elif isinstance(event, Said):
                await call.said(event.text)
            elif isinstance(event, Interrupted):
                await call.interrupted(event.heard)
            elif isinstance(event, Other):
                log.info("call_message_ignored", kind=event.kind)
    except WebSocketDisconnect:
        pass
    finally:
        await call.close()
    with suppress(RuntimeError):  # already closed by the other side
        await websocket.close(code=REFUSED)


def xml(body: str) -> Response:
    return Response(body, media_type="application/xml")
