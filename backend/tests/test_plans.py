"""Plans, what has been used of them, and what happens at each limit."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app import operator
from app.api import twilio
from app.config import Settings
from app.errors import AppError
from app.integrations.twilio.calls import TwilioCalls
from app.models import AuditEntry, Call, Message, Subscription
from app.services import calls, numbers, plans
from tests.browser import ORIGIN, Auth
from tests.chat import ask, failure, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import ACTION, Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_call_summaries import call_emails

MESSAGE = "/api/v1/webhooks/twilio/message"
REASON = "Agreed with the owner"


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


async def put_on(auth: Auth, shop: Shop, plan: str | None) -> None:
    database = auth.app.state.resources.database
    await plans.set_plan(database, tenant_id=UUID(shop.id), plan_key=plan, reason=REASON)


async def change(auth: Auth, shop: Shop, statement: Any) -> None:
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(statement)


async def finished_call(line: Line, number: str, seconds: int) -> str:
    params = line.params(number)
    await line.post(params)
    ended = params | {"SessionStatus": "ended", "SessionDuration": str(seconds)}
    await line.post(ended, path=ACTION)
    return params["CallSid"]


def at(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


@pytest.mark.parametrize(
    ("started", "now", "expected"),
    [
        (at(2027, 1, 15, 9), at(2027, 1, 15, 9), (at(2027, 1, 15, 9), at(2027, 2, 15, 9))),
        (at(2027, 1, 15, 9), at(2027, 2, 15, 8), (at(2027, 1, 15, 9), at(2027, 2, 15, 9))),
        (at(2027, 1, 15, 9), at(2027, 2, 15, 9), (at(2027, 2, 15, 9), at(2027, 3, 15, 9))),
        (at(2027, 1, 31), at(2027, 2, 28), (at(2027, 2, 28), at(2027, 3, 31))),
        (at(2027, 1, 31), at(2027, 3, 30), (at(2027, 2, 28), at(2027, 3, 31))),
        (at(2027, 12, 20), at(2028, 1, 3), (at(2027, 12, 20), at(2028, 1, 20))),
        (at(2027, 6, 10), at(2029, 6, 9), (at(2029, 5, 10), at(2029, 6, 10))),
    ],
)
def test_periods_run_monthly_from_the_start(
    started: datetime, now: datetime, expected: tuple[datetime, datetime]
) -> None:
    assert plans.period(started, now) == expected


async def test_the_four_plans_and_no_plan_at_first(shop: Shop) -> None:
    found = await shop.get("subscription")
    assert found["plan"] is None
    assert [
        (p["name"], p["price_cents"], p["call_minutes"], p["chats"], p["extra_minute_cents"])
        for p in found["plans"]
    ] == [
        ("Essential", 2999, 0, 150, None),
        ("Professional", 5999, 100, 200, 35),
        ("Executive", 12999, 300, 400, 35),
        ("Premier", 24999, 600, 800, 35),
    ]
    assert (found["usage"]["call_minutes"], found["usage"]["chats"]) == (0, 0)


async def test_members_cannot_see_the_plan_and_nobody_can_set_it_here(
    auth: Auth, shop: Shop
) -> None:
    for method in ("POST", "PUT", "PATCH"):
        response = await shop.http.request(method, "subscription", json={"plan": "premier"})
        assert response.status_code == 405
    database = auth.app.state.resources.database
    await set_membership(database, shop, role="admin")
    assert (await shop.http.get("subscription")).status_code == 200
    await set_membership(database, shop, role="member")
    refused(await shop.http.get("subscription"), 403, "not_allowed")


async def test_the_operator_sets_changes_and_removes_a_plan(
    auth: Auth, shop: Shop, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(
        _env_file=None, app_env="test", database_url=auth.app.state.settings.database_url
    )
    monkeypatch.setattr(operator, "get_settings", lambda: settings)

    async def run(plan: str, *, reason: str = REASON, business: str = shop.id) -> int:
        return await operator.main(
            ["set-plan", "--business", business, "--plan", plan, "--reason", reason]
        )

    assert await run("professional") == 0
    first = await shop.get("subscription")
    assert first["plan"]["name"] == "Professional"
    assert await run("premier") == 0
    second = await shop.get("subscription")
    assert second["plan"]["name"] == "Premier"
    assert second["usage"]["starts_at"] == first["usage"]["starts_at"]  # the period carries on
    assert await run("none") == 0
    assert (await shop.get("subscription"))["plan"] is None

    assert await run("gold") == 1
    assert "essential, professional, executive, premier" in capsys.readouterr().err
    assert await run("premier", reason="x") == 1
    assert await run("premier", business="00000000-0000-4000-8000-000000000000") == 1

    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        entries = (
            await session.scalars(
                select(AuditEntry)
                .where(AuditEntry.action == "subscription.set_plan")
                .order_by(AuditEntry.id)
            )
        ).all()
    assert [(e.actor_type, e.changes) for e in entries] == [
        ("platform_admin", {"reason": REASON, "from": None, "to": "professional"}),
        ("platform_admin", {"reason": REASON, "from": "professional", "to": "premier"}),
        ("platform_admin", {"reason": REASON, "from": "premier", "to": None}),
    ]


# Chats


async def test_only_answered_dashboard_questions_in_this_period_count(
    auth: Auth, shop: Shop
) -> None:
    await put_on(auth, shop, "essential")
    chat = await new_chat(shop)
    use_model(auth, says("Old"))
    await ask(shop, chat)
    # The plan starts after that question was asked.
    await change(auth, shop, update(Subscription).values(started_at=datetime.now(UTC)))
    assert (await shop.get("subscription"))["usage"]["chats"] == 0
    use_model(auth, uses("list_services"), says("One"), failure("unavailable"))
    assert (await ask(shop, chat)).text == "One"  # with a lookup, still one question
    assert (await ask(shop, chat)).error == "assistant_unavailable"
    assert (await shop.get("subscription"))["usage"]["chats"] == 1

    other = await open_shop(auth)
    assert (await other.get("subscription"))["usage"]["chats"] == 0


async def use_chats(auth: Auth, shop: Shop, count: int) -> None:
    """Stores questions as if they had been asked and answered."""
    chat = UUID(await new_chat(shop))
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        session.add_all(
            Message(
                tenant_id=UUID(shop.id),
                conversation_id=chat,
                sequence=n,
                role="user",
                content=[{"type": "text", "text": "Hello"}],
            )
            for n in range(1, count + 1)
        )


async def test_chats_stop_at_the_allowance_and_a_bigger_plan_opens_them(
    auth: Auth, shop: Shop
) -> None:
    await put_on(auth, shop, "essential")
    await use_chats(auth, shop, 149)
    chat = await new_chat(shop)
    model = use_model(auth, says("Last one"), says("More"))
    assert (await ask(shop, chat)).text == "Last one"
    response = await shop.http.post(f"conversations/{chat}/messages", json={"text": "Again?"})
    refused(response, 429, "plan_chats_used")
    assert "150 chats in your Essential plan" in response.json()["detail"]
    assert len(model.requests) == 1
    await put_on(auth, shop, "professional")
    assert (await ask(shop, chat)).text == "More"


async def test_without_a_plan_chats_have_no_allowance(auth: Auth, shop: Shop) -> None:
    await use_chats(auth, shop, 900)
    use_model(auth, says("Still here"))
    assert (await ask(shop, await new_chat(shop))).text == "Still here"


# The daily safety limit


async def test_the_plan_sets_the_daily_safety_limit(auth: Auth, shop: Shop) -> None:
    await put_on(auth, shop, "professional")
    assert (await shop.get("dashboard/summary"))["spending"]["limit_micros"] == 2_000_000
    use_model(auth, says("A", cost=900_000), says("B", cost=900_000), says("C"), most=900_000)
    chat = await new_chat(shop)
    assert (await ask(shop, chat)).text == "A"
    assert (await ask(shop, chat)).text == "B"  # past the site's own $1
    assert (await ask(shop, chat)).error == "spending_limit"


# Calls


async def test_call_minutes_are_added_up_then_rounded(auth: Auth, line: Line) -> None:
    demo, number = await open_demo(auth), new_number()
    await give_number(line.database, demo.id, number)
    await put_on(auth, demo, "professional")
    for seconds in (61, 62, 10):
        await finished_call(line, number, seconds)
    assert (await demo.get("subscription"))["usage"]["call_minutes"] == 3  # 133 seconds
    # A call before the period isn't in it.
    await change(
        auth,
        demo,
        update(Call)
        .where(Call.duration_seconds == 62)
        .values(created_at=datetime.now(UTC) - timedelta(days=1)),
    )
    assert (await demo.get("subscription"))["usage"]["call_minutes"] == 2
    await demo.http.aclose()


async def test_calls_past_the_allowance_are_still_answered(
    auth: Auth, line: Line, demo_line: tuple[Shop, str]
) -> None:
    demo, number = demo_line
    await put_on(auth, demo, "professional")
    await finished_call(line, number, 101 * 60)
    await use_chats(auth, demo, 200)  # nor do used-up chats affect callers
    assert "<ConversationRelay" in (await line.post(line.params(number))).text
    use_model(auth, says("Hello there"))
    socket = await line.call(number)
    await socket.send(type="prompt", voicePrompt="Hi", lang="en-US", last=True)
    assert "Hello there" in await socket.reply()
    await socket.hang_up()
    assert (await demo.get("subscription"))["usage"]["call_minutes"] == 101


@pytest.fixture
async def demo_line(auth: Auth, line: Line) -> AsyncIterator[tuple[Shop, str]]:
    demo, number = await open_demo(auth), new_number()
    await give_number(line.database, demo.id, number)
    yield demo, number
    await demo.http.aclose()


async def test_a_plan_without_calls_still_lets_callers_leave_a_message(
    auth: Auth, line: Line, demo_line: tuple[Shop, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(twilio, "SPEECH_SUMMARY_AFTER", timedelta(seconds=-1))
    demo, number = demo_line
    await put_on(auth, demo, "essential")
    params = line.params(number)
    for _ in range(2):  # Twilio may repeat a request
        twiml = (await line.post(params)).text
        assert calls.LEAVE_MESSAGE["en"] in twiml and 'input="speech"' in twiml
        assert "<ConversationRelay" not in twiml
    said = params | {"SpeechResult": "This is Dana. Call me back."}
    assert calls.SPEECH_THANKS["en"] in (await line.post(said, path=MESSAGE)).text

    async with line.database.tenant_session(UUID(demo.id)) as session:
        [call] = (await session.scalars(select(Call))).all()
        [prompt, words] = (
            await session.scalars(
                select(Message)
                .where(Message.conversation_id == call.conversation_id)
                .order_by(Message.sequence)
            )
        ).all()
    assert (call.status, call.fallback, call.duration_seconds) == ("completed", "speech", 0)
    assert prompt.content[0]["text"] == calls.LEAVE_MESSAGE["en"]
    assert words.content[0]["text"] == "This is Dana. Call me back."
    [email] = await call_emails(auth, line, demo)
    assert (
        "Live answering was off for your plan, so the phone system took a message" in email["text"]
    )
    assert "Length:" not in email["text"]
    usage = (await demo.get("subscription"))["usage"]
    assert (usage["call_minutes"], usage["chats"]) == (0, 0)


async def test_a_business_without_a_plan_keeps_its_live_calls(
    line: Line, demo_line: tuple[Shop, str]
) -> None:
    demo, number = demo_line
    assert (await demo.get("subscription"))["plan"] is None
    twiml = (await line.post(line.params(number))).text
    assert "<ConversationRelay" in twiml and calls.LEAVE_MESSAGE["en"] not in twiml


async def test_a_number_is_not_connected_to_a_plan_without_calls(
    auth: Auth, line: Line, shop: Shop
) -> None:
    await put_on(auth, shop, "essential")

    async def connect() -> str:
        return await numbers.connect(
            line.database,
            TwilioCalls.mock(),
            tenant_id=UUID(shop.id),
            e164=new_number(),
            reason=REASON,
            origin=ORIGIN,
            fallback_url=None,
        )

    with pytest.raises(AppError) as caught:
        await connect()
    assert caught.value.code == "plan_has_no_calls"
    await put_on(auth, shop, "professional")
    assert await connect()
