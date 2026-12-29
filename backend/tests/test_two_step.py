"""The second sign-in step, and changing a password or address, against the real API."""

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth import second_step, totp
from app.auth.sealed import Sealer, SealError, decode_key, new_key
from app.integrations.pwned import PwnedPasswords
from tests.browser import NEW_PASSWORD, PASSWORD, Auth, login, new_email, register


def refused(response: Response, status: int, code: str) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


class Person:
    """Someone signed in, with an authenticator app."""

    def __init__(self, auth: Auth, http: AsyncClient, email: str) -> None:
        self.auth, self.http, self.email = auth, http, email
        self.key = b""
        self.step = 0

    def code(self, offset: int = 0) -> str:
        return totp.code_at(self.key, self.step + offset)

    async def turn_on(self) -> list[str]:
        """Uses the code before now's, so the present one can still be used."""
        started = await self.http.post("two-step/start", json={"password": PASSWORD})
        assert started.status_code == 200, started.text
        self.key = totp.decode_key(started.json()["key"])
        self.step = int(time.time() // totp.STEP_SECONDS)
        done = await self.http.post("two-step/confirm", json={"code": self.code(-1)})
        assert done.status_code == 200, done.text
        codes: list[str] = done.json()["codes"]
        # Sent now: emails waiting together go out at once, in either order.
        await self.auth.emails(self.email)
        return codes

    async def sign_in(self, code: str | None = None, password: str = PASSWORD) -> Response:
        body = {"email": self.email, "password": password} | ({"code": code} if code else {})
        return await self.auth.browser().post("login", json=body)

    async def subjects(self) -> list[str]:
        return [m["subject"].removeprefix("[MOCK] ") for m in await self.auth.emails(self.email)]


@pytest.fixture
async def person(auth: Auth) -> AsyncIterator[Person]:
    auth.app.state.resources.sealer = Sealer(decode_key(new_key()))
    http, email = auth.browser(), new_email()
    await auth.verified(http, email)
    yield Person(auth, http, email)
    await http.aclose()


# Two-step sign-in


async def test_once_on_signing_in_needs_a_code(person: Person) -> None:
    assert (await person.http.get("two-step")).json() == {
        "on": False,
        "recovery_codes_left": 0,
        "available": True,
    }
    codes = await person.turn_on()
    assert len(set(codes)) == 10
    assert (await person.http.get("two-step")).json()["recovery_codes_left"] == 10

    refused(await person.sign_in(), 403, "code_needed")
    refused(await person.sign_in("000000"), 403, "wrong_code")
    assert (await person.sign_in(person.code())).status_code == 204
    refused(await person.sign_in(person.code()), 403, "wrong_code")  # each code works once
    assert "Two-step sign-in is on" in await person.subjects()


async def test_a_wrong_password_never_says_that_it_is_on(person: Person) -> None:
    await person.turn_on()
    refused(await person.sign_in(password="not the password"), 401, "invalid_credentials")
    refused(await person.sign_in(person.code(), "not the password"), 401, "invalid_credentials")
    assert (await person.sign_in(person.code())).status_code == 204  # and the code wasn't spent


async def test_nothing_changes_until_a_code_from_the_app_is_given(person: Person) -> None:
    refused(
        await person.http.post("two-step/start", json={"password": "wrong password"}),
        403,
        "wrong_password",
    )
    started = await person.http.post("two-step/start", json={"password": PASSWORD})
    assert started.headers["cache-control"] == "no-store"
    body = started.json()
    assert body["key"] in body["link"] and "Assistant%20admin" not in body["link"]
    assert body["picture"].startswith("M0 0h1v1h-1z") and body["picture_size"] >= 25
    refused(await person.http.post("two-step/confirm", json={"code": "000000"}), 403, "wrong_code")
    assert (await person.sign_in()).status_code == 204


async def test_a_recovery_code_signs_in_once_however_it_is_typed(person: Person) -> None:
    codes = await person.turn_on()
    typed = codes[0].replace("-", " ").lower()
    both = await asyncio.gather(person.sign_in(typed), person.sign_in(codes[0]))
    assert sorted(r.status_code for r in both) == [204, 403]
    assert (await person.http.get("two-step")).json()["recovery_codes_left"] == 9
    assert "A recovery code was used" in await person.subjects()


async def test_the_same_code_twice_at_once_works_once(person: Person) -> None:
    await person.turn_on()
    both = await asyncio.gather(*(person.sign_in(person.code()) for _ in range(2)))
    assert sorted(r.status_code for r in both) == [204, 403]


async def test_guessing_codes_is_stopped_from_every_address_until_a_reset(person: Person) -> None:
    await person.turn_on()
    for _ in range(5):
        refused(await person.sign_in("000000"), 403, "wrong_code")
    refused(await person.sign_in(person.code()), 429, "too_many_attempts")
    await person.auth.browser().post("forgot-password", json={"email": person.email})
    token = await person.auth.link_token(person.email)
    done = await person.auth.browser().post(
        "reset-password", json={"token": token, "password": NEW_PASSWORD}
    )
    assert done.status_code == 204
    # A new password doesn't turn it off.
    refused(await person.sign_in(password=NEW_PASSWORD), 403, "code_needed")
    assert (await person.sign_in(person.code(), NEW_PASSWORD)).status_code == 204


async def test_a_confirmation_link_is_no_way_around_the_code(auth: Auth, person: Person) -> None:
    http, email = auth.browser(), new_email()
    await register(http, email)
    first = await auth.link_token(email)
    await http.post("resend-verification", json={"email": email})
    second = await auth.link_token(email)
    assert first != second
    body = {"token": first, "password": PASSWORD}
    assert (await http.post("verify-email", json=body)).status_code == 204
    await Person(auth, http, email).turn_on()
    stranger = auth.browser()
    refused(
        await stranger.post("verify-email", json={"token": second, "password": PASSWORD}),
        403,
        "code_needed",
    )
    assert not stranger.cookies


async def test_turning_it_off_and_new_codes_need_the_password_and_a_code(person: Person) -> None:
    codes = await person.turn_on()
    for path in ("two-step/off", "two-step/recovery-codes"):
        refused(await person.http.post(path, json={"password": PASSWORD}), 403, "code_needed")
        body = {"password": "wrong password", "code": person.code()}
        refused(await person.http.post(path, json=body), 403, "wrong_password")
    renewed = await person.http.post(
        "two-step/recovery-codes", json={"password": PASSWORD, "code": person.code()}
    )
    fresh = renewed.json()["codes"]
    assert not set(fresh) & set(codes)
    refused(await person.sign_in(codes[0]), 403, "wrong_code")
    off = await person.http.post("two-step/off", json={"password": PASSWORD, "code": fresh[0]})
    assert off.status_code == 204
    assert (await person.sign_in()).status_code == 204
    assert "Two-step sign-in is off" in await person.subjects()


async def test_it_cant_be_replaced_while_on(person: Person) -> None:
    await person.turn_on()
    body = {"password": PASSWORD, "code": person.code()}
    refused(await person.http.post("two-step/start", json=body), 409, "already_on")
    assert (await person.sign_in(person.code(1))).status_code == 204  # the first key still works


async def test_keys_and_codes_are_not_stored_readably(
    person: Person, owner: AsyncConnection
) -> None:
    codes = await person.turn_on()
    row = (
        await owner.execute(
            text(
                "SELECT s.sealed_key, array_agg(r.code_hash) FROM second_steps s "
                "JOIN users u ON u.id = s.user_id JOIN recovery_codes r ON r.user_id = u.id "
                "WHERE u.email = :email GROUP BY 1"
            ),
            {"email": person.email},
        )
    ).one()
    assert person.key not in row[0]
    stored = b"".join(row[1])
    assert not any(c.replace("-", "").encode() in stored for c in codes)


async def test_without_the_sites_key_recovery_codes_still_work(person: Person) -> None:
    codes = await person.turn_on()
    person.auth.app.state.resources.sealer = Sealer(decode_key(new_key()))  # it was changed
    refused(await person.sign_in(person.code()), 503, "codes_unavailable")
    assert (await person.sign_in(codes[0])).status_code == 204


async def test_it_says_when_the_site_cant_offer_it(auth: Auth) -> None:
    http = auth.browser()
    await auth.verified(http, new_email())
    assert (await http.get("two-step")).json()["available"] is False
    refused(await http.post("two-step/start", json={"password": PASSWORD}), 503, "not_set_up")


async def test_the_operator_can_turn_it_off_for_someone_locked_out(person: Person) -> None:
    await person.turn_on()
    await second_step.turn_off_for(person.auth.app.state.resources.database, person.email)
    assert (await person.http.get("me")).status_code == 401  # signed out everywhere
    assert (await person.sign_in()).status_code == 204
    assert "Two-step sign-in is off" in await person.subjects()


def test_a_sealed_key_opens_only_for_its_person() -> None:
    from uuid import uuid4

    sealer, me = Sealer(decode_key(new_key())), uuid4()
    sealed = sealer.seal_code_key(b"k" * 20, me)
    assert sealer.open_code_key(sealed, me) == b"k" * 20
    with pytest.raises(SealError):
        sealer.open_code_key(sealed, uuid4())


# Changing the password


async def test_a_new_password_signs_out_other_devices_and_ends_links(person: Person) -> None:
    elsewhere = person.auth.browser()
    assert (await login(elsewhere, person.email)).status_code == 204
    await elsewhere.post("forgot-password", json={"email": person.email})
    reset = await person.auth.link_token(person.email)

    wrong = {"password": "wrong password", "new_password": NEW_PASSWORD}
    refused(await person.http.post("change-password", json=wrong), 403, "wrong_password")
    weak = {"password": PASSWORD, "new_password": "short"}
    refused(await person.http.post("change-password", json=weak), 422, "weak_password")
    good = {"password": PASSWORD, "new_password": NEW_PASSWORD}
    assert (await person.http.post("change-password", json=good)).status_code == 204

    assert (await person.http.get("me")).status_code == 200
    assert (await elsewhere.get("me")).status_code == 401
    refused(await person.sign_in(), 401, "invalid_credentials")
    assert (await person.sign_in(password=NEW_PASSWORD)).status_code == 204
    body = {"token": reset, "password": "yet another phrase"}
    refused(await person.auth.browser().post("reset-password", json=body), 400, "invalid_link")
    assert (await person.subjects())[-1] == "Your password was changed"


async def test_changes_need_a_code_when_two_step_is_on(person: Person) -> None:
    await person.turn_on()
    body = {"password": PASSWORD, "new_password": NEW_PASSWORD}
    refused(await person.http.post("change-password", json=body), 403, "code_needed")
    body = {"password": PASSWORD, "email": new_email()}
    refused(await person.http.post("change-email", json=body), 403, "code_needed")


async def test_trying_passwords_from_an_open_browser_is_limited(person: Person) -> None:
    body = {"password": "wrong password", "new_password": NEW_PASSWORD}
    for _ in range(10):
        refused(await person.http.post("change-password", json=body), 403, "wrong_password")
    right = body | {"password": PASSWORD}
    refused(await person.http.post("change-password", json=right), 429, "too_many_attempts")


# Changing the address


async def ask(person: Person, email: str) -> None:
    body = {"password": PASSWORD, "email": email}
    response = await person.http.post("change-email", json=body)
    assert (response.status_code, response.content) == (204, b"")


async def test_a_new_address_works_once_confirmed_with_the_password(person: Person) -> None:
    new = new_email()
    await person.auth.browser().post("forgot-password", json={"email": person.email})
    reset = await person.auth.link_token(person.email)
    await ask(person, new)
    token = await person.auth.link_token(new)
    assert (await person.http.get("me")).json()["email"] == person.email  # not yet
    assert "A change of email address was asked for" in await person.subjects()

    stranger = person.auth.browser()
    body = {"token": token, "password": "a stranger's guess"}
    refused(await stranger.post("confirm-new-email", json=body), 403, "wrong_password")
    body = {"token": token, "password": PASSWORD}
    assert (await stranger.post("confirm-new-email", json=body)).status_code == 204
    refused(await stranger.post("confirm-new-email", json=body), 400, "invalid_link")

    assert (await person.http.get("me")).json()["email"] == new
    refused(await person.sign_in(), 401, "invalid_credentials")
    assert (await login(person.auth.browser(), new)).status_code == 204
    assert (await person.subjects())[-1] == "Your email address was changed"
    body = {"token": reset, "password": NEW_PASSWORD}
    refused(await stranger.post("reset-password", json=body), 400, "invalid_link")


async def test_an_address_in_use_is_told_only_to_its_owner(person: Person) -> None:
    taken = new_email()
    await person.auth.verified(person.auth.browser(), taken)
    await ask(person, taken)
    latest = (await person.auth.emails(taken))[-1]
    assert latest["subject"] == "[MOCK] You already have an account"
    assert "#" not in latest["text"] and person.email not in latest["text"]


async def test_an_address_registered_before_the_link_is_opened_stays_theirs(
    person: Person,
) -> None:
    new = new_email()
    await ask(person, new)
    token = await person.auth.link_token(new)
    await person.auth.verified(person.auth.browser(), new)
    body = {"token": token, "password": PASSWORD}
    refused(await person.http.post("confirm-new-email", json=body), 400, "invalid_link")
    assert (await person.http.get("me")).json()["email"] == person.email


async def test_changing_the_password_stops_a_change_of_address(person: Person) -> None:
    new = new_email()
    await ask(person, new)
    token = await person.auth.link_token(new)
    body = {"password": PASSWORD, "new_password": NEW_PASSWORD}
    assert (await person.http.post("change-password", json=body)).status_code == 204
    for password in (PASSWORD, NEW_PASSWORD):
        given = {"token": token, "password": password}
        refused(await person.http.post("confirm-new-email", json=given), 400, "invalid_link")


async def test_a_link_of_one_kind_does_nothing_elsewhere(person: Person) -> None:
    new = new_email()
    await ask(person, new)
    body = {"token": await person.auth.link_token(new), "password": NEW_PASSWORD}
    for path in ("reset-password", "verify-email"):
        refused(await person.auth.browser().post(path, json=body), 400, "invalid_link")


async def test_the_operators_address_is_changed_in_the_settings_first(person: Person) -> None:
    settings = person.auth.app.state.settings
    person.auth.app.state.settings = settings.model_copy(
        update={
            "platform_admin_email": person.email,
            "platform_admin_code_key": type(settings.database_url)(totp.new_key()),
        }
    )
    body = {"password": PASSWORD, "email": new_email()}
    refused(await person.http.post("change-email", json=body), 409, "operator_email")


# Passwords from breaches

# SHA-1 of "correct horse battery staple" is ABF7A AD6438836DBE526AA231ABDE2D0EEF74D42.
BREACHED = "correct horse battery staple"
REST = "AD6438836DBE526AA231ABDE2D0EEF74D42"


def breach_list(answer: Any, asked: list[httpx.Request] | None = None) -> PwnedPasswords:
    def handle(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, text=answer)

    return PwnedPasswords(transport=httpx.MockTransport(handle))


async def test_only_five_characters_of_the_hash_are_sent() -> None:
    asked: list[httpx.Request] = []
    found = breach_list(f"0000:3\r\n{REST}:384\r\n", asked)
    assert await found.has(BREACHED)
    assert str(asked[0].url) == "https://api.pwnedpasswords.com/range/ABF7A"
    assert asked[0].headers["add-padding"] == "true"
    assert not asked[0].content
    await found.close()


@pytest.mark.parametrize(
    "answer",
    [
        f"{REST}:0",  # padding
        f"{REST[:-1]}0:9",
        httpx.Response(503),
        httpx.ConnectTimeout("too slow"),
        f"{REST}:many",
    ],
)
async def test_a_password_not_listed_or_not_checked_is_allowed(answer: Any) -> None:
    found = breach_list(answer)
    assert not await found.has(BREACHED)
    await found.close()


async def test_breached_passwords_are_refused_wherever_one_is_chosen(person: Person) -> None:
    person.auth.app.state.resources.breached = breach_list(f"{REST}:384")
    browser = person.auth.browser()
    refused(await register(browser, new_email(), BREACHED), 422, "weak_password")
    await browser.post("forgot-password", json={"email": person.email})
    token = await person.auth.link_token(person.email)
    body = {"token": token, "password": BREACHED}
    refused(await browser.post("reset-password", json=body), 422, "weak_password")
    body = {"password": PASSWORD, "new_password": BREACHED}
    refused(await person.http.post("change-password", json=body), 422, "weak_password")
    assert (await person.sign_in()).status_code == 204  # nothing changed, and signing in is as ever
