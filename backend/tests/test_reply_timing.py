"""Each call reply logs how long the caller waited, with figures only."""

import asyncio
import importlib.util
from collections.abc import AsyncIterator, MutableMapping, Sequence
from dataclasses import replace
from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import REPO_ROOT
from app.services import relay
from tests.browser import Auth
from tests.chat import failure, says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop

PRICE = "How much is a standard home clean?"


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def number(auth: Auth, line: Line) -> AsyncIterator[str]:
    shop: Shop = await open_demo(auth)
    number = new_number()
    await give_number(line.database, shop.id, number)
    yield number
    await shop.http.aclose()


def timings(logs: Sequence[MutableMapping[str, Any]]) -> list[MutableMapping[str, Any]]:
    return [e for e in logs if e["event"] == "call_reply_timing"]


async def test_a_reply_after_a_lookup_is_timed(auth: Auth, line: Line, number: str) -> None:
    use_model(auth, uses("list_services"), says("It is $120."))
    socket = await line.call(number)
    with capture_logs() as logs:
        await socket.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
        assert await socket.reply() == "It is $120."
    [timing] = timings(logs)
    assert timing.keys() == {"event", "log_level", "kind", "ms", "lookups", "after_hold"}
    assert (timing["kind"], timing["lookups"], timing["after_hold"]) == ("reply", 1, False)
    assert 0 <= timing["ms"] < 5000
    await socket.hang_up()


async def test_a_held_reply_is_timed_at_the_hold_and_again_at_the_reply(
    auth: Auth, line: Line, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay, "HOLD_SECONDS", 0.05)
    gate = asyncio.Event()
    use_model(auth, says("Yes."), pause=gate)
    socket = await line.call(number)
    with capture_logs() as logs:
        await socket.send(type="prompt", voicePrompt="Open Sunday?", lang="en-US", last=True)
        assert await socket.reply() == relay.HOLD["en"]
        gate.set()
        assert await socket.reply() == "Yes."
    hold, reply = timings(logs)
    assert (hold["kind"], hold["after_hold"]) == ("hold", False)
    assert (reply["kind"], reply["after_hold"]) == ("reply", True)
    assert reply["ms"] >= hold["ms"] >= 50
    await socket.hang_up()


async def test_a_fallback_is_timed(auth: Auth, line: Line, number: str) -> None:
    use_model(auth, failure("unavailable"))
    socket = await line.call(number)
    with capture_logs() as logs:
        await socket.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
        await socket.reply()
    assert [t["kind"] for t in timings(logs)] == ["fallback"]
    await socket.hang_up()


def test_the_script_sums_up_the_timings() -> None:
    path = REPO_ROOT / "scripts" / "reply-timings.py"
    spec = importlib.util.spec_from_file_location("reply_timings", path)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    lines = [
        f'[INFO] kind="reply" ms={ms} lookups={1 if ms > 1000 else 0} after_hold=False '
        'event="call_reply_timing"'
        for ms in (800, 900, 1000, 1100, 1200, 3000)
    ] + [
        'kind="hold" ms=4000 lookups=0 after_hold=False event="call_reply_timing"',
        'kind="reply" ms=6000 lookups=0 after_hold=True event="call_reply_timing"',
        'path="/x" status=200 event="request"',
    ]
    summary = script.summarise(lines)
    assert "All replies: 7 replies, median 1.10 s" in summary
    assert "slowest 4.00 s" in summary
    assert "Replies after a lookup: 3 replies" in summary
    assert "Kinds: hold 1, reply 7" in summary
    assert script.summarise([]) == "No reply timings found."


async def test_notes_written_before_a_lookup_are_never_spoken(
    auth: Auth, line: Line, number: str
) -> None:
    lookup = uses("list_services")
    notes = says("Not an emergency. Need service names.").content
    use_model(auth, replace(lookup, content=[*notes, *lookup.content]), says("It is $120."))
    socket = await line.call(number)
    await socket.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    assert await socket.reply() == "It is $120."
    await socket.hang_up()
