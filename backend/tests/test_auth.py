"""Accounts, tested through the HTTP API against real PostgreSQL and Redis."""

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from random import randrange
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth import rate_limit, service
from app.auth.passwords import password_problem, verify_password
from app.auth.tokens import hash_token
from app.config import Settings
from app.database import Database
from app.main import create_app
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import NEW_PASSWORD, ORIGIN, PASSWORD, Auth, login, new_email, register
from tests.database import TestDatabaseSettings

LIMITS = Limits(10**6, 10**6)


def outcome(response: Response) -> tuple[int, object]:
    body = response.json() if response.content else None
    if isinstance(body, dict):
        body.pop("request_id")
    return response.status_code, body


# The main path


async def test_register_verify_and_sign_in(auth: Auth) -> None:
    browser, email = auth.browser(), new_email()
    assert (await register(browser, email)).status_code == 204
    assert not browser.cookies

    refused = await login(browser, email)
    assert (refused.status_code, refused.json()["code"]) == (403, "email_not_verified")

    token = await auth.link_token(email)
    verified = await browser.post("verify-email", json={"token": token, "password": PASSWORD})
    assert verified.status_code == 204
    cookie = verified.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie

    me = (await browser.get("me")).json()
    assert me["email"] == email
    assert me["full_name"] == "Test Person"
    assert me["businesses"] == []

    assert (await browser.post("logout")).status_code == 204
    assert (await browser.get("me")).status_code == 401
    assert (await login(browser, email.upper())).status_code == 204  # case does not matter
    assert (await browser.get("me")).status_code == 200


async def test_cookie_is_secure_over_https() -> None:
    settings = Settings(_env_file=None, public_app_url="https://app.example.com")
    assert settings.secure_cookies


async def test_secrets_are_stored_only_as_hashes(auth: Auth, owner: AsyncConnection) -> None:
    browser, email = auth.browser(), new_email()
    await register(browser, email)
    token = await auth.link_token(email)
    await browser.post("verify-email", json={"token": token, "password": PASSWORD})
    cookie = browser.cookies["vea_session"]
    rows = (
        await owner.execute(
            text(
                "SELECT u.password_hash, t.token_hash, s.token_hash FROM users u "
                "JOIN email_tokens t ON t.user_id = u.id JOIN user_sessions s ON s.user_id = u.id "
                "WHERE u.email = :email"
            ),
            {"email": email},
        )
    ).one()
    assert rows[0].startswith("$argon2id$")
    assert (rows[1], rows[2]) == (hash_token(token), hash_token(cookie))
    leftovers = await owner.scalar(
        text("SELECT count(*) FROM outbox_events WHERE payload::text LIKE :email"),
        {"email": f"%{email}%"},
    )
    assert leftovers == 0


# Uniform answers


async def test_answers_do_not_reveal_whether_an_account_exists(auth: Auth) -> None:
    known, unknown = new_email(), new_email()
    await auth.verified(auth.browser(), known)

    for path in ("forgot-password", "resend-verification"):
        answers = [
            outcome(await auth.browser().post(path, json={"email": email}))
            for email in (known, unknown)
        ]
        assert answers[0] == answers[1] == (204, None)

    wrong = [outcome(await login(auth.browser(), e, "wrong password")) for e in (known, unknown)]
    assert wrong[0] == wrong[1]
    assert wrong[0][0] == 401

    again = [outcome(await register(auth.browser(), e)) for e in (known, new_email())]
    assert again[0] == again[1] == (204, None)
    assert await auth.emails(unknown) == []


async def test_registering_again_changes_nothing_and_tells_the_owner(auth: Auth) -> None:
    owner, email = auth.browser(), new_email()
    await auth.verified(owner, email)
    assert (await register(auth.browser(), email, "an attacker's password")).status_code == 204
    latest = (await auth.emails(email))[-1]
    assert latest["subject"] == "[MOCK] You already have an account"
    assert "#" not in latest["text"]
    assert (await login(auth.browser(), email, "an attacker's password")).status_code == 401
    assert (await login(auth.browser(), email)).status_code == 204


async def test_an_account_registered_by_someone_else_cannot_be_confirmed_by_a_click(
    auth: Auth,
) -> None:
    victim = new_email()
    await register(auth.browser(), victim, "an attacker's password")
    token = await auth.link_token(victim)
    response = await auth.browser().post(
        "verify-email", json={"token": token, "password": "the victim's own password"}
    )
    assert response.status_code == 401
    refused = await login(auth.browser(), victim, "an attacker's password")
    assert refused.json()["code"] == "email_not_verified"

    # The real owner of the address takes the account over with a reset.
    await auth.browser().post("forgot-password", json={"email": victim})
    reset = {"token": await auth.link_token(victim), "password": NEW_PASSWORD}
    assert (await auth.browser().post("reset-password", json=reset)).status_code == 204
    assert (await login(auth.browser(), victim, NEW_PASSWORD)).status_code == 204
    assert (await login(auth.browser(), victim, "an attacker's password")).status_code == 401


# Email links


async def test_links_work_once(auth: Auth) -> None:
    email = new_email()
    await register(auth.browser(), email)
    body = {"token": await auth.link_token(email), "password": PASSWORD}
    first = await auth.browser().post("verify-email", json=body)
    second = await auth.browser().post("verify-email", json=body)
    assert (first.status_code, second.status_code) == (204, 400)
    assert second.json()["code"] == "invalid_link"


async def test_simultaneous_use_of_a_link_succeeds_once(auth: Auth) -> None:
    email = new_email()
    await auth.verified(auth.browser(), email)
    await auth.browser().post("forgot-password", json={"email": email})
    token = await auth.link_token(email)
    responses = await asyncio.gather(
        *(
            auth.browser().post(
                "reset-password", json={"token": token, "password": f"{NEW_PASSWORD} {i}"}
            )
            for i in range(5)
        )
    )
    assert sorted(r.status_code for r in responses) == [204, 400, 400, 400, 400]


@pytest.mark.parametrize(
    ("path", "purpose"), [("verify-email", "verify"), ("reset-password", "reset")]
)
async def test_expired_links_are_refused(
    auth: Auth, owner: AsyncConnection, path: str, purpose: str
) -> None:
    email = new_email()
    await register(auth.browser(), email)
    if purpose == "reset":
        await auth.browser().post("forgot-password", json={"email": email})
    token = await auth.link_token(email)
    await owner.execute(
        text("UPDATE email_tokens SET expires_at = now() WHERE token_hash = :hash"),
        {"hash": hash_token(token)},
    )
    await owner.commit()
    response = await auth.browser().post(path, json={"token": token, "password": PASSWORD})
    assert (response.status_code, response.json()["code"]) == (400, "invalid_link")


async def test_a_link_cannot_be_used_for_another_purpose(auth: Auth) -> None:
    email = new_email()
    await register(auth.browser(), email)
    body = {"token": await auth.link_token(email), "password": NEW_PASSWORD}
    assert (await auth.browser().post("reset-password", json=body)).status_code == 400


# Reset and sessions


async def test_reset_signs_out_everywhere_and_cancels_other_links(auth: Auth) -> None:
    laptop, phone, email = auth.browser(), auth.browser(), new_email()
    await auth.verified(laptop, email)
    await login(phone, email)
    await laptop.post("forgot-password", json={"email": email})
    older = await auth.link_token(email)
    await laptop.post("forgot-password", json={"email": email})
    newer = await auth.link_token(email)
    assert older != newer

    weak = await laptop.post("reset-password", json={"token": newer, "password": "short"})
    assert (weak.status_code, weak.json()["code"]) == (422, "weak_password")  # link survives
    done = await laptop.post("reset-password", json={"token": newer, "password": NEW_PASSWORD})
    assert done.status_code == 204

    for browser in (laptop, phone):
        assert (await browser.get("me")).status_code == 401
    reused = await laptop.post("reset-password", json={"token": older, "password": PASSWORD})
    assert reused.status_code == 400
    assert (await login(phone, email)).status_code == 401
    assert (await login(phone, email, NEW_PASSWORD)).status_code == 204
    assert (await auth.emails(email))[-1]["subject"] == "[MOCK] Your password was changed"


async def test_a_reset_during_sign_in_wins(auth: Auth, monkeypatch: pytest.MonkeyPatch) -> None:
    email = new_email()
    await auth.verified(auth.browser(), email)
    await auth.browser().post("forgot-password", json={"email": email})
    reset = {"token": await auth.link_token(email), "password": NEW_PASSWORD}
    check = verify_password

    async def reset_while_checking(password_hash: str | None, password: str) -> bool:
        matches = await check(password_hash, password)
        assert (await auth.browser().post("reset-password", json=reset)).status_code == 204
        return matches

    monkeypatch.setattr(service, "verify_password", reset_while_checking)
    assert (await login(auth.browser(), email)).status_code == 401


async def test_sessions_can_be_listed_and_revoked_only_by_their_user(auth: Auth) -> None:
    laptop, phone, stranger = auth.browser(), auth.browser(), auth.browser()
    email = new_email()
    await auth.verified(laptop, email)
    await login(phone, email)
    await auth.verified(stranger, new_email())

    listed = (await laptop.get("sessions")).json()
    assert sorted(s["current"] for s in listed) == [False, True]
    other = next(s["id"] for s in listed if not s["current"])
    assert (await stranger.delete(f"sessions/{other}")).status_code == 404
    assert (await phone.get("me")).status_code == 200
    assert (await laptop.delete(f"sessions/{other}")).status_code == 204
    assert (await phone.get("me")).status_code == 401


async def test_signing_in_again_replaces_the_browsers_session(auth: Auth) -> None:
    browser, email = auth.browser(), new_email()
    await auth.verified(browser, email)
    old = browser.cookies["vea_session"]
    await login(browser, email)
    assert browser.cookies["vea_session"] != old
    copy = auth.browser()
    copy.cookies.set("vea_session", old)
    assert (await copy.get("me")).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE user_sessions SET expires_at = now()",
        "UPDATE user_sessions SET last_seen_at = now() - interval '7 days 1 minute'",
        "UPDATE users SET status = 'disabled'",
    ],
)
async def test_sessions_end(auth: Auth, owner: AsyncConnection, change: str) -> None:
    browser, email = auth.browser(), new_email()
    await auth.verified(browser, email)
    column = "id" if change.startswith("UPDATE users") else "user_id"
    await owner.execute(
        text(f"{change} WHERE {column} = (SELECT id FROM users WHERE email = :email)"),  # noqa: S608
        {"email": email},
    )
    await owner.commit()
    assert (await browser.get("me")).status_code == 401


# Cross-site requests


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example", "X-Requested-With": "vea"},
        {"Origin": "null", "X-Requested-With": "vea"},
        {"X-Requested-With": "vea"},
        {"Origin": ORIGIN},
    ],
)
async def test_cross_site_requests_are_refused(auth: Auth, headers: dict[str, str]) -> None:
    browser = auth.browser()
    await auth.verified(browser, new_email())
    del browser.headers["Origin"], browser.headers["X-Requested-With"]
    response = await browser.post("logout", headers=headers)
    assert (response.status_code, response.json()["code"]) == (403, "cross_site_request")
    assert (await browser.get("me")).status_code == 200


async def test_every_state_changing_route_checks_the_origin(auth: Auth) -> None:
    paths = auth.app.openapi()["paths"]
    checked = 0
    async with AsyncClient(
        transport=ASGITransport(app=auth.app), base_url="http://localhost"
    ) as outsider:
        for path, methods in paths.items():
            for method in methods.keys() & {"post", "put", "patch", "delete"}:
                url = re.sub(r"\{\w+\}", str(uuid4()), path)
                response = await outsider.request(method, url, json={})
                if path.startswith("/api/v1/zapier/"):
                    # Not for browsers: a cookie means nothing here, only a business's key does.
                    assert response.json()["code"] == "key_refused", path
                    continue
                assert response.status_code == 403, path
                assert response.json()["code"] == "cross_site_request"
                checked += 1
    assert checked >= 8


# Limits


async def test_repeated_failures_lock_the_account_until_a_reset(auth: Auth) -> None:
    email = new_email()
    await auth.verified(auth.browser(), email)
    for _ in range(rate_limit.LOGIN_ACCOUNT.count):
        assert (await login(auth.browser(), email, "wrong password")).status_code == 401
    # A different address each time, and now even the right password is refused.
    locked = await login(auth.browser(), email)
    assert (locked.status_code, locked.json()["code"]) == (429, "too_many_attempts")
    assert 0 < int(locked.headers["retry-after"]) <= rate_limit.LOGIN_ACCOUNT.seconds

    await auth.browser().post("forgot-password", json={"email": email})
    body = {"token": await auth.link_token(email), "password": NEW_PASSWORD}
    await auth.browser().post("reset-password", json=body)
    assert (await login(auth.browser(), email, NEW_PASSWORD)).status_code == 204


async def test_unknown_accounts_lock_in_the_same_way(auth: Auth) -> None:
    email = new_email()
    codes = [
        (await login(auth.browser(), email)).status_code
        for _ in range(rate_limit.LOGIN_ACCOUNT.count + 1)
    ]
    assert codes == [401] * rate_limit.LOGIN_ACCOUNT.count + [429]


async def test_one_network_cannot_try_many_accounts(auth: Auth) -> None:
    network = f"2001:db8:{randrange(65536):x}:{randrange(65536):x}"
    codes = [
        (await login(auth.browser(ip=f"{network}::{i + 1:x}"), new_email())).status_code
        for i in range(rate_limit.LOGIN_IP.count + 1)
    ]
    assert codes[-2:] == [401, 429]


async def test_nobody_can_flood_an_inbox(auth: Auth) -> None:
    email = new_email()
    codes = [
        (await auth.browser().post("forgot-password", json={"email": email})).status_code
        for _ in range(rate_limit.EMAIL_ADDRESS.count + 1)
    ]
    assert codes[-2:] == [204, 429]


async def test_sign_in_is_refused_without_redis(migrated: TestDatabaseSettings) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            database_url=migrated.test_database_url,
            redis_url=SecretStr("redis://127.0.0.1:1/0"),
        )
    )
    async with app.router.lifespan_context(app):
        browser = Auth(app, None, Path()).browser()  # type: ignore[arg-type]
        response = await login(browser, new_email())
    assert (response.status_code, response.json()["code"]) == (503, "temporarily_unavailable")


# Passwords


@pytest.mark.parametrize(
    ("password", "accepted"),
    [
        ("short", False),
        ("x" * 129, False),
        ("aaaaaaaaaaaaaaa", False),
        ("Password1234!", False),
        ("qwertyqwerty12", False),
        ("harbor.demo2026", False),
        ("correct horse battery", True),
        ("password managers are useful", True),
        ("Zürich läuft früh los", True),
    ],
)
def test_password_rules(password: str, accepted: bool) -> None:
    assert (password_problem(password, email="harbor.demo@example.com") is None) is accepted


@pytest.mark.parametrize(
    "email", ["nope", "a@b", "a b@example.com", "a@example.com\nBcc: x@y.zz", "<a@example.com>"]
)
async def test_malformed_addresses_are_refused(auth: Auth, email: str) -> None:
    assert (await register(auth.browser(), email)).status_code == 422


# The outbox


class FlakyMailer:
    def __init__(self, failures: int, succeed: Callable[[str], None]) -> None:
        self.failures, self._succeed = failures, succeed

    async def send(self, *, to: str, subject: str, text: str, **extra: Any) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError(f"could not reach {to}")
        self._succeed(to)

    async def send_many(self, emails: Any, **extra: Any) -> set[int]:
        raise NotImplementedError


async def outbox_row(owner: AsyncConnection, email: str) -> tuple[str, int, str | None]:
    await owner.rollback()
    row = (
        await owner.execute(
            text(
                "SELECT status, attempts, last_error FROM outbox_events "
                "WHERE payload->>'email' = :email"
            ),
            {"email": email},
        )
    ).one()
    return row.status, row.attempts, row.last_error


async def make_due(owner: AsyncConnection) -> None:
    await owner.execute(
        text(
            "UPDATE outbox_events SET available_at = now(), locked_until = now() "
            "WHERE kind = 'account_email'"
        )
    )
    await owner.commit()


async def test_failed_mail_is_retried(auth: Auth, owner: AsyncConnection) -> None:
    await auth.emails("nobody")  # clear work left by other tests
    email, sent = new_email(), list[str]()
    await register(auth.browser(), email)
    resources = auth.app.state.resources
    worker = OutboxWorker(
        resources.database, FlakyMailer(1, sent.append), ORIGIN, lambda: resources.model, LIMITS
    )
    assert await worker.run_once() == 1
    assert await outbox_row(owner, email) == ("pending", 1, "ConnectionError")
    assert await worker.run_once() == 0  # waits before trying again
    await make_due(owner)
    assert await worker.run_once() == 1
    assert sent == [email]


async def test_mail_is_abandoned_after_the_last_attempt(auth: Auth, owner: AsyncConnection) -> None:
    await auth.emails("nobody")
    email, sent = new_email(), list[str]()
    await register(auth.browser(), email)
    resources = auth.app.state.resources
    worker = OutboxWorker(
        resources.database, FlakyMailer(99, sent.append), ORIGIN, lambda: resources.model, LIMITS
    )
    attempts = 0
    while await worker.run_once():
        attempts += 1
        await make_due(owner)
    assert (attempts, sent) == (8, [])


async def test_work_is_recovered_when_a_worker_dies(auth: Auth, owner: AsyncConnection) -> None:
    await auth.emails("nobody")
    email = new_email()
    await register(auth.browser(), email)
    lost = await auth.worker._claim(5)
    assert len(lost) == 1
    assert await auth.worker.run_once() == 0  # still leased to the lost worker
    await make_due(owner)
    assert len(await auth.emails(email)) == 1
    await auth.worker._finish(lost[0], "LateError")  # the old worker cannot undo it
    assert await auth.worker.run_once() == 0


async def test_concurrent_workers_do_not_share_events(auth: Auth) -> None:
    await auth.emails("nobody")
    for _ in range(6):
        await register(auth.browser(), new_email())
    claims = await asyncio.gather(*(auth.worker._claim(5) for _ in range(4)))
    ids = [event.id for claim in claims for event in claim]
    assert len(ids) == len(set(ids)) == 6


async def test_cleanup_removes_only_old_sessions(
    auth: Auth, owner: AsyncConnection, database: Database
) -> None:
    old, current = auth.browser(), auth.browser()
    await auth.verified(old, new_email())
    await auth.verified(current, new_email())
    stale = hash_token(old.cookies["vea_session"])
    await owner.execute(
        text(
            "UPDATE user_sessions SET expires_at = now() - interval '31 days' WHERE token_hash = :h"
        ),
        {"h": stale},
    )
    await owner.commit()
    await service.delete_expired(database)
    remaining = await owner.scalar(
        text("SELECT count(*) FROM user_sessions WHERE token_hash = :h"), {"h": stale}
    )
    assert remaining == 0
    assert (await current.get("me")).status_code == 200


# The development outbox


async def test_development_outbox(auth: Auth) -> None:
    email = new_email()
    await register(auth.browser(), email)
    await auth.emails(email)
    messages = (await auth.browser().get("../dev/outbox")).json()
    assert [m["to"] for m in messages].count(email) == 1


async def test_development_outbox_is_absent_when_deployed() -> None:
    app = create_app(
        Settings(
            _env_file=None,
            app_env="staging",
            public_app_url="https://staging.example.com",
            database_url=SecretStr("postgresql+asyncpg://u:p@127.0.0.1:1/x"),
            redis_url=SecretStr("redis://127.0.0.1:1/0"),
        )
    )
    assert not [r for r in app.routes if "/dev" in getattr(r, "path", "")]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/dev/outbox")).status_code == 404
