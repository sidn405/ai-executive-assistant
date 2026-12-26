"""Connecting numbers to businesses, and the voice calls use."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app import operator
from app.config import Settings
from app.errors import AppError
from app.integrations.ports import Voice
from app.integrations.twilio import calls as twilio_calls
from app.integrations.twilio.calls import TwilioCalls
from app.integrations.twilio.voices import twilio_voice
from app.models import Assistant, AuditEntry, PhoneNumber
from app.services import calls, numbers
from tests.browser import Auth
from tests.demo import open_demo
from tests.phone import Line, new_number
from tests.shop import Shop, refused, set_membership

ORIGIN = "https://app.example.com"
REASON = "Bought for this business"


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


async def connect(line: Line, shop: Shop, e164: str, **changes: Any) -> str:
    given: dict[str, Any] = {
        "tenant_id": UUID(shop.id),
        "e164": e164,
        "reason": REASON,
        "origin": ORIGIN,
        "fallback_url": None,
    } | changes
    return await numbers.connect(line.database, TwilioCalls.mock(), **given)


async def stored(line: Line, shop: Shop) -> list[PhoneNumber]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(select(PhoneNumber))).all())


async def audit(line: Line, shop: Shop) -> list[AuditEntry]:
    async with line.database.tenant_session(UUID(shop.id)) as session:
        return list(
            (
                await session.scalars(
                    select(AuditEntry)
                    .where(AuditEntry.target_type == "phone_number")
                    .order_by(AuditEntry.id)
                )
            ).all()
        )


async def test_the_operator_connects_a_number_and_it_rings_the_business(
    line: Line, demo: Shop
) -> None:
    assert await demo.get("phone-numbers") == []
    e164 = new_number()
    sid = await connect(line, demo, e164, label="Main line")
    assert sid == "PN-MOCK-" + e164.removeprefix("+")
    [shown] = await demo.get("phone-numbers")
    assert (shown["e164"], shown["label"]) == (e164, "Main line")
    [entry] = await audit(line, demo)
    assert (entry.actor_type, entry.action) == ("platform_admin", "phone_number.connect")
    assert entry.changes == {"reason": REASON, "number_ending": e164[-4:]}
    response = await line.post(line.params(e164))
    assert "<ConversationRelay" in response.text

    await numbers.release(
        line.database, tenant_id=UUID(demo.id), e164=e164, reason="No longer needed"
    )
    assert await demo.get("phone-numbers") == []
    assert [n.status for n in await stored(line, demo)] == ["released"]
    response = await line.post(line.params(e164))
    assert calls.NOT_IN_SERVICE in response.text
    assert [e.action for e in await audit(line, demo)] == [
        "phone_number.connect",
        "phone_number.release",
    ]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"e164": "312 555 0100"}, "invalid_number"),
        ({"reason": "  ok "}, "reason_needed"),
        ({"reason": "x" * 201}, "reason_needed"),
        ({"fallback_url": "http://handler.example.com/x"}, "invalid_fallback"),
        ({"tenant_id": uuid4()}, "no_such_business"),
    ],
)
async def test_an_unusable_connection_is_refused(
    line: Line, demo: Shop, changes: dict[str, Any], code: str
) -> None:
    with pytest.raises(AppError) as raised:
        await connect(line, demo, changes.pop("e164", new_number()), **changes)
    assert raised.value.code == code
    assert await stored(line, demo) == []


async def test_a_number_rings_one_business_only(auth: Auth, line: Line, demo: Shop) -> None:
    e164 = new_number()
    await connect(line, demo, e164)
    other = await open_demo(auth)
    with pytest.raises(AppError) as raised:
        await connect(line, other, e164)
    assert raised.value.code == "number_in_use"
    assert await stored(line, other) == []
    await other.http.aclose()


async def test_a_number_is_moved_to_the_sites_new_address(
    auth: Auth, line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    e164, new = new_number(), "https://www.example.com"
    await connect(line, demo, e164)
    fake = FakeTwilio(found=1)
    monkeypatch.setattr(twilio_calls, "Client", fake)
    provider = TwilioCalls("AC" + "3" * 32, "token")

    async def move(shop: Shop, number: str = e164) -> str:
        return await numbers.move(
            line.database,
            provider,
            tenant_id=UUID(shop.id),
            e164=number,
            reason="The site moved",
            origin=new,
        )

    await move(demo)
    # What answers when the site is down isn't touched.
    assert fake.updates == [{"voice_url": new + numbers.VOICE_PATH, "voice_method": "POST"}]
    assert (await audit(line, demo))[-1].action == "phone_number.move"
    other = await open_demo(auth)
    for shop, number in ((other, e164), (demo, new_number())):
        with pytest.raises(AppError) as raised:
            await move(shop, number)
        assert raised.value.code == "no_such_number"
    assert len(fake.updates) == 1
    await other.http.aclose()


async def test_a_number_not_in_our_account_is_refused(
    line: Line, demo: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nowhere(*args: Any, **kwargs: Any) -> str:
        raise LookupError

    provider = TwilioCalls.mock()
    monkeypatch.setattr(provider, "point_number", nowhere)
    with pytest.raises(AppError) as raised:
        await numbers.connect(
            line.database,
            provider,
            tenant_id=UUID(demo.id),
            e164=new_number(),
            reason=REASON,
            origin=ORIGIN,
            fallback_url=None,
        )
    assert raised.value.code == "not_our_number"
    assert await stored(line, demo) == []


async def test_members_cannot_see_the_numbers(line: Line, demo: Shop) -> None:
    await set_membership(line.database, demo, role="member")
    refused(await demo.http.get("phone-numbers"), 403, "not_allowed")
    await set_membership(line.database, demo, role="admin")
    assert (await demo.http.get("phone-numbers")).status_code == 200


async def test_the_operator_command(
    auth: Auth,
    line: Line,
    demo: Shop,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=auth.app.state.settings.database_url,
        public_app_url=ORIGIN,
    )
    monkeypatch.setattr(operator, "get_settings", lambda: settings)
    e164 = new_number()
    given = ["--business", demo.id, "--number", e164, "--reason", REASON]
    assert await operator.main(["connect-number", *given]) == 0
    assert "MOCK: nothing was changed at Twilio" in capsys.readouterr().out
    assert await operator.main(["connect-number", *given]) == 1
    assert "already rings a business" in capsys.readouterr().err
    assert await operator.main(["move-number", *given]) == 0
    assert "Moved." in capsys.readouterr().out
    assert await operator.main(["release-number", *given]) == 0
    assert await operator.main(["move-number", *given]) == 1


class FakeTwilio:
    """Stands in for Twilio's REST client: records what would have been changed."""

    def __init__(self, found: int) -> None:
        self.found = found
        self.updates: list[dict[str, str]] = []
        self.logins: list[str] = []
        self.incoming_phone_numbers = self

    def __call__(self, username: str, password: str, account: str) -> "FakeTwilio":
        self.logins.append(username)
        return self

    def list(self, phone_number: str, limit: int) -> list["FakeTwilio"]:
        return [self] * self.found

    def update(self, **values: str) -> Any:
        self.updates.append(values)
        return type("Number", (), {"sid": "PN" + "1" * 32})


@pytest.mark.parametrize("api_key", [None, ("SK" + "2" * 32, "secret")])
async def test_twilio_is_told_where_to_send_calls(
    monkeypatch: pytest.MonkeyPatch, api_key: tuple[str, str] | None
) -> None:
    fake = FakeTwilio(found=1)
    monkeypatch.setattr(twilio_calls, "Client", fake)
    provider = TwilioCalls("AC" + "3" * 32, "token", api_key=api_key)
    sid = await provider.point_number(
        "+13125550100", voice_url=ORIGIN + "/voice", fallback_url="https://handler.example.com/x"
    )
    assert sid == "PN" + "1" * 32
    assert fake.updates == [
        {
            "voice_url": ORIGIN + "/voice",
            "voice_method": "POST",
            "voice_fallback_url": "https://handler.example.com/x",
            "voice_fallback_method": "POST",
        }
    ]
    assert fake.logins == [api_key[0] if api_key else "AC" + "3" * 32]
    monkeypatch.setattr(twilio_calls, "Client", FakeTwilio(found=0))
    with pytest.raises(LookupError):
        await provider.point_number("+13125550100", voice_url=ORIGIN, fallback_url=None)


@pytest.mark.parametrize(
    ("language", "gender", "accent", "expected"),
    [
        ("en-US", "female", None, ("Google", "en-US-Chirp3-HD-Aoede")),
        ("en-US", "female", "american", ("Google", "en-US-Chirp3-HD-Aoede")),
        ("en-US", "male", None, ("Google", "en-US-Chirp3-HD-Charon")),
        ("en-US", "female", "british", None),
        ("es-US", "female", None, None),
        ("es-US", "male", "mexican", None),
    ],
)
def test_only_confirmed_voices_are_asked_for(
    language: str, gender: str, accent: str | None, expected: tuple[str, str] | None
) -> None:
    assert twilio_voice(language, Voice(gender, accent)) == expected


def test_the_chosen_voice_is_in_the_call_reply() -> None:
    provider = TwilioCalls.mock()
    reply = provider.connect(
        greeting="Hi",
        language="en-US",
        voice=Voice("male", None),
        relay_url="wss://x",
        action_url="https://x",
    )
    assert 'ttsProvider="Google"' in reply and 'voice="en-US-Chirp3-HD-Charon"' in reply
    standard = provider.connect(
        greeting="Hola",
        language="es-US",
        voice=Voice("male", None),
        relay_url="wss://x",
        action_url="https://x",
    )
    assert "ttsProvider" not in standard and "voice=" not in standard


async def test_a_call_uses_the_voice_the_owner_chose(line: Line, demo: Shop) -> None:
    e164 = new_number()
    await connect(line, demo, e164)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Assistant).values(voice_gender="male", voice_accent=None))
    assert 'voice="en-US-Chirp3-HD-Charon"' in (await line.post(line.params(e164))).text
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(Assistant).values(voice_gender="female"))
    assert 'voice="en-US-Chirp3-HD-Aoede"' in (await line.post(line.params(e164))).text
