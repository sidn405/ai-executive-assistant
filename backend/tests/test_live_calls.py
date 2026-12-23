"""The live conversation on a call, through the pretend Twilio line."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import Conversation, Message
from app.services.calls import CallerLine
from tests.browser import Auth
from tests.chat import says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, Line, give_number, new_number
from tests.shop import Shop

PRICE = "How much is a standard home clean?"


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


def asked(request: Any) -> list[str]:
    """The texts in the last thing sent to the model as the caller's turn."""
    return [block["text"] for block in request.messages[-1]["content"]]


async def stored(line: Line, demo: Shop) -> list[Conversation]:
    async with line.database.tenant_session(UUID(demo.id)) as session:
        found = await session.scalars(select(Conversation).where(Conversation.channel == "phone"))
        return list(found)


async def test_the_caller_hears_the_answer_as_it_is_written(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, uses("list_services"), says("A standard home clean is $120."))
    call = await line.call(number)
    await call.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    assert await call.reply() == "A standard home clean is $120."
    assert len(model.requests) == 2
    await call.hang_up()

    [conversation] = await stored(line, demo)
    assert conversation.user_id is None and conversation.title == PRICE
    async with line.database.tenant_session(UUID(demo.id)) as session:
        messages = (await session.scalars(select(Message).order_by(Message.sequence))).all()
    assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]
    # Calls never appear among the owner's own chats.
    assert await demo.get("conversations") == []


async def test_partial_speech_and_other_messages_are_ignored(
    auth: Auth, line: Line, number: str
) -> None:
    model = use_model(auth, says("Hello!"))
    call = await line.call(number)
    await call.send(type="prompt", voicePrompt="How much", lang="en-US", last=False)
    await call.send(type="dtmf", digit="1")
    await call.send(type="info", name="configUpdated", value={})
    await call.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    assert await call.reply() == "Hello!"
    assert len(model.requests) == 1
    await call.hang_up()


async def test_an_interrupted_reply_keeps_only_what_was_heard(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(
        auth,
        says("A standard home clean is $120, and it takes about two hours."),
        says("Yes, on Saturdays too."),
    )
    call = await line.call(number)
    await call.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    await call.reply()
    heard = "A standard home clean is $120"
    await call.send(type="interrupt", utteranceUntilInterrupt=heard, durationUntilInterruptMs=900)
    await call.send(type="prompt", voicePrompt="Do you work weekends?", lang="en-US", last=True)
    assert await call.reply() == "Yes, on Saturdays too."
    question, note = asked(model.requests[1])
    assert question == "Do you work weekends?"
    assert "interrupted your last reply" in note and f'heard only: "{heard}"' in note
    assert "not from the caller" in note
    await call.hang_up()


async def test_a_reply_cut_off_while_being_written_is_not_kept(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    pause = asyncio.Event()
    model = use_model(auth, says("It is $120."), says("We clean homes."), pause=pause)
    call = await line.call(number)
    await call.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    async with asyncio.timeout(5):
        while not model.requests:  # noqa: ASYNC110 - until the reply is being written
            await asyncio.sleep(0.01)
    await call.send(type="interrupt", utteranceUntilInterrupt="", durationUntilInterruptMs=10)
    pause.set()
    await call.send(type="prompt", voicePrompt="What do you clean?", lang="en-US", last=True)
    assert await call.reply() == "We clean homes."
    question, note = asked(model.requests[1])
    assert question == "What do you clean?"
    assert f'the caller said: "{PRICE}"' in note and 'heard only: ""' in note
    # The unfinished reply was never stored, so the model does not see it as said.
    history = [m["content"][0].get("text") for m in model.requests[1].messages[:-1]]
    assert "It is $120." not in history
    await call.hang_up()


async def test_an_interruption_before_the_reply_begins_does_not_stop_the_next_one(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, says("We clean homes."), says("We clean homes."))
    call = await line.call(number)
    # With no pause between them, the interruption is read before the reply has started.
    await call.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    await call.send(type="interrupt", utteranceUntilInterrupt="", durationUntilInterruptMs=10)
    await call.send(type="prompt", voicePrompt="What do you clean?", lang="en-US", last=True)
    assert await call.reply() == "We clean homes."
    await call.hang_up()


async def test_interrupting_the_greeting_is_noted_as_such(
    auth: Auth, line: Line, number: str
) -> None:
    model = use_model(auth, says("Sure."))
    call = await line.call(number)
    await call.send(
        type="interrupt", utteranceUntilInterrupt="Thank you for", durationUntilInterruptMs=5
    )
    await call.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    await call.reply()
    assert "interrupted the greeting" in asked(model.requests[0])[1]
    await call.hang_up()


async def test_a_reconnected_call_carries_on_where_it_left_off(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, says("It is $120."), says("About two hours."), says("Hello!"))
    call = await line.call(number, session="VX" + "1" * 32)
    await call.send(type="prompt", voicePrompt=PRICE, lang="en-US", last=True)
    await call.reply()
    await call.send(type="interrupt", utteranceUntilInterrupt="It is", durationUntilInterruptMs=5)
    await call.hang_up()  # the connection drops

    again = await line.call(number, session="VX" + "1" * 32, reconnect=True)
    await again.send(type="prompt", voicePrompt="How long does it take?", lang="en-US", last=True)
    assert await again.reply() == "About two hours."
    history = model.requests[1].messages
    assert history[0]["content"][0]["text"] == PRICE
    assert 'heard only: "It is"' in asked(model.requests[1])[1]  # kept across the drop
    await again.hang_up()
    assert len(await stored(line, demo)) == 1

    other = await line.call(number)  # a new call starts afresh
    await other.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    await other.reply()
    assert len(model.requests[2].messages) == 1
    await other.hang_up()


async def test_an_unsigned_or_wrongly_signed_connection_is_refused(
    line: Line, demo: Shop, number: str
) -> None:
    for socket in (await line.connect(signed=False), await line.connect(key="not-our-key")):
        assert not socket.accepted
        await socket.closed()
    assert await stored(line, demo) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"accountSid": "AC" + "9" * 32},  # another Twilio account
        {"to": "+13125550000"},  # a number no business has
    ],
)
async def test_a_call_that_is_not_ours_is_closed(
    line: Line, demo: Shop, number: str, changes: dict[str, str]
) -> None:
    call = await line.call(number, changes=changes)
    assert await call.closed() == 1008
    assert await stored(line, demo) == []


async def test_nothing_may_come_before_setup(line: Line) -> None:
    socket = await line.connect()
    await socket.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    assert await socket.closed() == 1008


async def test_malformed_messages_are_skipped(auth: Auth, line: Line, number: str) -> None:
    use_model(auth, says("Hello!"))
    call = await line.call(number)
    await call.send(type="prompt", last=True)  # no voicePrompt
    await call.send(type="prompt", voicePrompt=42, last=True)
    await call.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    assert await call.reply() == "Hello!"
    await call.hang_up()


async def test_when_the_conversation_fails_the_caller_is_asked_for_a_message(
    line: Line, demo: Shop, number: str
) -> None:
    params = line.params(number, SessionStatus="failed", ErrorCode="39001")
    response = await line.post(params, path=ACTION)
    assert response.status_code == 200
    assert "having trouble" in response.text and "<Gather" in response.text

    finished = await line.post(line.params(number, SessionStatus="completed"), path=ACTION)
    assert "<Say" not in finished.text and "<Hangup" in finished.text

    forged = await line.post(line.params(number, SessionStatus="failed"), "x", path=ACTION)
    assert forged.status_code == 403


async def test_a_caller_cannot_do_what_needs_a_member(line: Line, demo: Shop) -> None:
    caller = CallerLine(line.database, UUID(demo.id))
    for role in ("admin", "owner"):
        with pytest.raises(AppError):
            async with caller.open(role):
                pass
    access: Access
    async with caller.open("member") as access:
        assert access.user_id is None and access.role == "caller"
