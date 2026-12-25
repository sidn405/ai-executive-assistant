"""Answering rules: transfers to the owner, after hours, spam and blocked numbers."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.models import AnsweringRules, AuditEntry, Call, CallSummary, Membership, User
from app.services import answering, calls, outbox
from app.services.relay import UNANSWERED
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, DIAL, Line, Socket, give_number, new_number
from tests.shop import Shop, refused, set_membership

CALLER = "+13125550188"
OWNER_PHONE = "+12025550123"
OWN_NUMBER = "+13125550142"  # the business's existing number, forwarded to the assistant


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


@pytest.fixture
def open_now(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool | None]:
    """Whether the business is open, fixed for the test instead of read from the clock."""
    state: dict[str, bool | None] = {"open": True}

    async def fixed(access: Any) -> bool | None:
        return state["open"]

    monkeypatch.setattr(answering, "open_now", fixed)
    return state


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


async def set_rules(shop: Shop, **changes: Any) -> dict[str, Any]:
    version = (await shop.get("answering-rules"))["version"]
    response = await shop.http.patch("answering-rules", json={"version": version} | changes)
    assert response.status_code == 200, response.text
    saved: dict[str, Any] = response.json()
    return saved


async def the_call(line: Line, shop: Shop) -> Call:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        [call] = (await session.scalars(select(Call))).all()
    return call


async def ring(line: Line, number: str, caller: str = CALLER) -> dict[str, str]:
    params = line.params(number, From=caller)
    response = await line.post(params)
    assert response.status_code == 200
    return params | {"twiml": response.text}


async def talk(line: Line, number: str, sid: str, words: str, session: str | None = None) -> Socket:
    socket = await line.call(number, session=session, changes={"callSid": sid})
    await socket.send(type="prompt", voicePrompt=words, lang="en-US", last=True)
    return socket


# The rules themselves


async def test_the_owner_sets_the_rules(demo: Shop, line: Line) -> None:
    assert await demo.get("answering-rules") == {
        "transfer_number": None,
        "transfer_when": "never",
        "after_hours": "answer",
        "screen_spam": True,
        "blocked_numbers": [],
        "own_number": None,
        "forwarding": "none",
        "version": 0,
    }
    saved = await set_rules(
        demo,
        transfer_number="(202) 555-0123",
        transfer_when="open_hours",
        after_hours="message_only",
        blocked_numbers=["312 555 0100", "+13125550100", "+447700900123"],
    )
    assert saved["transfer_number"] == OWNER_PHONE and saved["version"] == 1
    assert saved["blocked_numbers"] == ["+13125550100", "+447700900123"]
    refused(await demo.http.patch("answering-rules", json={"version": 0}), 409, "changed_elsewhere")
    # The audit log names what changed, never the numbers.
    async with line.database.tenant_session(UUID(demo.id)) as session:
        [entry] = (
            await session.scalars(
                select(AuditEntry.changes).where(AuditEntry.action == "answering_rules.update")
            )
        ).all()
    assert entry == {
        "fields": ["after_hours", "blocked_numbers", "transfer_number", "transfer_when"]
    }


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"transfer_when": "always"}, 422, "transfer_number_needed"),
        ({"transfer_when": "emergency"}, 422, "transfer_number_needed"),
        ({"transfer_number": "12345"}, 422, "validation_failed"),
        ({"blocked_numbers": ["nope"]}, 422, "validation_failed"),
        ({"blocked_numbers": [f"+1312555{n:04d}" for n in range(201)]}, 422, "validation_failed"),
        ({"transfer_when": "sometimes"}, 422, "validation_failed"),
        ({"screen_spam": None}, 422, "validation_failed"),
        ({"forwarding": "all"}, 422, "own_number_needed"),
        ({"forwarding": "sometimes", "own_number": OWN_NUMBER}, 422, "validation_failed"),
        ({"forwarding": None}, 422, "validation_failed"),
        ({"own_number": "12345"}, 422, "validation_failed"),
        (
            {
                "own_number": OWNER_PHONE,
                "forwarding": "all",
                "transfer_number": "202-555-0123",
                "transfer_when": "always",
            },
            422,
            "transfer_loops",
        ),
    ],
)
async def test_unusable_rules_are_refused(
    demo: Shop, changes: dict[str, Any], status: int, code: str
) -> None:
    refused(await demo.http.patch("answering-rules", json={"version": 0} | changes), status, code)


async def test_an_existing_number_is_forwarded_without_a_transfer_loop(demo: Shop) -> None:
    saved = await set_rules(demo, own_number="(312) 555-0142", forwarding="all")
    assert (saved["own_number"], saved["forwarding"]) == (OWN_NUMBER, "all")
    # Every call to it comes here: transfers must ring another phone.
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="always")
    version = (await demo.get("answering-rules"))["version"]
    loop = {"version": version, "transfer_number": OWN_NUMBER}
    refused(await demo.http.patch("answering-rules", json=loop), 422, "transfer_loops")
    # Only unanswered calls come here: ringing it is fine, as is any number with transfers off.
    saved = await set_rules(demo, forwarding="unanswered", transfer_number=OWN_NUMBER)
    assert saved["transfer_number"] == OWN_NUMBER
    saved = await set_rules(demo, transfer_when="never", forwarding="all")
    assert saved["forwarding"] == "all"
    refused(
        await demo.http.patch(
            "answering-rules", json={"version": saved["version"], "transfer_when": "always"}
        ),
        422,
        "transfer_loops",
    )
    saved = await set_rules(demo, forwarding="none", own_number=None)
    assert saved["own_number"] is None


@pytest.mark.parametrize("role", ["admin", "member"])
async def test_only_the_owner_sees_or_changes_the_rules(demo: Shop, line: Line, role: str) -> None:
    await set_membership(line.database, demo, role=role)
    refused(await demo.http.get("answering-rules"), 403, "not_allowed")
    refused(await demo.http.patch("answering-rules", json={"version": 0}), 403, "not_allowed")


# Transfers


async def test_a_caller_is_put_through_and_comes_back_when_nobody_answers(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="open_hours")
    model = use_model(
        auth,
        uses("transfer_call"),
        says("Putting you through now."),
        says("Of course. What would you like me to pass on?"),
    )
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "Can I speak to the owner?")
    assert await socket.reply() == "Putting you through now."
    end = await socket.receive()  # only after the last words
    assert end["type"] == "end" and json.loads(end["handoffData"]) == {
        "kind": "transfer",
        "reason": None,
    }
    assert (await the_call(line, demo)).transfer_status == "requested"
    await socket.hang_up()

    # Twilio asks what next, and is told to ring the owner.
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    assert f'<Dial action="{line.origin}{DIAL}" timeout="20">{OWNER_PHONE}</Dial>' in response.text

    # Nobody answers, so the assistant takes the call back, in the same conversation.
    unanswered = line.params(
        number, CallSid=params["CallSid"], DialCallStatus="no-answer", CallStatus="in-progress"
    )
    response = await line.post(unanswered, path=DIAL)
    assert calls.NOT_ANSWERED["en"] in response.text and "<ConversationRelay" in response.text
    assert (await the_call(line, demo)).transfer_status == "unanswered"
    socket = await talk(line, number, params["CallSid"], "Tell them Dana called.")
    assert await socket.reply() == "Of course. What would you like me to pass on?"
    last = model.requests[-1].messages
    assert last[0]["content"][0]["text"] == "Can I speak to the owner?"  # the earlier part
    assert last[-1]["content"][-1]["text"] == UNANSWERED
    await socket.hang_up()

    ended = line.params(number, CallSid=params["CallSid"], SessionStatus="completed")
    await line.post(ended, path=ACTION)
    use_model(auth, uses("record_call_summary", **SUMMARY))
    [email] = [
        e for e in await auth.emails(await owner_email(line, demo)) if "Call from" in e["subject"]
    ]
    assert "tried to put the caller through to you, but nobody answered" in email["text"]


async def test_an_answered_transfer_ends_the_call(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="always")
    use_model(
        auth,
        uses("transfer_call"),
        says("Putting you through."),
        uses("record_call_summary", **SUMMARY),
    )
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    await socket.reply()
    end = await socket.receive()
    await socket.hang_up()
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    done = line.params(number, CallSid=params["CallSid"], DialCallStatus="completed")
    response = await line.post(done, path=DIAL)
    assert "<Hangup" in response.text
    call = await the_call(line, demo)
    assert (call.status, call.transfer_status) == ("completed", "answered")
    [email] = [
        e for e in await auth.emails(await owner_email(line, demo)) if "Call from" in e["subject"]
    ]
    assert "put the caller through to you, and you answered" in email["text"]


async def test_a_caller_who_hangs_up_while_the_owner_is_rung_ends_the_call(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    params = await ring(line, number)
    gone = line.params(
        number, CallSid=params["CallSid"], DialCallStatus="no-answer", CallStatus="completed"
    )
    assert "<Hangup" in (await line.post(gone, path=DIAL)).text
    assert (await the_call(line, demo)).ended_at is not None


@pytest.mark.parametrize(
    ("when", "is_open"), [("never", True), ("open_hours", False), ("open_hours", None)]
)
async def test_no_transfer_outside_the_rules(
    auth: Auth,
    line: Line,
    demo: Shop,
    number: str,
    open_now: dict[str, bool | None],
    when: str,
    is_open: bool | None,
) -> None:
    open_now["open"] = is_open
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when=when)
    model = use_model(auth, uses("transfer_call"), says("I can take a message."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    assert await socket.reply() == "I can take a message."
    result = model.last_result
    assert result["is_error"] and "not available right now" in result["content"]
    assert '"transfers_available_now": "no"' in model.requests[0].business_settings
    assert (await the_call(line, demo)).transfer_status is None
    await socket.hang_up()


def test_only_a_number_forwarding_every_call_stops_transfers_to_it() -> None:
    same = answering.Rules(
        transfer_number=OWN_NUMBER, transfer_when="always", own_number=OWN_NUMBER
    )
    assert same.transfers_now(True)
    # Unanswered calls come back only if the owner misses the transfer too: still allowed.
    assert replace(same, forwarding="unanswered").transfers_now(True)
    assert not replace(same, forwarding="all").transfers_now(True)
    assert replace(same, forwarding="all", transfer_number=OWNER_PHONE).transfers_now(True)


# Only for an emergency


@pytest.mark.parametrize("is_open", [True, False, None])
async def test_an_emergency_is_put_through_at_any_hour(
    auth: Auth,
    line: Line,
    demo: Shop,
    number: str,
    open_now: dict[str, bool | None],
    is_open: bool | None,
) -> None:
    open_now["open"] = is_open
    await set_rules(
        demo, transfer_number=OWNER_PHONE, transfer_when="emergency", after_hours="message_only"
    )
    model = use_model(
        auth, uses("transfer_call", emergency=True), says("Call 911 first. Putting you through.")
    )
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "Water is pouring through my ceiling!")
    await socket.reply()
    settings = model.requests[0].business_settings
    assert '"transfers_available_now": "only_in_an_emergency"' in settings
    assert ("An emergency can still be put through" in settings) == (is_open is False)
    assert "contact the local emergency services" in model.last_result["content"]
    end = await socket.receive()
    assert json.loads(end["handoffData"]) == {"kind": "transfer", "reason": "emergency"}
    await socket.hang_up()
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    assert f">{OWNER_PHONE}</Dial>" in response.text


async def test_without_an_emergency_the_caller_is_not_put_through(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="emergency")
    model = use_model(auth, uses("transfer_call"), says("I can take a message."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    assert await socket.reply() == "I can take a message."
    assert model.last_result["is_error"]
    assert "only in an emergency" in model.last_result["content"]
    assert (await the_call(line, demo)).transfer_status is None
    await socket.hang_up()


async def test_narrowing_to_emergencies_stops_an_ordinary_transfer_under_way(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="always")
    use_model(auth, uses("transfer_call"), says("Putting you through."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    await socket.reply()
    end = await socket.receive()
    await socket.hang_up()
    await set_rules(demo, transfer_when="emergency")
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    assert "<Dial" not in response.text


def test_calling_it_an_emergency_does_not_widen_the_other_choices() -> None:
    rules = answering.Rules(transfer_number=OWNER_PHONE)
    assert not rules.transfers_now(True, emergency=True)
    assert not replace(rules, transfer_when="open_hours").transfers_now(False, emergency=True)


# Numbers that would bring the call straight back


async def test_the_assistants_own_number_is_never_rung(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    # Harmless while nobody is put through, so other changes can still be saved.
    saved = await set_rules(demo, transfer_number=number, screen_spam=False)
    changes = {"version": saved["version"], "transfer_when": "emergency"}
    refused(await demo.http.patch("answering-rules", json=changes), 422, "transfer_to_assistant")
    # Saved some other way, or the number was connected later.
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(AnsweringRules).values(transfer_when="always"))
    model = use_model(auth, uses("transfer_call"), says("I can take a message."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    await socket.reply()
    assert model.last_result["is_error"]
    await socket.hang_up()


async def test_a_transfer_never_rings_a_number_that_forwards_every_call_back(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWN_NUMBER, transfer_when="always")
    # Saved some other way than the rules page, which refuses it.
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            update(AnsweringRules).values(own_number=OWN_NUMBER, forwarding="all")
        )
    model = use_model(auth, uses("transfer_call"), says("I can take a message."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    assert await socket.reply() == "I can take a message."
    assert model.last_result["is_error"]
    assert '"transfers_available_now": "no"' in model.requests[0].business_settings
    await socket.hang_up()
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": '{"kind": "transfer"}'}, path=ACTION)
    assert "<Dial" not in response.text


async def test_rules_changed_during_the_call_still_stop_the_transfer(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="always")
    use_model(auth, uses("transfer_call"), says("Putting you through."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "The owner, please.")
    await socket.reply()
    end = await socket.receive()
    await socket.hang_up()
    await set_rules(demo, transfer_when="never")
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    assert "<Dial" not in response.text and calls.NOT_ANSWERED["en"] in response.text


async def test_a_handoff_that_was_never_asked_for_rings_nobody(
    line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    await set_rules(demo, transfer_number=OWNER_PHONE, transfer_when="always")
    params = await ring(line, number)
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": '{"kind": "transfer"}'}, path=ACTION)
    assert "<Dial" not in response.text


async def test_chat_cannot_transfer_or_end_anything(auth: Auth, demo: Shop) -> None:
    model = use_model(auth, uses("transfer_call"), says("Sorry."))
    await ask(demo, await new_chat(demo), "Put me through")
    assert {"transfer_call", "end_call"}.isdisjoint(t.name for t in model.requests[0].tools)
    assert (
        model.last_result["is_error"] and model.last_result["content"] == "There is no such tool."
    )
    assert "call_handling" not in model.requests[0].business_settings


async def test_the_owner_can_switch_the_controls_off(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    put = await demo.http.put(
        "assistant/permissions", json={"permissions": {"transfer_call": "deny"}}
    )
    assert put.status_code == 200
    model = use_model(auth, says("Hello."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "Hi")
    await socket.reply()
    names = {t.name for t in model.requests[0].tools}
    assert "end_call" in names and "transfer_call" not in names
    await socket.hang_up()


# After hours


async def test_after_hours_the_assistant_is_told_to_take_messages(
    auth: Auth, line: Line, demo: Shop, number: str, open_now: dict[str, bool | None]
) -> None:
    open_now["open"] = False
    await set_rules(demo, after_hours="message_only")
    model = use_model(auth, says("We're closed, but I can take a message."))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "Hi")
    await socket.reply()
    settings = model.requests[0].business_settings
    assert '"open_now": "no"' in settings and "The business is closed. Say so" in settings
    await socket.hang_up()

    open_now["open"] = True
    model = use_model(auth, says("Hello."))
    socket = await talk(line, number, params["CallSid"], "Hi", session="VX" + "1" * 32)
    await socket.reply()
    assert "The business is closed" not in model.requests[0].business_settings
    await socket.hang_up()


# Spam and blocked numbers


async def test_a_sales_call_is_ended_and_not_emailed(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(
        auth,
        uses("end_call", reason="spam"),
        says("Thanks, we're not interested. Goodbye."),
        uses("record_call_summary", **SUMMARY),
    )
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "This is about your car's warranty.")
    await socket.reply()
    end = await socket.receive()
    assert json.loads(end["handoffData"]) == {"kind": "end", "reason": "spam"}
    await socket.hang_up()
    over = line.params(number, CallSid=params["CallSid"], SessionStatus="ended")
    response = await line.post(over | {"HandoffData": end["handoffData"]}, path=ACTION)
    assert "<Hangup" in response.text
    emails = await auth.emails(await owner_email(line, demo))
    assert not [e for e in emails if "Call from" in e["subject"]]
    call = await the_call(line, demo)
    assert call.screened_as_spam and call.status == "completed"
    async with line.database.tenant_session(UUID(demo.id)) as session:
        assert len((await session.scalars(select(CallSummary))).all()) == 1  # kept to check


async def test_with_screening_off_nothing_is_ended_as_spam(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await set_rules(demo, screen_spam=False)
    model = use_model(auth, uses("end_call", reason="spam"), says("Can I take a message?"))
    params = await ring(line, number)
    socket = await talk(line, number, params["CallSid"], "Special offer!")
    assert await socket.reply() == "Can I take a message?"
    assert model.last_result["is_error"]
    assert not (await the_call(line, demo)).screened_as_spam
    await socket.hang_up()


async def test_a_blocked_number_is_turned_away_unrecorded(
    line: Line, demo: Shop, number: str
) -> None:
    await set_rules(demo, blocked_numbers=[CALLER])
    params = await ring(line, number)
    assert calls.BLOCKED["en"] in params["twiml"] and "<Hangup" in params["twiml"]
    async with line.database.tenant_session(UUID(demo.id)) as session:
        assert (await session.scalars(select(Call))).all() == []
    other = await ring(line, number, caller="+13125550111")
    assert "<ConversationRelay" in other["twiml"]


SUMMARY: dict[str, Any] = {
    "caller_name": "Dana",
    "reason": "Wanted the owner.",
    "summary": "Dana asked for the owner.",
    "message": None,
    "answers": [],
    "owner_decisions": [],
    "urgent": False,
}


async def owner_email(line: Line, shop: Shop) -> str:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        email = await session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.role == "owner")
        )
    assert email
    return str(email)
