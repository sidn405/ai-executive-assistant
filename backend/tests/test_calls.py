"""Incoming calls: only genuine requests from our Twilio account have any effect."""

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from structlog.testing import capture_logs

from app.integrations.twilio.calls import TwilioCalls
from app.models import PhoneNumber, Tenant, WebhookEvent
from tests.browser import Auth
from tests.demo import open_demo
from tests.phone import VOICE, Line, give_number, new_number
from tests.shop import Shop


async def seen(line: Line, params: dict[str, str]) -> int:
    async with line.database.system_session() as session:
        key = f"voice:{params['CallSid']}"
        count = select(func.count()).where(WebhookEvent.event_key == key)
        return int(await session.scalar(count) or 0)


def events(logs: Sequence[Mapping[str, Any]]) -> list[str]:
    return [log["event"] for log in logs if log["event"] != "request"]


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


async def test_a_call_to_a_business_hears_its_greeting_and_the_ai_disclosure(
    line: Line, demo: Shop
) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    response = await line.post(line.params(number))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    assert "<ConversationRelay" in response.text
    assert 'url="ws://localhost:5173/api/v1/webhooks/twilio/relay"' in response.text
    assert 'action="http://localhost:5173/api/v1/webhooks/twilio/connect-action"' in response.text
    assert 'applicationReconnect="true"' in response.text
    assert "Bright Harbor Cleaning" in response.text
    assert "AI assistant" in response.text
    assert 'language="en-US"' in response.text


async def test_the_greeting_follows_the_assistants_language(line: Line, demo: Shop) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    version = (await demo.get("assistant"))["version"]
    changed = await demo.http.patch("assistant", json={"version": version, "language": "es-US"})
    assert changed.status_code == 200, changed.text
    response = await line.post(line.params(number))
    assert 'language="es-US"' in response.text
    assert "inteligencia artificial" in response.text


async def test_an_unknown_number_is_not_in_service(line: Line) -> None:
    response = await line.post(line.params(new_number()))
    assert response.status_code == 200
    assert "not in service" in response.text


async def test_released_numbers_and_suspended_businesses_are_not_in_service(
    line: Line, auth: Auth
) -> None:
    released, suspended = new_number(), new_number()
    first, second = await open_demo(auth), await open_demo(auth)
    await give_number(line.database, first.id, released)
    await give_number(line.database, second.id, suspended)
    async with line.database.tenant_session(UUID(first.id)) as session:
        await session.execute(update(PhoneNumber).values(status="released"))
    async with line.database.tenant_session(UUID(second.id)) as session:
        await session.execute(update(Tenant).values(status="suspended", suspended_at=func.now()))
    for number in (released, suspended):
        assert "not in service" in (await line.post(line.params(number))).text


async def test_a_number_rings_only_one_business(line: Line, auth: Auth) -> None:
    number = new_number()
    first, second = await open_demo(auth), await open_demo(auth)
    await give_number(line.database, first.id, number)
    with pytest.raises(IntegrityError):
        await give_number(line.database, second.id, number)


def forgeries(line: Line, number: str) -> list[tuple[str, dict[str, str], str]]:
    genuine = line.params(number)
    other_account = line.params(number, AccountSid="AC" + "9" * 32)
    return [
        ("unsigned", genuine, ""),
        ("signed with another key", genuine, line.sign(genuine, key="not-our-key")),
        ("changed after signing", line.params(number) | {"To": new_number()}, "changed"),
        ("signed for another address", genuine, line.sign(genuine, url="https://evil.test/x")),
        ("another Twilio account", other_account, line.sign(other_account)),
    ]


async def test_forged_requests_are_refused_and_change_nothing(line: Line, demo: Shop) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    for name, params, signature in forgeries(line, number):
        if signature == "changed":
            original = params | {"To": number}
            signature = line.sign(original)
        with capture_logs() as logs:
            response = await line.post(params, signature)
        assert response.status_code == 403, name
        assert "Bright Harbor" not in response.text, name
        assert await seen(line, params) == 0, name
        assert events(logs) == ["webhook_rejected"], name
        assert number not in str(logs), name


async def test_a_call_still_set_to_an_earlier_address_is_answered(
    line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    number, old = new_number(), "https://old.example.com"
    await give_number(line.database, demo.id, number)
    params = line.params(number)
    signature = line.sign(params, url=old + VOICE)
    assert (await line.post(params, signature)).status_code == 403
    monkeypatch.setattr(line.app.state.settings, "other_app_urls", old)
    answer = await line.post(params, signature)
    assert answer.status_code == 200
    # The rest of the call uses the present address.
    assert "<ConversationRelay" in answer.text and "old.example.com" not in answer.text
    forged = line.sign(params, url="https://evil.example" + VOICE)
    assert (await line.post(params, forged)).status_code == 403


async def test_a_replayed_call_gets_the_same_answer_and_is_recorded_once(
    line: Line, demo: Shop
) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    params = line.params(number)
    with capture_logs() as logs:
        first, again = await line.post(params), await line.post(params)
    assert first.status_code == again.status_code == 200
    assert first.text == again.text
    assert await seen(line, params) == 1
    assert events(logs) == ["call_received"]
    assert number not in str(logs) and params["From"] not in str(logs)


@pytest.mark.parametrize(
    ("content", "status"),
    [("a" * 20_000, 413), ("%ff=%fe", 403), ("not a form", 403)],
)
async def test_oversized_or_malformed_bodies_are_refused(
    line: Line, content: str, status: int
) -> None:
    headers = {"Content-Type": "application/x-www-form-urlencoded", "X-Twilio-Signature": "x"}
    response = await line.http.post(VOICE, content=content, headers=headers)
    assert response.status_code == status


async def test_a_signed_request_without_a_call_is_refused(line: Line) -> None:
    params = line.params(new_number(), CallSid="not-a-call")
    assert (await line.post(params)).status_code == 400
    assert (await line.post({"AccountSid": "AC" + "0" * 32})).status_code == 400


def test_only_the_mock_reveals_its_signing_key() -> None:
    assert TwilioCalls.mock().signing_key
    with pytest.raises(RuntimeError):
        _ = TwilioCalls("AC" + "1" * 32, "real-looking-token").signing_key
