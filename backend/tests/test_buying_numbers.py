"""An owner picking a phone number, and the app buying it and giving it back."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection
from twilio.base.exceptions import TwilioRestException

from app import operator
from app.config import Settings
from app.database import Database
from app.integrations.mock.billing import MockBilling
from app.integrations.ports import AvailableNumber, NumberRefused, NumberUnavailable
from app.integrations.twilio import calls as twilio_calls
from app.integrations.twilio.calls import TwilioCalls
from app.models import AuditEntry, PhoneNumber, Subscription, Tenant
from app.services import leaving, numbers, plans
from app.workers.outbox import MAX_ATTEMPTS
from tests.browser import Auth
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_payments import provider, says_now, subscribe

__all__ = ["provider"]  # a fixture

NO_LIMIT = 10_000


class Exchange:
    """A telephone company that remembers which numbers we hold, and can lose its answers."""

    name = "twilio"

    def __init__(self) -> None:
        self.held: dict[str, str] = {}  # number -> the name we gave it
        self.bought: list[dict[str, Any]] = []
        self.gone: set[str] = set()
        self.refuses: str | None = None
        self.lost_answers = 0
        self.stuck = False  # it won't take numbers back
        self.offered: list[str] = []
        self.meanwhile: Callable[[], Awaitable[Any]] | None = None  # done while it is buying
        self.together: asyncio.Barrier | None = None

    async def available_numbers(
        self, *, area_code: str | None = None, exact: str | None = None
    ) -> list[AvailableNumber]:
        if area_code:
            self.offered = [f"+1{area_code}{uuid4().int % 8_000_000 + 2_000_000}" for _ in range(3)]
        if exact and self.together:
            await self.together.wait()
        return [AvailableNumber(n, "Chicago, IL") for n in self.offered if exact in (None, n)]

    async def buy_number(
        self, e164: str, *, reference: str, voice_url: str, fallback_url: str | None
    ) -> str:
        if self.refuses:
            raise NumberRefused(self.refuses)
        if self.held.get(e164) != reference:
            if e164 in self.gone or e164 in self.held:
                raise NumberUnavailable
            self.held[e164] = reference
            self.bought.append({"e164": e164, "voice": voice_url, "fallback": fallback_url})
        if self.meanwhile:
            what, self.meanwhile = self.meanwhile, None
            await what()
        if self.lost_answers:
            self.lost_answers -= 1
            raise TimeoutError
        return "PN" + "7" * 32

    async def give_up_number(self, e164: str, *, reference: str) -> bool:
        if self.stuck:
            raise TimeoutError
        if self.held.get(e164) != reference:
            return False
        del self.held[e164]
        return True


@pytest.fixture
def exchange(auth: Auth, provider: MockBilling) -> Exchange:
    exchange = Exchange()
    limit(auth, exchange, NO_LIMIT)
    return exchange


def limit(auth: Auth, exchange: Any, most: int) -> None:
    resources = auth.app.state.resources
    resources.calls, resources.number_limit = exchange, most
    resources.number_fallback_url = "https://handler.example.com/away"
    auth.worker._buying = resources.buying


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


async def offer(shop: Shop) -> Any:
    return await shop.get("phone-numbers/offer")


async def find(shop: Shop) -> str:
    found = await shop.get("phone-numbers/available?area_code=312")
    return str(found[0]["e164"])


async def pick(shop: Shop, e164: str | None = None) -> str:
    e164 = e164 or await find(shop)
    response = await shop.http.post("phone-numbers", json={"e164": e164})
    assert response.status_code == 202, response.text
    assert response.json()["standing"] == "buying"
    return e164


async def rows(database: Database, shop: Shop) -> list[PhoneNumber]:
    async with database.tenant_session(UUID(shop.id)) as session:
        return list(
            (await session.scalars(select(PhoneNumber).order_by(PhoneNumber.created_at))).all()
        )


async def again(auth: Auth, owner: AsyncConnection, attempts: int = 1) -> None:
    """The job's next try, without the wait."""
    await owner.execute(
        text(
            "UPDATE outbox_events SET available_at = now(), attempts = :attempts "
            "WHERE kind = 'number_purchase' AND status = 'pending'"
        ),
        {"attempts": attempts},
    )
    await owner.commit()
    await auth.worker.run_once()


async def test_a_paying_owner_picks_a_number_and_it_rings(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    assert (await offer(shop))["standing"] == "plan_needed"
    refused(await shop.http.get("phone-numbers/available?area_code=312"), 409, "number_plan_needed")
    await subscribe(shop, "professional")
    assert await offer(shop) == {"standing": "ready", "failed": False, "pretend": False}
    e164 = await pick(shop)
    assert exchange.bought == []  # a job does it
    assert await shop.get("phone-numbers") == []
    refused(await shop.http.post("phone-numbers", json={"e164": e164}), 409, "number_buying")

    await auth.worker.run_once()
    [bought] = exchange.bought
    assert bought["e164"] == e164
    assert bought["voice"].endswith(numbers.VOICE_PATH)
    assert bought["fallback"] == "https://handler.example.com/away"
    assert (await offer(shop))["standing"] == "connected"
    [shown] = await shop.get("phone-numbers")
    assert shown["e164"] == e164
    refused(await shop.http.post("phone-numbers", json={"e164": e164}), 409, "number_connected")
    async with line.database.tenant_session(UUID(shop.id)) as session:
        entry = await session.scalar(
            select(AuditEntry).where(AuditEntry.action == "phone_number.buy")
        )
    assert entry is not None and entry.actor_type == "user"
    assert entry.changes == {"number_ending": e164[-4:]}  # never the whole number

    await auth.worker.run_once()
    assert len(exchange.bought) == 1


async def test_a_plan_must_be_paid_for_and_have_minutes(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange, provider: MockBilling
) -> None:
    await subscribe(shop, "essential")
    assert (await offer(shop))["standing"] == "no_minutes"
    given = await open_shop(auth)
    await plans.set_plan(
        line.database, tenant_id=UUID(given.id), plan_key="premier", reason="A free look"
    )
    assert (await offer(given))["standing"] == "not_paid"
    refused(await given.http.get("phone-numbers/available?area_code=312"), 409, "number_not_paid")
    refused(
        await given.http.post("phone-numbers", json={"e164": "+13122345678"}),
        409,
        "number_not_paid",
    )
    late = await open_shop(auth)
    await subscribe(late, "professional")
    says_now(provider, late, status="past_due")
    await late.http.post("subscription/refresh")
    assert (await offer(late))["standing"] == "not_paid"
    assert exchange.bought == []
    for shop_ in (given, late):
        await shop_.http.aclose()


async def test_only_a_us_number_for_sale_now_can_be_picked(shop: Shop, exchange: Exchange) -> None:
    await subscribe(shop, "professional")
    await find(shop)
    for wanted in ("+13122345678", "+18005550100", "+442071234567", "312"):
        exchange.offered = [n for n in exchange.offered if n != wanted]
        refused(await shop.http.post("phone-numbers", json={"e164": wanted}), 409, "number_taken")
    for abroad in ("+442071234567", "+11235550100"):
        exchange.offered = [abroad]
        refused(await shop.http.post("phone-numbers", json={"e164": abroad}), 409, "number_taken")
    for code in ("12", "012", "abc", "3120"):
        response = await shop.http.get(f"phone-numbers/available?area_code={code}")
        assert response.status_code == 422


async def test_the_owner_alone_picks(shop: Shop, line: Line, exchange: Exchange) -> None:
    await subscribe(shop, "professional")
    await set_membership(line.database, shop, role="admin")
    refused(await shop.http.get("phone-numbers/offer"), 403, "not_allowed")
    refused(await shop.http.get("phone-numbers/available?area_code=312"), 403, "not_allowed")
    refused(await shop.http.post("phone-numbers", json={"e164": "+1"}), 403, "not_allowed")


async def held(line: Line) -> int:
    async with line.database.system_session() as session:
        return int(await session.scalar(select(func.bought_numbers())) or 0)


async def test_the_sites_limit_holds_when_two_pick_together(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    other = await open_shop(auth)
    for one in (shop, other):
        await subscribe(one, "professional")
    limit(auth, exchange, 0)
    assert (await offer(shop))["standing"] == "off"  # until the operator raises it
    limit(auth, exchange, await held(line) + 1)
    exchange.together = asyncio.Barrier(2)  # both past the first check before either goes on
    found = [n["e164"] for n in await shop.get("phone-numbers/available?area_code=312")]
    answers = await asyncio.gather(
        *(
            one.http.post("phone-numbers", json={"e164": e164})
            for one, e164 in zip((shop, other), found, strict=False)
        )
    )
    assert sorted(a.status_code for a in answers) == [202, 409]
    assert {(await offer(shop))["standing"], (await offer(other))["standing"]} == {"buying", "full"}
    await other.http.aclose()


async def test_one_business_gets_one_number_however_often_it_asks(
    shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    found = [n["e164"] for n in await shop.get("phone-numbers/available?area_code=312")]
    answers = await asyncio.gather(
        *(shop.http.post("phone-numbers", json={"e164": e164}) for e164 in found)
    )
    assert sorted(a.status_code for a in answers) == [202, 409, 409]
    assert len(await rows(line.database, shop)) == 1


async def test_the_same_number_goes_to_one_business(
    auth: Auth, shop: Shop, exchange: Exchange
) -> None:
    other = await open_shop(auth)
    for one in (shop, other):
        await subscribe(one, "professional")
    e164 = await pick(shop)
    refused(await other.http.post("phone-numbers", json={"e164": e164}), 409, "number_taken")
    await other.http.aclose()


async def test_a_lost_answer_never_buys_twice(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange, owner: AsyncConnection
) -> None:
    await subscribe(shop, "professional")
    exchange.lost_answers = 2
    e164 = await pick(shop)
    await auth.worker.run_once()
    assert (await offer(shop))["standing"] == "buying"
    await again(auth, owner)
    await again(auth, owner)
    assert (await offer(shop))["standing"] == "connected"
    assert [b["e164"] for b in exchange.bought] == [e164]


async def test_after_the_last_try_nothing_is_left_being_paid_for(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange, owner: AsyncConnection
) -> None:
    await subscribe(shop, "professional")
    exchange.lost_answers = 9
    await pick(shop)
    await auth.worker.run_once()
    assert len(exchange.held) == 1  # bought, though we weren't told
    await again(auth, owner, MAX_ATTEMPTS - 1)
    assert exchange.held == {}
    assert await offer(shop) == {"standing": "ready", "failed": True, "pretend": False}


async def test_a_number_that_cannot_be_given_back_stays_counted(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange, owner: AsyncConnection
) -> None:
    await subscribe(shop, "professional")
    exchange.lost_answers, exchange.stuck = 9, True
    before = await held(line)
    e164 = await pick(shop)
    await auth.worker.run_once()
    await again(auth, owner, MAX_ATTEMPTS - 1)
    assert await held(line) == before + 1
    exchange.stuck = False
    await numbers.release(
        line.database,
        tenant_id=UUID(shop.id),
        e164=e164,
        reason="It was stuck",
        provider=exchange,  # type: ignore[arg-type]
    )
    assert exchange.held == {}
    assert await held(line) == before


@pytest.mark.parametrize("why", ["gone", "refused"])
async def test_a_number_that_cannot_be_bought_can_be_replaced(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange, why: str
) -> None:
    await subscribe(shop, "professional")
    e164 = await pick(shop)
    if why == "gone":
        exchange.gone.add(e164)
    else:
        exchange.refuses = "20003"
    await auth.worker.run_once()
    assert await offer(shop) == {"standing": "ready", "failed": True, "pretend": False}
    assert await shop.get("phone-numbers") == []
    exchange.refuses = None
    await pick(shop)
    await auth.worker.run_once()
    assert await offer(shop) == {"standing": "connected", "failed": False, "pretend": False}


async def carry_out(auth: Auth, line: Line, shop: Shop) -> None:
    [number] = await rows(line.database, shop)
    await numbers.carry_out(
        line.database,
        auth.app.state.resources.buying,
        "https://app.example.com",
        UUID(shop.id),
        number.id,
        last_try=False,
    )


async def test_a_job_run_twice_at_once_keeps_the_number(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    e164 = await pick(shop)
    exchange.meanwhile = lambda: carry_out(auth, line, shop)
    await carry_out(auth, line, shop)
    assert list(exchange.held) == [e164]
    assert (await offer(shop))["standing"] == "connected"


async def test_a_number_released_while_it_is_bought_is_given_back(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    await pick(shop)

    async def release() -> None:
        async with line.database.tenant_session(UUID(shop.id)) as session:
            await session.execute(update(PhoneNumber).values(status="released"))

    exchange.meanwhile = release
    await carry_out(auth, line, shop)
    assert (len(exchange.bought), exchange.held) == (1, {})
    await carry_out(auth, line, shop)  # and it isn't bought again
    assert len(exchange.bought) == 1


async def test_nothing_is_bought_once_the_plan_is_no_longer_paid_for(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    await pick(shop)
    async with line.database.tenant_session(UUID(shop.id)) as session:
        # As if the operator had put them on a plan of their own instead.
        await session.execute(
            update(Subscription).values(provider_subscription_id=None, price_cents=None)
        )
    await carry_out(auth, line, shop)
    assert exchange.bought == []
    assert [n.status for n in await rows(line.database, shop)] == ["failed"]


async def test_a_site_that_sells_no_plans_buys_no_numbers(
    auth: Auth, shop: Shop, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    auth.app.state.resources.billing = None
    assert (await offer(shop))["standing"] == "off"


async def test_nothing_is_bought_for_a_business_that_stopped(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    await pick(shop)
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(
            update(Tenant).values(status="suspended", suspended_at=datetime.now(UTC))
        )
    await auth.worker.run_once()  # a closed business's jobs wait
    [number] = await rows(line.database, shop)
    assert (exchange.bought, number.status) == ([], "buying")
    await carry_out(auth, line, shop)  # one that had begun before it closed
    assert exchange.bought == []
    assert [n.status for n in await rows(line.database, shop)] == ["failed"]


async def test_erasing_a_business_gives_its_number_back(
    auth: Auth, shop: Shop, line: Line, exchange: Exchange
) -> None:
    await subscribe(shop, "professional")
    e164 = await pick(shop)
    await auth.worker.run_once()
    exchange.held["+13125550100"] = "The operator's own"
    past = datetime.now(UTC) - timedelta(minutes=1)
    async with line.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Tenant).values(status="deleting", erase_after=past))

    async def erase(calls: Any) -> None:
        await leaving.erase(
            line.database, UUID(shop.id), billing=None, calendars=None, books=None, calls=calls
        )

    async with line.database.tenant_session(UUID(shop.id)) as session:
        found = await plans.current(session)
        assert found
        found[1].ends_at = past
    with pytest.raises(LookupError):
        await erase(None)
    exchange.stuck = True
    with pytest.raises(TimeoutError):
        await erase(exchange)
    assert len(await rows(line.database, shop)) == 1  # still here for another try
    exchange.stuck = False
    await erase(exchange)
    assert e164 not in exchange.held and "+13125550100" in exchange.held
    async with line.database.tenant_session(UUID(shop.id)) as session:
        assert await session.scalar(select(Tenant.id)) is None


async def test_a_number_the_operator_connected_is_never_given_back(
    shop: Shop, line: Line, exchange: Exchange
) -> None:
    e164 = new_number()
    await give_number(line.database, shop.id, e164)
    exchange.held[e164] = "The operator's own"
    assert (await offer(shop))["standing"] == "connected"
    await numbers.give_up_all(line.database, None, UUID(shop.id))
    given = await numbers.release(
        line.database, tenant_id=UUID(shop.id), e164=e164, reason="No longer needed"
    )
    assert not given and e164 in exchange.held


async def test_a_phone_service_that_is_away_is_said_plainly(
    shop: Shop, exchange: Exchange, monkeypatch: pytest.MonkeyPatch
) -> None:
    await subscribe(shop, "professional")

    async def away(**_: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(exchange, "available_numbers", away)
    refused(
        await shop.http.get("phone-numbers/available?area_code=312"), 503, "numbers_unavailable"
    )
    refused(
        await shop.http.post("phone-numbers", json={"e164": "+13122345678"}),
        503,
        "numbers_unavailable",
    )


async def test_pretend_numbers_are_labelled_and_kept_for_fiction(
    auth: Auth, shop: Shop, provider: MockBilling
) -> None:
    limit(auth, TwilioCalls.mock(), NO_LIMIT)
    await subscribe(shop, "professional")
    assert (await offer(shop))["pretend"] is True
    code = 200 + uuid4().int % 700
    found = await shop.get(f"phone-numbers/available?area_code={code}")
    assert len(found) == 8
    assert all(n["e164"].startswith(f"+1{code}55501") for n in found)
    assert {n["place"] for n in found} == {"Pretend number"}
    await pick(shop, found[0]["e164"])
    await auth.worker.run_once()
    assert (await offer(shop))["standing"] == "connected"


async def test_the_operator_command_gives_a_bought_number_back(
    auth: Auth,
    shop: Shop,
    exchange: Exchange,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await subscribe(shop, "professional")
    e164 = await pick(shop)
    await auth.worker.run_once()
    settings = Settings(
        _env_file=None, app_env="test", database_url=auth.app.state.settings.database_url
    )
    monkeypatch.setattr(operator, "get_settings", lambda: settings)
    monkeypatch.setattr(operator, "build_calls", lambda _: exchange)
    given = ["--business", shop.id, "--number", e164, "--reason", "They asked for another"]
    assert await operator.main(["release-number", *given]) == 0
    assert "given back to Twilio" in capsys.readouterr().out
    assert exchange.held == {}
    assert (await offer(shop))["standing"] == "ready"


# ----- What Twilio is asked -----


class FakeTwilio:
    def __init__(self, mine: list[Any] | None = None, error: Exception | None = None) -> None:
        self.mine, self.error = mine or [], error
        self.asked: list[dict[str, Any]] = []
        self.created: list[dict[str, Any]] = []
        self.incoming_phone_numbers = SimpleNamespace(
            list=lambda **_: self.mine, create=self._create
        )

    def __call__(self, *_: str) -> "FakeTwilio":
        return self

    def available_phone_numbers(self, country: str) -> Any:
        assert country == "US"
        return SimpleNamespace(local=SimpleNamespace(list=self._available))

    def _available(self, **asked: Any) -> list[Any]:
        self.asked.append(asked)
        return [
            SimpleNamespace(phone_number="+13122345678", locality="Chicago", region="IL"),
            SimpleNamespace(phone_number="+13122345679", locality=None, region=None),
        ]

    def _create(self, **values: Any) -> Any:
        if self.error:
            raise self.error
        self.created.append(values)
        return SimpleNamespace(sid="PN" + "1" * 32)


def real(monkeypatch: pytest.MonkeyPatch, fake: FakeTwilio) -> TwilioCalls:
    monkeypatch.setattr(twilio_calls, "Client", fake)
    return TwilioCalls("AC" + "3" * 32, "token")


async def test_twilio_is_asked_for_numbers_that_take_calls_and_need_no_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeTwilio()
    twilio = real(monkeypatch, fake)
    assert await twilio.available_numbers(area_code="312") == [
        AvailableNumber("+13122345678", "Chicago, IL"),
        AvailableNumber("+13122345679", None),
    ]
    usual = {"voice_enabled": True, "exclude_all_address_required": True, "beta": False, "limit": 8}
    assert fake.asked[-1] == {"area_code": 312} | usual
    [one] = await twilio.available_numbers(exact="+13122345679")  # a pattern can match others
    assert one.e164 == "+13122345679"
    assert fake.asked[-1] == {"contains": "3122345679"} | usual


BUY = {"reference": "Ours", "voice_url": "https://x/voice", "fallback_url": "https://x/away"}


async def test_twilio_sells_a_number_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTwilio()
    twilio = real(monkeypatch, fake)
    assert await twilio.buy_number("+13122345678", **BUY) == "PN" + "1" * 32
    assert fake.created == [
        {
            "phone_number": "+13122345678",
            "friendly_name": "Ours",
            "voice_url": "https://x/voice",
            "voice_method": "POST",
            "voice_fallback_url": "https://x/away",
            "voice_fallback_method": "POST",
        }
    ]
    ours = SimpleNamespace(phone_number="+13122345678", friendly_name="Ours", sid="PN2")
    fake.mine = [ours]
    assert await twilio.buy_number("+13122345678", **BUY) == "PN2"
    assert len(fake.created) == 1


@pytest.mark.parametrize(
    ("status", "code", "raised"),
    [
        (400, 21422, NumberUnavailable),
        (400, 21421, NumberUnavailable),
        (401, 20003, NumberRefused),
        (429, 20429, TwilioRestException),
        (500, 20500, TwilioRestException),
    ],
)
async def test_twilios_refusals_are_told_apart(
    monkeypatch: pytest.MonkeyPatch, status: int, code: int, raised: type[Exception]
) -> None:
    twilio = real(monkeypatch, FakeTwilio(error=TwilioRestException(status, "x", code=code)))
    with pytest.raises(raised):
        await twilio.buy_number("+13122345678", **BUY)


async def test_only_a_number_bought_by_the_app_is_given_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted: list[str] = []

    def number(name: str, works: bool = True) -> Any:
        def delete() -> bool:
            deleted.append(name)
            return works

        return SimpleNamespace(phone_number="+13122345678", friendly_name=name, delete=delete)

    fake = FakeTwilio([number("(312) 234-5678")])
    twilio = real(monkeypatch, fake)
    assert await twilio.give_up_number("+13122345678", reference="Ours") is False
    assert deleted == []
    fake.mine = [number("Ours")]
    assert await twilio.give_up_number("+13122345678", reference="Ours") is True
    fake.mine = [number("Ours", works=False)]
    with pytest.raises(RuntimeError):
        await twilio.give_up_number("+13122345678", reference="Ours")


def test_the_settings_for_numbers_are_checked() -> None:
    assert Settings(_env_file=None).phone_number_limit == 0
    for wrong in ({"phone_number_limit": -1}, {"twilio_fallback_url": "http://x.example.com"}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **wrong)
