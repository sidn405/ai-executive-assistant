"""A pretend Twilio line for tests: signed requests and ConversationRelay messages.

It talks straight to the application, so no real call is placed and nothing is spent.
"""

import asyncio
import json
from collections.abc import MutableMapping
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from twilio.request_validator import RequestValidator

from app.database import Database
from app.integrations.twilio.calls import TwilioCalls
from app.models import PhoneNumber
from tests.browser import Auth

VOICE = "/api/v1/webhooks/twilio/voice"
ACTION = "/api/v1/webhooks/twilio/connect-action"
DIAL = "/api/v1/webhooks/twilio/dial-action"
RELAY = "/api/v1/webhooks/twilio/relay"
ACCOUNT = "AC" + "0" * 32


def new_number() -> str:
    return f"+1999{uuid4().int % 10**10:010d}"


async def give_number(database: Database, tenant_id: str, number: str) -> None:
    async with database.tenant_session(UUID(tenant_id)) as session:
        session.add(PhoneNumber(tenant_id=UUID(tenant_id), e164=number))


class Socket:
    """A WebSocket client driving the ASGI application directly."""

    def __init__(self, app: FastAPI, path: str, headers: dict[str, str]) -> None:
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 1),
            "server": ("localhost", 80),
            "subprotocols": [],
        }

        async def send(message: MutableMapping[str, Any]) -> None:
            await self._from_app.put(dict(message))

        self._task = asyncio.create_task(app(scope, self._to_app.get, send))
        self.accepted = False
        self.close_code: int | None = None

    async def open(self) -> bool:
        await self._to_app.put({"type": "websocket.connect"})
        message = await self._next()
        self.accepted = message["type"] == "websocket.accept"
        if message["type"] == "websocket.close":
            self.close_code = message.get("code")
            await asyncio.wait_for(self._task, 5)
        return self.accepted

    async def send(self, **message: Any) -> None:
        await self._to_app.put({"type": "websocket.receive", "text": json.dumps(message)})

    async def receive(self) -> dict[str, Any]:
        message = await self._next()
        assert message["type"] == "websocket.send", message
        result: dict[str, Any] = json.loads(message["text"])
        return result

    async def reply(self) -> str:
        """The spoken reply, token by token until the last one."""
        tokens = []
        while not (message := await self.receive())["last"]:
            tokens.append(message["token"])
        return "".join([*tokens, message["token"]])

    async def closed(self) -> int | None:
        """Waits for the application to close the connection, and returns the code."""
        if not self.accepted:
            return self.close_code
        message = await self._next()
        assert message["type"] == "websocket.close", message
        self.close_code = message.get("code")
        await asyncio.wait_for(self._task, 5)
        return self.close_code

    async def hang_up(self) -> None:
        await self._to_app.put({"type": "websocket.disconnect", "code": 1006})
        await asyncio.wait_for(self._task, 5)

    async def _next(self) -> dict[str, Any]:
        return await asyncio.wait_for(self._from_app.get(), 5)


class Line:
    """Twilio, as far as our API can tell."""

    def __init__(self, auth: Auth) -> None:
        self.app = auth.app
        self.calls: TwilioCalls = auth.app.state.resources.calls
        self.origin: str = auth.app.state.settings.origin
        self.database: Database = auth.app.state.resources.database
        self.http = AsyncClient(transport=ASGITransport(app=auth.app), base_url="http://internal")

    def params(self, dialled: str, **changes: str) -> dict[str, str]:
        return {
            "AccountSid": ACCOUNT,
            "CallSid": "CA" + uuid4().hex,
            "From": "+13125550199",
            "To": dialled,
            "CallStatus": "ringing",
        } | changes

    def sign(self, params: dict[str, str], *, key: str | None = None, url: str = "") -> str:
        validator = RequestValidator(key or self.calls.signing_key)
        return str(validator.compute_signature(url or self.origin + VOICE, params))

    async def post(
        self, params: dict[str, str], signature: str | None = None, *, path: str = VOICE
    ) -> Response:
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if signature is None:
            signature = self.sign(params, url=self.origin + path)
        if signature:
            headers["X-Twilio-Signature"] = signature
        return await self.http.post(path, content=urlencode(params), headers=headers)

    async def connect(self, *, key: str | None = None, signed: bool = True) -> Socket:
        url = self.origin.replace("http://", "ws://") + RELAY
        headers = {"X-Twilio-Signature": self.sign({}, key=key, url=url)} if signed else {}
        socket = Socket(self.app, RELAY, headers)
        await socket.open()
        return socket

    async def call(
        self,
        dialled: str,
        *,
        session: str | None = None,
        reconnect: bool = False,
        changes: dict[str, Any] | None = None,
    ) -> Socket:
        """A connected, set-up call to `dialled`."""
        socket = await self.connect()
        assert socket.accepted
        setup = {
            "type": "setup",
            "sessionId": session or "VX" + uuid4().hex,
            "accountSid": ACCOUNT,
            "callSid": "CA" + uuid4().hex,
            "from": "+13125550199",
            "to": dialled,
            "direction": "inbound",
            "customParameters": {},
        } | ({"connectionType": "reconnect", "reconnectAttempt": 1} if reconnect else {})
        await socket.send(**(setup | (changes or {})))
        return socket
