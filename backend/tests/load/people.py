"""The pretend callers and owners. Each caller is Twilio as far as the site can tell."""

import asyncio
import json
import random
import re
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from twilio.request_validator import RequestValidator
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from tests.browser import ORIGIN
from tests.load.settings import ACCOUNT, ADDRESS_HEADER
from tests.phone import ACTION, RELAY, VOICE

SAYS = (
    "Hi, what are your opening hours?",
    "How much is a standard home clean?",
    "Do you bring your own supplies?",
    "What area do you cover?",
    "Can I cancel if something comes up?",
    "Okay, thank you, that helps.",
)
WAITED = re.compile(r"waited=(\d+)")
TURN_LIMIT_SECONDS = 30.0


@dataclass
class Turn:
    total: float  # seconds from the caller's words to the assistant's first ones
    claude: float  # of which the pretend Claude


@dataclass
class Seen:
    turns: list[Turn] = field(default_factory=list)
    answers: list[float] = field(default_factory=list)  # how long the first ring waited
    held: int = 0  # times a caller heard "One moment"
    fell_back: int = 0  # times the scripted message-taker took over
    calls: int = 0
    most_at_once: int = 0
    failures: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    pages: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    emails: list[float] = field(default_factory=list)  # from asking to the email's leaving


@dataclass(frozen=True)
class Owner:
    cookies: dict[str, str]
    tenant_id: str
    email: str
    number: str


class Site:
    def __init__(self, port: int, key: str) -> None:
        self.http = f"http://127.0.0.1:{port}"
        self.socket = f"ws://127.0.0.1:{port}{RELAY}"
        self._sign = RequestValidator(key).compute_signature
        # Fewer connections would make the callers wait for each other, not for the site.
        self.client = httpx.AsyncClient(
            base_url=self.http, timeout=30, limits=httpx.Limits(max_connections=200)
        )

    async def ready(self) -> None:
        for _ in range(100):
            try:
                if (await self.client.get("/api/v1/health/ready")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
        raise RuntimeError("The site didn't start: see its log")

    async def twilio(self, path: str, params: dict[str, str]) -> httpx.Response:
        return await self.client.post(
            path,
            content=urlencode(params),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": str(self._sign(ORIGIN + path, params)),
            },
        )

    def socket_headers(self) -> dict[str, str]:
        address = ORIGIN.replace("http://", "ws://") + RELAY
        return {"X-Twilio-Signature": str(self._sign(address, {}))}


class Callers:
    """A fixed number of people on the phone at once: when one hangs up, the next rings."""

    def __init__(self, site: Site, owners: Sequence[Owner], seen: Seen, until: float) -> None:
        self._site, self._owners, self._seen, self._until = site, owners, seen, until
        self._now = 0

    async def run(self, count: int) -> None:
        await asyncio.gather(*(self._line(n) for n in range(count)))

    async def _line(self, n: int) -> None:
        await asyncio.sleep(random.uniform(0, 3))
        while time.monotonic() < self._until:
            try:
                await self._call(self._owners[n % len(self._owners)].number)
            except (httpx.HTTPError, WebSocketException, OSError, TimeoutError) as error:
                self._seen.failures[f"call: {type(error).__name__}"] += 1
                await asyncio.sleep(1)

    async def _call(self, number: str) -> None:
        params = {
            "AccountSid": ACCOUNT,
            "CallSid": "CA" + uuid4().hex,
            "From": f"+1773{random.randrange(10**7):07}",
            "To": number,
            "CallStatus": "ringing",
        }
        began = time.monotonic()
        answer = await self._site.twilio(VOICE, params)
        self._seen.answers.append(time.monotonic() - began)
        if answer.status_code != 200 or "ConversationRelay" not in answer.text:
            self._seen.failures[f"voice: {answer.status_code}"] += 1
            await asyncio.sleep(1)
            return
        self._seen.calls += 1
        self._now += 1
        self._seen.most_at_once = max(self._seen.most_at_once, self._now)
        try:
            async with connect(
                self._site.socket, additional_headers=self._site.socket_headers()
            ) as line:
                await self._talk(line, params, number)
        finally:
            self._now -= 1
        done = {"SessionStatus": "ended", "SessionDuration": "45", "CallStatus": "in-progress"}
        ended = await self._site.twilio(ACTION, params | done)
        if ended.status_code != 200:
            self._seen.failures[f"end of call: {ended.status_code}"] += 1

    async def _talk(self, line, params: dict[str, str], number: str) -> None:  # type: ignore[no-untyped-def]
        setup = {
            "type": "setup",
            "sessionId": "VX" + uuid4().hex,
            "accountSid": ACCOUNT,
            "callSid": params["CallSid"],
            "from": params["From"],
            "to": number,
            "direction": "inbound",
            "customParameters": {},
        }
        await line.send(json.dumps(setup))
        await asyncio.sleep(random.uniform(1, 3))  # the greeting
        for words in random.sample(SAYS, len(SAYS)):
            await line.send(json.dumps({"type": "prompt", "voicePrompt": words, "last": True}))
            if not await self._hear(line):
                return
            await asyncio.sleep(random.uniform(3, 7))  # hears the reply, and speaks again

    async def _hear(self, line) -> bool:  # type: ignore[no-untyped-def]
        """False if there is no more to say to it."""
        began, first, heard = time.monotonic(), None, ""
        async with asyncio.timeout(TURN_LIMIT_SECONDS):
            while True:
                message = json.loads(await line.recv())
                if message["type"] != "text":
                    return False
                if message["token"] and first is None:
                    first = time.monotonic() - began
                heard += message["token"]
                if not message["last"]:
                    continue
                if (waited := WAITED.search(heard)) and first is not None:
                    self._seen.turns.append(Turn(first, int(waited[1]) / 1000))
                    return True
                if heard.startswith("One moment"):
                    self._seen.held += 1  # the wait still counts from the caller's words
                    heard = ""
                    continue
                self._seen.fell_back += 1
                return False


class Owners:
    """People looking at the site while the phones ring."""

    def __init__(
        self, site: Site, owners: Sequence[Owner], seen: Seen, until: float, outbox: Path
    ) -> None:
        self._site, self._owners, self._seen = site, owners, seen
        self._until, self._outbox = until, outbox
        self._read: set[str] = set()
        self._letters_to: dict[str, int] = defaultdict(int)

    async def paths(self) -> list[str]:
        """Every page's data: each address that can be read without naming one record."""
        schema = (await self._site.client.get("/api/v1/openapi.json")).json()
        found = []
        for path, methods in schema["paths"].items():
            if "get" not in methods or "{" in path or "/platform-admin/" in path:
                continue
            needs = {p["name"] for p in methods["get"].get("parameters", []) if p.get("required")}
            if needs <= {"x-tenant-id"} and "zapier" not in path and "/dev/" not in path:
                found.append(path)
        return [*found, "/api/v1/customers?q=Sample+Customer+49", "/api/v1/calls?q=reason"]

    async def look(self, owner: Owner, paths: Sequence[str]) -> None:
        await asyncio.sleep(random.uniform(0, 1))
        headers = {"X-Tenant-Id": owner.tenant_id, ADDRESS_HEADER: "10.1.1.1"}
        while time.monotonic() < self._until:
            for path in random.sample(paths, len(paths)):
                began = time.monotonic()
                try:
                    answer = await self._site.client.get(
                        path, headers=headers, cookies=owner.cookies
                    )
                except httpx.HTTPError as error:
                    self._seen.failures[f"{path}: {type(error).__name__}"] += 1
                    continue
                self._seen.pages[path].append(time.monotonic() - began)
                if answer.status_code != 200:
                    self._seen.failures[f"{path}: {answer.status_code}"] += 1
                await asyncio.sleep(0.2)
                if time.monotonic() >= self._until:
                    return

    async def forget_passwords(self, every: float) -> None:
        """How long an email waits behind the other background work."""
        waiting = [
            owner for owner in self._owners for _ in range(4)
        ]  # the site's limit is 5 an hour
        while waiting and time.monotonic() < self._until:
            owner = waiting.pop(0)
            before = self._letters(owner.email)
            began = time.monotonic()
            address = f"10.{random.randrange(256)}.{random.randrange(256)}.1"
            answer = await self._site.client.post(
                "/api/v1/auth/forgot-password",
                json={"email": owner.email},
                headers={
                    "Origin": ORIGIN,
                    "X-Requested-With": "vea",
                    ADDRESS_HEADER: address,
                },
            )
            if answer.status_code >= 300:
                self._seen.failures[f"forgot password: {answer.status_code}"] += 1
            while self._letters(owner.email) == before and time.monotonic() - began < 60:  # noqa: ASYNC110
                await asyncio.sleep(0.25)
            self._seen.emails.append(time.monotonic() - began)
            await asyncio.sleep(every)

    def _letters(self, email: str) -> int:
        for path in self._outbox.glob("*.json"):
            if path.name in self._read:
                continue
            try:
                letter = json.loads(path.read_text())
            except ValueError:  # still being written
                continue
            self._read.add(path.name)
            self._letters_to[letter["to"]] += "assword" in letter["text"]
        return self._letters_to[email]
