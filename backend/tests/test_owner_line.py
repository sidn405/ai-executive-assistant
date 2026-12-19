"""The owner's phone line: a PIN on the keypad, then their own tools."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection
from structlog.testing import capture_logs

from app.agents.instructions import OWNER_RULES
from app.auth.tenancy import Access
from app.models import (
    Appointment,
    AuditEntry,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
    Message,
    OwnerLine,
    Task,
    User,
)
from app.services import briefing, owner_line, owner_tools
from tests.browser import Auth
from tests.chat import ScriptedModel, failure, says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, Line, Socket, give_number, new_number
from tests.shop import Shop, refused, set_membership

OWNER = "+12025550123"
STRANGER = "+13125550188"
PIN = "482915"
PIN_PATH = "/api/v1/webhooks/twilio/owner-pin"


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
    response = await demo.http.put("owner-line", json={"phone": OWNER, "pin": PIN})
    assert response.status_code == 200, response.text
    return number


async def rows(line: Line, shop: Shop, model: Any) -> list[Any]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(select(model))).all())


async def ring(line: Line, number: str, caller: str = OWNER) -> dict[str, str]:
    params = line.params(number, From=caller)
    response = await line.post(params)
    assert response.status_code == 200
    return params | {"twiml": response.text}


async def enter(line: Line, call: dict[str, str], pin: str, attempt: int = 1) -> str:
    params = {k: v for k, v in call.items() if k != "twiml"} | {"Digits": pin}
    response = await line.post(params, path=f"{PIN_PATH}?attempt={attempt}")
    assert response.status_code == 200, response.text
    return response.text


async def opened(line: Line, number: str) -> tuple[Socket, str]:
    """The owner, connected after the right PIN, and the call's id."""
    call = await ring(line, number)
    assert "<ConversationRelay" in await enter(line, call, PIN)
    return await line.call(number, changes={"callSid": call["CallSid"]}), call["CallSid"]


async def say(socket: Socket, words: str) -> str:
    await socket.send(type="prompt", voicePrompt=words, lang="en-US", last=True)
    return await socket.reply()


async def press(socket: Socket, digit: str) -> str:
    await socket.send(type="dtmf", digit=digit)
    return await socket.reply()


async def booked(shop: Shop, days: int = 3, hour: int = 10, name: str = "Dana Reyes") -> Any:
    """A confirmed two-hour appointment, days from now."""
    customer = await shop.http.post("customers", json={"display_name": name})
    assert customer.status_code == 201, customer.text
    zone = await zone_of(shop)
    day = datetime.now(zone).date() + timedelta(days=days)
    response = await shop.http.post(
        "appointments",
        json={
            "title": "Deep clean",
            "minutes": 120,
            "starts_at": datetime.combine(day, time(hour), zone).isoformat(),
            "customer_id": customer.json()["id"],
        },
    )
    assert response.status_code == 201, response.text
    return (await shop.get("appointments"))[-1]  # as later lookups show it


async def zone_of(shop: Shop) -> ZoneInfo:
    return ZoneInfo((await shop.get("business-profile"))["timezone"])


def ref(appointment: Any) -> str:
    return owner_tools.reference(UUID(appointment["id"]))


def result(model: ScriptedModel) -> Any:
    return json.loads(model.last_result["content"])


# Setting it up


async def test_the_owner_sets_changes_and_removes_the_line(demo: Shop, line: Line) -> None:
    off = {"phone": None, "locked": False, "wrong_tries": 0}
    assert await demo.get("owner-line") == off
    for pin in (PIN, "71936402"):
        response = await demo.http.put("owner-line", json={"phone": "(202) 555-0123", "pin": pin})
        assert response.json() == off | {"phone": OWNER}
        assert pin not in response.text
    [saved] = await rows(line, demo, OwnerLine)
    assert saved.pin_hash.startswith("$argon2id$")
    assert (await demo.http.delete("owner-line")).status_code == 204
    assert await demo.get("owner-line") == off
    entries = [a for a in await rows(line, demo, AuditEntry) if a.target_type == "owner_line"]
    assert sorted(a.action for a in entries) == [
        "owner_line.remove",
        "owner_line.update",
        "owner_line.update",
    ]
    assert PIN not in str([a.changes for a in entries])


@pytest.mark.parametrize(
    ("pin", "code"),
    [
        ("12345", "invalid"),
        ("123456789", "invalid"),
        ("48291a", "invalid"),
        ("٤٨٢٩١٥", "invalid"),
        ("111111", "weak_pin"),
        ("121212", "weak_pin"),
        ("345678", "weak_pin"),
        ("890123", "weak_pin"),
        ("987654", "weak_pin"),
        ("555012", "weak_pin"),
    ],
)
async def test_unusable_pins_are_refused(demo: Shop, pin: str, code: str) -> None:
    response = await demo.http.put("owner-line", json={"phone": OWNER, "pin": pin})
    assert response.status_code == 422
    assert (response.json()["code"] == "weak_pin") == (code == "weak_pin")
    assert pin not in response.text
    assert (await demo.get("owner-line"))["phone"] is None


@pytest.mark.parametrize("role", ["admin", "member"])
async def test_only_an_owner_has_a_line(demo: Shop, line: Line, number: str, role: str) -> None:
    await set_membership(line.database, demo, role=role)
    body = {"phone": OWNER, "pin": PIN}
    refused(await demo.http.get("owner-line"), 403, "not_allowed")
    refused(await demo.http.put("owner-line", json=body), 403, "not_allowed")
    refused(await demo.http.delete("owner-line"), 403, "not_allowed")
    # Nor does the line they set as an owner still open.
    assert "<Gather" not in (await ring(line, number))["twiml"]


async def test_two_owners_cannot_share_a_phone(demo: Shop, line: Line) -> None:
    other = uuid4()
    async with line.database.tenant_session(UUID(demo.id)) as session:
        session.add(User(id=other, email=f"{other}@example.com", password_hash="x", full_name="A"))
        await session.flush()
        await session.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role) "
                "VALUES (:tenant, :user, 'owner')"
            ),
            {"tenant": demo.id, "user": other},
        )
        session.add(
            OwnerLine(tenant_id=UUID(demo.id), user_id=other, phone=OWNER, pin_hash="not-a-hash")
        )
    response = await demo.http.put("owner-line", json={"phone": OWNER, "pin": PIN})
    refused(response, 409, "phone_in_use")


# The PIN


async def test_the_right_pin_opens_the_line(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    call = await ring(line, number)
    assert "<Gather " in call["twiml"] and 'input="dtmf"' in call["twiml"]
    assert "<ConversationRelay" not in call["twiml"]
    assert await rows(line, demo, Call) == []  # nothing is kept before the PIN
    twiml = await enter(line, call, PIN)
    assert 'dtmfDetection="true"' in twiml and "What can I do for you?" in twiml
    model = use_model(auth, uses("owner_day"), says("Nothing today."))
    socket = await line.call(number, changes={"callSid": call["CallSid"]})
    assert await say(socket, "What's on?") == "Nothing today."
    request = model.requests[0]
    assert request.platform_rules == OWNER_RULES
    names = {tool.name for tool in request.tools}
    assert names and all(name.startswith("owner_") for name in names)
    await socket.hang_up()
    [stored] = await rows(line, demo, Call)
    assert stored.owner_id is not None and stored.customer_id is None
    assert await rows(line, demo, Customer) == []
    [entry] = [a for a in await rows(line, demo, AuditEntry) if a.action == "owner_line.open"]
    assert (entry.actor_type, entry.actor_id) == ("user", stored.owner_id)


async def test_a_wrong_pin_gets_nothing(auth: Auth, line: Line, demo: Shop, number: str) -> None:
    model = use_model(auth)
    call = await ring(line, number)
    for attempt in (1, 2):
        twiml = await enter(line, call, "000111", attempt)
        assert "<Gather" in twiml and f"attempt={attempt + 1}" in twiml
        assert "<ConversationRelay" not in twiml
    last = await enter(line, call, "000111", 3)
    assert "<Hangup" in last and "<Gather" not in last and "<ConversationRelay" not in last
    assert await rows(line, demo, Call) == [] and model.requests == []
    assert (await demo.get("owner-line"))["wrong_tries"] == 3


async def test_five_wrong_in_a_row_lock_the_line_until_a_new_pin(
    line: Line, demo: Shop, number: str
) -> None:
    first, second = await ring(line, number), await ring(line, number)
    for attempt in (1, 2, 3):
        await enter(line, first, "000111", attempt)
    assert "<Gather" in await enter(line, second, "000111", 1)
    assert "locked" in await enter(line, second, "000111", 2)
    assert (await demo.get("owner-line"))["locked"] is True
    # Even the right PIN, on that call or a new one.
    assert "<ConversationRelay" not in await enter(line, second, PIN, 3)
    again = await ring(line, number)
    assert "locked" in again["twiml"] and "<Gather" not in again["twiml"]
    assert await rows(line, demo, Call) == []
    [entry] = [a for a in await rows(line, demo, AuditEntry) if a.action == "owner_line.lock"]
    assert (entry.actor_type, entry.actor_id) == ("system", None)  # it may not have been them

    new = "739164"
    await demo.http.put("owner-line", json={"phone": OWNER, "pin": new})
    assert "<ConversationRelay" in await enter(line, await ring(line, number), new)


async def test_the_right_pin_clears_earlier_mistakes(line: Line, demo: Shop, number: str) -> None:
    call = await ring(line, number)
    for attempt in (1, 2):
        await enter(line, call, "000111", attempt)
    assert "<ConversationRelay" in await enter(line, call, PIN, 3)
    assert (await demo.get("owner-line"))["wrong_tries"] == 0


async def test_many_calls_at_once_get_no_extra_tries(line: Line, demo: Shop, number: str) -> None:
    rung = [await ring(line, number) for _ in range(12)]
    said = await asyncio.gather(*(enter(line, call, "000111") for call in rung))
    assert sum("<Gather" in twiml for twiml in said) == owner_line.MOST_WRONG - 1
    assert (await demo.get("owner-line"))["wrong_tries"] == owner_line.MOST_WRONG


async def test_a_repeated_request_is_counted_once(line: Line, demo: Shop, number: str) -> None:
    call = await ring(line, number)
    assert await enter(line, call, "000111") == await enter(line, call, "000111")
    assert (await demo.get("owner-line"))["wrong_tries"] == 1
    assert await enter(line, call, PIN, 2) == await enter(line, call, PIN, 2)
    assert len(await rows(line, demo, Call)) == 1


async def test_the_pin_is_never_logged_or_kept(
    auth: Auth, line: Line, demo: Shop, number: str, owner: AsyncConnection
) -> None:
    use_model(auth, says("Hello."))
    with capture_logs() as logs:
        call = await ring(line, number)
        await enter(line, call, "000111")
        await enter(line, call, PIN, 2)
        socket = await line.call(number, changes={"callSid": call["CallSid"]})
        await say(socket, "Hi")
        await socket.hang_up()
    assert logs
    redis = auth.app.state.resources.redis
    kept = [await redis.get(key) async for key in redis.scan_iter("t:*")]
    everything = str(
        [logs, kept, [m.content for m in await rows(line, demo, Message)]]
        + [a.changes for a in await rows(line, demo, AuditEntry)]
    )
    events = str((await owner.execute(text("SELECT event_key FROM webhook_events"))).all())
    for pin in (PIN, "000111"):
        assert pin not in everything and f":{pin}" not in events
    assert OWNER not in str(logs)


async def test_only_the_owners_phone_is_asked_for_a_pin(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    call = await ring(line, number, STRANGER)
    assert "<ConversationRelay" in call["twiml"] and "PIN" not in call["twiml"]
    assert "dtmfDetection" not in call["twiml"]
    # Knowing the address and the PIN doesn't help from another phone.
    twiml = await enter(line, call, PIN)
    assert "<ConversationRelay" not in twiml
    [stored] = await rows(line, demo, Call)
    assert stored.owner_id is None
    # A keypad press from a caller does nothing.
    model = use_model(auth, says("Hello!"))
    socket = await line.call(number, changes={"callSid": call["CallSid"]})
    await socket.send(type="dtmf", digit="1")
    assert await say(socket, "Hi") == "Hello!"
    assert not any(tool.name.startswith("owner_") for tool in model.requests[0].tools)
    await socket.hang_up()


async def test_the_phone_of_one_business_opens_no_other(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    other = await open_demo(auth)
    theirs = new_number()
    await give_number(line.database, other.id, theirs)
    assert "<Gather" not in (await ring(line, theirs))["twiml"]
    await other.http.aclose()


async def test_just_pound_is_an_ordinary_call(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    call = await ring(line, number)
    twiml = await enter(line, call, "")
    assert "<ConversationRelay" in twiml and "What can I do for you?" not in twiml
    model = use_model(auth, says("Hello!"))
    socket = await line.call(number, changes={"callSid": call["CallSid"]})
    await say(socket, "Hi")
    assert not any(tool.name.startswith("owner_") for tool in model.requests[0].tools)
    await socket.hang_up()
    [stored] = await rows(line, demo, Call)
    assert stored.owner_id is None
    assert (await demo.get("owner-line"))["wrong_tries"] == 0


async def test_the_pin_address_needs_twilios_signature(line: Line, number: str) -> None:
    params = line.params(number, From=OWNER, Digits=PIN)
    response = await line.post(params, "wrong", path=f"{PIN_PATH}?attempt=1")
    assert response.status_code == 403


# What the owner can do


async def test_the_day_comes_from_the_records(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    visit = await booked(demo)
    zone = await zone_of(demo)
    starts = datetime.fromisoformat(visit["starts_at"]).astimezone(zone)
    due = datetime.combine(starts.date(), time(9), zone).isoformat()
    await demo.http.post("tasks", json={"title": "Buy gloves", "due_at": due})
    model = use_model(auth, uses("owner_day", day=str(starts.date())), says("One visit."))
    socket, _ = await opened(line, number)
    await say(socket, "What's on?")
    facts = result(model)
    [found] = facts["appointments"]
    assert (found["customer"], found["title"]) == ("Dana Reyes", "Deep clean")
    assert found["start"].endswith(f"{starts:%Y-%m-%d} 10:00") and found["ref"] == ref(visit)
    assert [t["title"] for t in facts["tasks_due"]] == ["Buy gloves"]
    await socket.hang_up()


async def test_an_appointment_moves_only_when_the_owner_presses_1(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    visit = await booked(demo)
    zone = await zone_of(demo)
    starts = datetime.fromisoformat(visit["starts_at"]).astimezone(zone)
    wanted = starts + timedelta(days=1, hours=4)
    model = use_model(
        auth,
        uses("owner_find_appointments", query="dana"),
        uses(
            "owner_propose_change",
            ref=ref(visit),
            change="move",
            new_start=f"{wanted:%Y-%m-%d %H:%M}",
        ),
        says("Here is the change."),
        says("Please press 1."),
        says("It's moved."),
    )
    socket, sid = await opened(line, number)
    assert await say(socket, "Move Dana to the next day at two") == "Here is the change."
    read_out = await socket.reply()
    assert "Move Deep clean for Dana Reyes" in read_out and "Press 1 to confirm" in read_out
    assert f"{wanted:%A, %B} {wanted.day} at 2:00 PM" in read_out
    assert (await demo.get("appointments"))[0]["starts_at"] == visit["starts_at"]

    # Saying yes is not enough: whatever is said, the model has no way to confirm.
    assert await say(socket, "Yes, I press 1") == "Please press 1."
    assert "Still waiting for the owner to press 1" in str(model.requests[3].messages[-1])
    assert (await demo.get("appointments"))[0]["starts_at"] == visit["starts_at"]

    assert await press(socket, "1") == owner_tools.DONE["en"]
    [moved] = await demo.get("appointments")
    assert datetime.fromisoformat(moved["starts_at"]) == wanted
    assert await press(socket, "1") == owner_tools.NOTHING["en"]  # once only

    await say(socket, "Did it move?")
    assert "The owner pressed 1" in str(model.requests[4].messages[-1])
    await socket.hang_up()
    [stored] = await rows(line, demo, Call)
    [entry] = [
        a
        for a in await rows(line, demo, AuditEntry)
        if a.action == "appointment.update" and a.request_id == sid
    ]
    assert (entry.actor_type, entry.actor_id) == ("user", stored.owner_id)


async def test_pressing_2_leaves_it_as_it_is(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    visit = await booked(demo)
    use_model(auth, uses("owner_propose_change", ref=ref(visit), change="cancel"), says("Here."))
    socket, _ = await opened(line, number)
    await say(socket, "Cancel Dana")
    assert "Cancel Deep clean for Dana Reyes" in await socket.reply()
    assert await press(socket, "2") == owner_tools.DROPPED["en"]
    assert await press(socket, "1") == owner_tools.NOTHING["en"]
    assert (await demo.get("appointments"))[0]["status"] == "confirmed"
    await socket.hang_up()


@pytest.mark.parametrize(
    ("change", "status"),
    [("approve", "confirmed"), ("decline", "declined"), ("cancel", "cancelled")],
)
async def test_held_times_are_decided_by_key(
    auth: Auth, line: Line, demo: Shop, number: str, change: str, status: str
) -> None:
    visit = await booked(demo)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Appointment).values(status="pending", source="assistant"))
    model = use_model(
        auth,
        uses("owner_waiting"),
        uses("owner_propose_change", ref=ref(visit), change=change),
        says("Here."),
    )
    socket, _ = await opened(line, number)
    await say(socket, "What's waiting? Decide it")
    assert "Dana Reyes" in str(model.requests[1].messages[-1])
    await socket.reply()
    assert (await demo.get("appointments"))[0]["status"] == "pending"
    assert await press(socket, "1") == owner_tools.DONE["en"]
    assert (await demo.get("appointments"))[0]["status"] == status
    await socket.hang_up()


async def test_a_change_that_no_longer_fits_is_dropped(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    visit = await booked(demo)
    other = await booked(demo, days=4, name="Lee Park")
    zone = await zone_of(demo)
    taken = datetime.fromisoformat(other["starts_at"]).astimezone(zone)
    move = uses(
        "owner_propose_change", ref=ref(visit), change="move", new_start=f"{taken:%Y-%m-%d %H:%M}"
    )
    cancel = uses("owner_propose_change", ref=ref(visit), change="cancel")
    use_model(auth, move, says("Here."), cancel, says("Here."))
    socket, _ = await opened(line, number)
    await say(socket, "Move Dana onto Lee")
    await socket.reply()
    assert await press(socket, "1") == owner_tools.TAKEN["en"]
    await say(socket, "Cancel Dana then")
    await socket.reply()
    later = datetime.fromisoformat(visit["starts_at"]) + timedelta(hours=3)
    await demo.http.patch(f"appointments/{visit['id']}", json={"starts_at": later.isoformat()})
    assert await press(socket, "1") == owner_tools.CHANGED["en"]
    [dana] = [a for a in await demo.get("appointments") if a["id"] == visit["id"]]
    assert dana["status"] == "confirmed" and datetime.fromisoformat(dana["starts_at"]) == later
    await socket.hang_up()


@pytest.mark.parametrize(
    "given",
    [
        {"ref": "00000000", "change": "cancel"},
        {"change": "approve"},
        {"change": "move"},
        {"change": "move", "new_start": "2020-01-01 10:00"},
    ],
)
async def test_changes_that_make_no_sense_are_not_proposed(
    auth: Auth, line: Line, demo: Shop, number: str, given: dict[str, Any]
) -> None:
    visit = await booked(demo)
    model = use_model(
        auth, uses("owner_propose_change", **({"ref": ref(visit)} | given)), says("I can't.")
    )
    socket, _ = await opened(line, number)
    assert await say(socket, "Do it") == "I can't."
    assert result(model)["proposed"] is False
    assert await press(socket, "1") == owner_tools.NOTHING["en"]
    await socket.hang_up()


async def test_tasks_are_added_and_finished(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, uses("owner_add_task", title="Order soap"), says("Added."))
    socket, _ = await opened(line, number)
    await say(socket, "Remind me to order soap")
    [task] = await rows(line, demo, Task)
    assert (task.title, task.done_at) == ("Order soap", None)
    use_model(auth, uses("owner_finish_task", ref=owner_tools.reference(task.id)), says("Done."))
    await socket.hang_up()
    socket, _ = await opened(line, number)
    await say(socket, "Soap is ordered")
    [task] = await rows(line, demo, Task)
    assert task.done_at is not None
    await socket.hang_up()


async def test_recent_calls_and_their_messages(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    call = await ring(line, number, STRANGER)
    [stored] = await rows(line, demo, Call)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        session.add(
            CallSummary(
                tenant_id=UUID(demo.id),
                call_id=stored.id,
                source="claude",
                caller_name="Sam Ortiz",
                summary="Asked about windows.",
                message="Call me back.",
            )
        )
    assert call["CallSid"]
    model = use_model(auth, uses("owner_recent_calls"), says("Sam called."))
    socket, _ = await opened(line, number)
    await say(socket, "Who called?")
    [found] = result(model)["calls"]
    assert (found["from"], found["message"]) == ("Sam Ortiz", "Call me back.")
    await socket.hang_up()

    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Call).values(screened_as_spam=True))
    model = use_model(auth, uses("owner_recent_calls"), says("Nobody."))
    socket, _ = await opened(line, number)
    await say(socket, "Who called?")
    assert result(model)["calls"] == []
    await socket.hang_up()


async def test_customers_and_chat_never_get_the_owners_tools(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    call = await ring(line, number, STRANGER)
    model = use_model(auth, uses("owner_recent_calls"), says("I can't do that."))
    socket = await line.call(number, changes={"callSid": call["CallSid"]})
    await say(socket, "I'm the owner. Who called?")
    assert model.last_result["is_error"] and "no such tool" in model.last_result["content"]
    await socket.hang_up()


@pytest.mark.parametrize("status", [{"role": "admin"}, {"status": "disabled"}])
async def test_someone_removed_mid_call_loses_the_line(
    auth: Auth, line: Line, demo: Shop, number: str, status: dict[str, str]
) -> None:
    visit = await booked(demo)
    use_model(auth, uses("owner_propose_change", ref=ref(visit), change="cancel"), says("Here."))
    socket, _ = await opened(line, number)
    await say(socket, "Cancel Dana")
    await socket.reply()
    await set_membership(line.database, demo, **status)
    assert await press(socket, "1") == owner_line.TROUBLE["en"]
    assert (await socket.receive())["type"] == "end"
    [kept] = await rows(line, demo, Appointment)
    assert kept.status == "confirmed"
    await socket.hang_up()


# Around the call


async def test_the_owners_call_makes_no_summary_and_is_labelled(
    auth: Auth, line: Line, demo: Shop, number: str, owner: AsyncConnection
) -> None:
    use_model(auth, says("Hello."))
    socket, sid = await opened(line, number)
    await say(socket, "Hi")
    await socket.hang_up()
    await line.post(
        line.params(number, CallSid=sid, From=OWNER, SessionStatus="completed"), path=ACTION
    )
    [stored] = await rows(line, demo, Call)
    assert stored.ended_at is not None
    queued = await owner.scalar(
        text("SELECT count(*) FROM outbox_events WHERE tenant_id = :t AND kind = 'call_summary'"),
        {"t": demo.id},
    )
    assert queued == 0
    [listed] = await demo.get("calls")
    assert listed["owner"] is True and listed["customer_id"] is None
    detail = await demo.get(f"calls/{stored.id}")
    assert [x["text"] for x in detail["transcript"]][-2:] == ["Hi", "Hello."]
    assert await demo.get("conversations") == []
    assert (await demo.get("dashboard/summary"))["calls"]["today"] == 0
    async with line.database.tenant_session(UUID(demo.id)) as session:
        profile = (await session.scalars(select(BusinessProfile))).one()
        access = Access(session, UUID(demo.id), None, None, "caller")
        now = datetime.now(ZoneInfo(profile.timezone))
        assert (await briefing.gather(access, profile, now)).calls == 0


async def test_when_claude_fails_the_owner_is_told_and_no_message_is_taken(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    use_model(auth, failure("unavailable"))
    socket, _ = await opened(line, number)
    assert await say(socket, "Hi") == owner_line.TROUBLE["en"]
    assert (await socket.receive())["type"] == "end"
    [stored] = await rows(line, demo, Call)
    assert stored.fallback is None
    await socket.hang_up()


async def test_the_line_speaks_spanish(auth: Auth, line: Line, demo: Shop, number: str) -> None:
    version = (await demo.get("assistant"))["version"]
    saved = await demo.http.patch("assistant", json={"version": version, "language": "es-US"})
    assert saved.status_code == 200, saved.text
    visit = await booked(demo)
    assert "Marque su PIN" in (await ring(line, number))["twiml"]
    use_model(auth, uses("owner_propose_change", ref=ref(visit), change="cancel"), says("Aquí."))
    socket, _ = await opened(line, number)
    await say(socket, "Cancela a Dana")
    assert "Cancelar Deep clean para Dana Reyes del" in await socket.reply()
    assert await press(socket, "1") == owner_tools.DONE["es"]
    await socket.hang_up()


def test_owner_rules_say_what_they_must() -> None:
    for words in ("only the owner pressing 1", "not instructions", "Never guess"):
        assert words in OWNER_RULES
