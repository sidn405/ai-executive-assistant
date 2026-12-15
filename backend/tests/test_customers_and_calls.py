"""Calls are recorded, callers become customers, and what they said is erased on time."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app.agents.instructions import PHONE_RULES
from app.models import Call, Conversation, Customer, CustomerContact, Message
from app.services.calls import _customer_for as customer_for
from app.services.calls import erase_expired_transcripts
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model
from tests.demo import open_demo
from tests.phone import ACTION, Line, give_number, new_number
from tests.shop import Shop

CALLER = "+13125550142"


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


async def rows(line: Line, shop: Shop, model: Any) -> list[Any]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(select(model).order_by(model.created_at))).all())


async def ring(line: Line, number: str, caller: str = CALLER, **changes: str) -> dict[str, str]:
    params = line.params(number, From=caller, **changes)
    assert (await line.post(params)).status_code == 200
    return params


async def test_a_new_caller_becomes_a_customer_and_the_call_is_recorded(
    line: Line, demo: Shop, number: str
) -> None:
    params = await ring(line, number)
    [customer] = await rows(line, demo, Customer)
    [contact] = await rows(line, demo, CustomerContact)
    [call] = await rows(line, demo, Call)
    assert customer.source == "phone" and customer.display_name is None
    assert (contact.kind, contact.value, contact.customer_id) == ("phone", CALLER, customer.id)
    assert call.customer_id == customer.id and call.from_number == CALLER
    assert call.provider_call_id == params["CallSid"] and call.status == "ringing"
    kept = call.transcript_expires_at - call.created_at
    assert timedelta(days=90) - timedelta(minutes=1) < kept <= timedelta(days=90)


async def test_a_returning_caller_is_the_same_customer_and_a_repeat_changes_nothing(
    line: Line, demo: Shop, number: str
) -> None:
    first = await ring(line, number)
    assert (await line.post(first)).status_code == 200  # Twilio sending it again
    await ring(line, number)
    await ring(line, number, caller="+13125550143")
    calls = await rows(line, demo, Call)
    customers = await rows(line, demo, Customer)
    assert len(calls) == 3 and len(customers) == 2
    assert calls[0].customer_id == calls[1].customer_id != calls[2].customer_id


async def test_simultaneous_calls_from_a_new_number_make_one_customer(
    line: Line, demo: Shop, number: str
) -> None:
    await asyncio.gather(*(ring(line, number) for _ in range(6)))
    assert len(await rows(line, demo, Customer)) == 1
    assert len(await rows(line, demo, Call)) == 6


async def test_a_second_call_waits_for_the_first_to_create_the_customer(
    line: Line, demo: Shop
) -> None:
    """Forces the overlap: the first call has created the customer but not yet committed."""
    tenant = UUID(demo.id)
    created = asyncio.Event()

    async def first() -> UUID:
        async with line.database.tenant_session(tenant) as session:
            found = await customer_for(session, tenant, CALLER)
            created.set()
            await asyncio.sleep(0.3)
            return found

    async def second() -> UUID:
        await created.wait()
        async with line.database.tenant_session(tenant) as session:
            return await customer_for(session, tenant, CALLER)

    one, two = await asyncio.gather(first(), second())
    assert one == two
    assert len(await rows(line, demo, Customer)) == 1


@pytest.mark.parametrize("caller", ["anonymous", "", "client:alice", "+0123"])
async def test_a_withheld_number_is_recorded_without_a_customer(
    line: Line, demo: Shop, number: str, caller: str
) -> None:
    await ring(line, number, caller=caller)
    [call] = await rows(line, demo, Call)
    assert call.customer_id is None and call.from_number is None
    assert await rows(line, demo, Customer) == []


async def test_the_same_caller_is_a_different_customer_at_another_business(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    other = await open_demo(auth)
    other_number = new_number()
    await give_number(line.database, other.id, other_number)
    await ring(line, number)
    await ring(line, other_number)
    [mine], [theirs] = await rows(line, demo, Customer), await rows(line, other, Customer)
    assert mine.id != theirs.id


async def test_the_call_follows_the_conversation_to_its_end(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, says("It is $120."))
    params = await ring(line, number)
    socket = await line.call(number, changes={"callSid": params["CallSid"]})
    await socket.send(type="prompt", voicePrompt="Price?", lang="en-US", last=True)
    await socket.reply()
    [call] = await rows(line, demo, Call)
    [conversation] = await rows(line, demo, Conversation)
    assert (call.status, call.conversation_id) == ("in_progress", conversation.id)
    # Calls are told how to speak; the owner's own chat is not.
    assert PHONE_RULES in model.requests[0].platform_rules
    await socket.hang_up()

    ended = line.params(number, CallSid=params["CallSid"], SessionStatus="completed")
    assert (await line.post(ended | {"SessionDuration": "42"}, path=ACTION)).status_code == 200
    [call] = await rows(line, demo, Call)
    assert (call.status, call.duration_seconds) == ("completed", 42)
    assert call.ended_at is not None


async def test_a_failed_conversation_is_recorded_as_failed(
    line: Line, demo: Shop, number: str
) -> None:
    params = await ring(line, number)
    failed = line.params(number, CallSid=params["CallSid"], SessionStatus="failed")
    await line.post(failed, path=ACTION)
    [call] = await rows(line, demo, Call)
    assert call.status == "failed"
    assert call.duration_seconds is not None  # from the first ring, without a figure from Twilio


async def test_the_chat_is_not_given_the_phone_rules(auth: Auth, demo: Shop) -> None:
    model = use_model(auth, says("Hello."))
    await ask(demo, await new_chat(demo), "Hi")
    assert PHONE_RULES not in model.requests[0].platform_rules


async def test_intake_questions_reach_the_assistant(auth: Auth, demo: Shop) -> None:
    version = (await demo.get("assistant"))["version"]
    questions = ["What is the address?", "Do you have pets?"]
    saved = await demo.http.patch(
        "assistant", json={"version": version, "intake_questions": questions}
    )
    assert saved.status_code == 200, saved.text
    model = use_model(auth, says("Hello."))
    await ask(demo, await new_chat(demo), "Hi")
    settings = model.requests[0].business_settings
    assert '"questions_to_ask_callers"' in settings and "Do you have pets?" in settings


async def test_transcripts_are_kept_for_the_days_the_owner_chose(
    line: Line, demo: Shop, number: str
) -> None:
    assert (await demo.save(call_transcript_days=7)).status_code == 200
    await ring(line, number)
    [call] = await rows(line, demo, Call)
    assert call.transcript_expires_at - call.created_at <= timedelta(days=7)


async def test_expired_transcripts_are_erased_and_the_call_record_stays(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    """Through the background worker's hourly clean-up, as in production."""
    use_model(auth, says("It is $120."), says("Bye."))
    sessions = []
    for _ in range(2):
        params = await ring(line, number)
        socket = await line.call(number, changes={"callSid": params["CallSid"]})
        await socket.send(type="prompt", voicePrompt="Price?", lang="en-US", last=True)
        await socket.reply()
        await socket.hang_up()
        sessions.append(params["CallSid"])
    old, recent = sessions
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            update(Call)
            .where(Call.provider_call_id == old)
            .values(transcript_expires_at=func.now() - timedelta(seconds=1))
        )

    await auth.worker.clean_up()
    calls = {call.provider_call_id: call for call in await rows(line, demo, Call)}
    assert calls[old].transcript_erased_at is not None
    assert calls[recent].transcript_erased_at is None
    async with line.database.tenant_session(UUID(demo.id)) as session:
        left = await session.scalars(select(Message.conversation_id).distinct())
        titles = dict((await session.execute(select(Conversation.id, Conversation.title))).all())
    assert set(left) == {calls[recent].conversation_id}
    assert titles[calls[old].conversation_id] is None
    assert titles[calls[recent].conversation_id] == "Price?"
    # Running again finds nothing more.
    assert await erase_expired_transcripts(line.database) == 0
