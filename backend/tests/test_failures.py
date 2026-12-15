"""A caller can always leave a message: when Claude fails or is slow, and when the live
connection fails."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.api import twilio
from app.config import Settings
from app.dependencies import build_model
from app.errors import AppError
from app.integrations.mock.broken import SwitchedOffModel
from app.models import Call, Membership, Message, User
from app.services import call_summaries, calls, outbox, relay, turns
from tests.browser import Auth
from tests.chat import failure, says, use_model
from tests.demo import open_demo
from tests.phone import ACTION, Line, Socket, give_number, new_number
from tests.shop import Shop

MESSAGE = "/api/v1/webhooks/twilio/message"
CALLER = "+13125550188"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))
    monkeypatch.setattr(twilio, "SPEECH_SUMMARY_AFTER", timedelta(0))


@pytest.fixture(autouse=True)
def give_up_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude is down for the summary as well: no retries to wait for."""
    monkeypatch.setattr(call_summaries, "GIVE_UP_AFTER", 1)


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
async def number(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


async def ring(line: Line, number: str) -> str:
    params = line.params(number, From=CALLER)
    assert (await line.post(params)).status_code == 200
    return params["CallSid"]


async def say(socket: Socket, words: str) -> str:
    await socket.send(type="prompt", voicePrompt=words, lang="en-US", last=True)
    return await socket.reply()


async def the_call(line: Line, shop: Shop) -> Call:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        [call] = (await session.scalars(select(Call))).all()
    return call


async def words(line: Line, shop: Shop) -> list[tuple[str, str]]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        rows = await session.execute(
            select(Message.role, Message.content).order_by(Message.sequence)
        )
    return [(role, content[0]["text"]) for role, content in rows.all()]


async def owner_emails(auth: Auth, line: Line, shop: Shop) -> list[dict[str, Any]]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        email = await session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.role == "owner")
        )
    return [e for e in await auth.emails(str(email)) if "Call from" in e["subject"]]


async def finish(line: Line, number: str, sid: str, socket: Socket) -> str:
    """The relay hands the call back once the message is taken; Twilio then asks what next."""
    end = await socket.receive()
    assert end == {
        "type": "end",
        "handoffData": json.dumps({"kind": "end", "reason": "message_taken"}),
    }
    await socket.hang_up()
    over = line.params(number, CallSid=sid, SessionStatus="ended", HandoffData=end["handoffData"])
    return (await line.post(over, path=ACTION)).text


# Claude fails during a call


@pytest.mark.parametrize(
    "problem",
    [failure("unavailable"), failure("busy"), AppError(429, "spending_limit", "Over.")],
)
async def test_when_claude_fails_the_assistant_takes_a_message_without_it(
    auth: Auth, line: Line, demo: Shop, number: str, problem: Exception
) -> None:
    # Claude is down for the summary too: the email must still carry the caller's words.
    use_model(auth, problem, failure("unavailable"))
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    assert await say(socket, "How much is a deep clean?") == relay.TAKE_MESSAGE["en"]
    assert await say(socket, "Dana, 312 555 0188, call me back") == relay.ANYTHING_ELSE["en"]
    assert await say(socket, "That's all") == relay.GOODBYE["en"]
    assert "<Hangup" in await finish(line, number, sid, socket)

    assert await words(line, demo) == [
        ("user", "How much is a deep clean?"),
        ("assistant", relay.TAKE_MESSAGE["en"]),
        ("user", "Dana, 312 555 0188, call me back"),
        ("assistant", relay.ANYTHING_ELSE["en"]),
        ("user", "That's all"),
        ("assistant", relay.GOODBYE["en"]),
    ]
    call = await the_call(line, demo)
    assert (call.fallback, call.status) == ("message_mode", "completed")
    [email] = await owner_emails(auth, line, demo)
    assert "Claude wasn't available during the call" in email["text"]
    assert (
        "How much is a deep clean? / Dana, 312 555 0188, call me back / That's all" in email["text"]
    )


async def test_once_claude_has_failed_it_is_not_asked_again_on_that_call(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, failure("unavailable"), says("It is $220."))
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    await say(socket, "How much is a deep clean?")
    socket = await line.call(number, changes={"callSid": sid}, reconnect=True)
    assert await say(socket, "Dana here") == relay.ANYTHING_ELSE["en"]
    assert len(model.requests) == 1
    await socket.hang_up()


async def test_a_slow_reply_is_held_then_given_up(
    auth: Auth, line: Line, demo: Shop, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay, "HOLD_SECONDS", 0.05)
    monkeypatch.setattr(relay, "GIVE_UP_SECONDS", 0.2)
    use_model(auth, says("Too late."), pause=asyncio.Event())  # never answers
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    await socket.send(type="prompt", voicePrompt="Are you open Sunday?", lang="en-US", last=True)
    assert await socket.reply() == relay.HOLD["en"]
    assert await socket.reply() == relay.TAKE_MESSAGE["en"]
    assert (await the_call(line, demo)).fallback == "message_mode"
    assert ("user", "Are you open Sunday?") in await words(line, demo)
    await socket.hang_up()


async def test_a_reply_that_comes_after_the_hold_is_spoken(
    auth: Auth, line: Line, demo: Shop, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay, "HOLD_SECONDS", 0.05)
    gate = asyncio.Event()
    use_model(auth, says("We're closed on Sundays."), pause=gate)
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    await socket.send(type="prompt", voicePrompt="Are you open Sunday?", lang="en-US", last=True)
    assert await socket.reply() == relay.HOLD["en"]
    gate.set()
    assert await socket.reply() == "We're closed on Sundays."
    assert (await the_call(line, demo)).fallback is None
    await socket.hang_up()


async def test_a_declined_question_is_still_apologised_for(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, says("", stop="refusal"), says("It is $120."))
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    assert "Could you say that again?" in await say(socket, "Something odd")
    assert await say(socket, "How much is a standard clean?") == "It is $120."
    assert (await the_call(line, demo)).fallback is None
    await socket.hang_up()


# The live connection fails


async def test_when_the_connection_fails_twilio_takes_the_message(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, failure("unavailable"))
    sid = await ring(line, number)
    failed = line.params(number, CallSid=sid, SessionStatus="failed")
    twiml = (await line.post(failed, path=ACTION)).text
    assert f'action="{line.origin}{MESSAGE}"' in twiml and 'input="speech"' in twiml
    assert calls.SPEECH_PROMPT["en"] in twiml and "<Record" not in twiml

    said = line.params(number, CallSid=sid, SpeechResult="This is  Dana.\nPlease call me back.")
    for _ in range(2):  # Twilio may repeat a request: the message is stored once
        response = await line.post(said, path=MESSAGE)
        assert calls.SPEECH_THANKS["en"] in response.text and "<Hangup" in response.text
    assert await words(line, demo) == [
        ("assistant", calls.SPEECH_PROMPT["en"]),
        ("user", "This is Dana. Please call me back."),
    ]
    call = await the_call(line, demo)
    assert (call.fallback, call.status) == ("speech", "failed")
    [email] = await owner_emails(auth, line, demo)
    assert "took a message by speech recognition" in email["text"]
    assert "This is Dana. Please call me back." in email["text"]


async def test_a_silent_caller_after_a_failure_is_told_to_call_back(
    line: Line, demo: Shop, number: str
) -> None:
    sid = await ring(line, number)
    await line.post(line.params(number, CallSid=sid, SessionStatus="failed"), path=ACTION)
    response = await line.post(line.params(number, CallSid=sid, SpeechResult=""), path=MESSAGE)
    assert calls.SPEECH_NOTHING["en"] in response.text
    assert await words(line, demo) == []


async def test_an_unsigned_message_is_refused(line: Line, demo: Shop, number: str) -> None:
    sid = await ring(line, number)
    response = await line.http.post(
        MESSAGE, data={"To": number, "CallSid": sid, "SpeechResult": "x"}
    )
    assert response.status_code == 403
    assert await words(line, demo) == []


async def test_a_message_for_a_call_we_never_had_is_ignored(
    line: Line, demo: Shop, number: str
) -> None:
    response = await line.post(line.params(number, SpeechResult="Hello"), path=MESSAGE)
    assert response.status_code == 200
    assert await words(line, demo) == []


# Fault switches


def test_the_claude_switch_replaces_the_model() -> None:
    settings = Settings(_env_file=None, app_env="test", fault_claude_off=True)
    assert isinstance(build_model(settings), SwitchedOffModel)
    assert settings.faults == ["claude_off"]


async def test_with_claude_switched_off_a_call_takes_a_message(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    auth.app.state.resources.model = SwitchedOffModel()
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    assert await say(socket, "Hi") == relay.TAKE_MESSAGE["en"]
    await socket.hang_up()


async def test_with_the_relay_switched_off_the_connection_is_refused(
    auth: Auth, line: Line, demo: Shop, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth.app.state.settings, "fault_relay_off", True)
    socket = await line.connect()
    assert not socket.accepted
    await socket.closed()


async def test_a_turn_that_cannot_even_start_takes_a_message(
    auth: Auth, line: Line, demo: Shop, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AppError(409, "busy", "Another reply is being written.")

    monkeypatch.setattr(turns, "prepare", refuse)
    sid = await ring(line, number)
    socket = await line.call(number, changes={"callSid": sid})
    assert await say(socket, "Hello?") == relay.TAKE_MESSAGE["en"]
    assert (await the_call(line, demo)).fallback == "message_mode"
    await socket.hang_up()
