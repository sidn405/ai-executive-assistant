"""Faults reach the operator, once a day each, with nothing about a customer."""

import asyncio
import json
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import structlog
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import NullPool, text
from sqlalchemy.ext.asyncio import create_async_engine
from structlog.testing import capture_logs

from app import operator
from app.auth.tenancy import Access
from app.config import Settings
from app.integrations.sentry import Sentry
from app.main import create_app
from app.services import spending
from app.utils.alerts import Alerts, where
from app.utils.logging import configure_logging
from app.utils.pauses import PauseWatch
from backups import __main__ as backups
from tests.browser import Auth
from tests.database import TestDatabaseSettings
from tests.shop import Shop

DSN = "https://0123456789abcdef@o1.ingest.example.com/42"


class Inbox:
    """In place of Sentry: keeps what arrives, as it arrives."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.answer, json={})

    @property
    def raw(self) -> str:
        return "\n".join(r.content.decode() for r in self.requests)

    @property
    def items(self) -> list[dict[str, Any]]:
        return [json.loads(r.content.split(b"\n", 2)[2]) for r in self.requests]


@pytest.fixture
def inbox() -> Iterator[Inbox]:
    yield Inbox()
    configure_logging()  # the logging is shared by the whole run


def alerts(inbox: Inbox, **options: Any) -> Alerts:
    sentry = Sentry(DSN, environment="test", transport=httpx.MockTransport(inbox))
    made = Alerts(sentry, **options)
    configure_logging(made)
    return made


async def test_what_is_sent_to_sentry(inbox: Inbox) -> None:
    sending = alerts(inbox)
    structlog.get_logger().error("worker_error", error_type="KeyError", at=["workers/x.py:1 run"])
    sending.close()
    [request], [event] = inbox.requests, inbox.items
    assert str(request.url) == "https://o1.ingest.example.com/api/42/envelope/"
    assert "sentry_key=0123456789abcdef" in request.headers["x-sentry-auth"]
    header, item, body = request.content.split(b"\n", 2)
    assert json.loads(item) == {"type": "event", "length": len(body)}
    assert json.loads(header)["event_id"] == event["event_id"]
    assert event["message"] == "The background worker had an error"
    assert (event["level"], event["environment"]) == ("error", "test")
    assert event["tags"] == {"event": "worker_error", "error_type": "KeyError"}
    assert event["extra"] == {"at": ["workers/x.py:1 run"]}


async def test_customer_details_never_leave(inbox: Inbox) -> None:
    """Whatever someone later adds to a log line."""
    sending = alerts(inbox)
    structlog.get_logger().error(
        "unhandled_error",
        error_type="mia@example.com",  # an allowed field, with something else in it
        reason="Please call Mia Torres back about the leak",
        code="+15045550100",
        limit="5045550100",
        kind="customer_email",
        caller_name="Mia Torres",
        transcript="My address is 12 Oak Street",
        tenant_id="0198c0de-0000-7000-8000-000000000000",
        request_id="abc123",
        ms="Mia",
        at=["Mia Torres said hello there", "services/calls.py:10 answer"],
        exception="ValueError: Mia Torres",
    )
    sending.close()
    [event] = inbox.items
    assert event["tags"] == {"event": "unhandled_error", "kind": "customer_email"}
    assert event["extra"] == {"at": ["services/calls.py:10 answer"]}
    # Not only "504": the random id and the time of a report have those digits now and then.
    for private in ("Mia", "5045550100", "Oak", "0198c0de", "abc123", "example.com"):
        assert private not in inbox.raw


async def test_a_crash_says_where_without_the_address_or_the_message(inbox: Inbox) -> None:
    app = create_app(Settings(_env_file=None, app_env="test"))
    sending = alerts(inbox)

    async def crash(customer: str) -> None:
        spending.Limits.from_settings(customer)  # type: ignore[arg-type]

    app.get("/test/{customer}/crash")(crash)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        assert (await http.get("/test/mia-torres/crash?phone=5045550100")).status_code == 500
    sending.close()
    [event] = inbox.items
    assert event["message"] == "A page or request failed"
    assert event["tags"]["route"] == "/test/{customer}/crash"
    assert event["tags"]["error_type"] == "AttributeError"
    assert event["extra"]["at"][-1].startswith("services/spending.py:")
    assert event["extra"]["at"][-1].endswith(" from_settings")
    assert "mia" not in inbox.raw and "5045550100" not in inbox.raw


def test_only_our_own_code_is_named() -> None:
    try:
        json.loads("{")
    except ValueError as error:
        assert where(error) == []


async def test_each_fault_is_sent_once_a_day(inbox: Inbox) -> None:
    day = [date(2026, 12, 28)]
    sending = alerts(inbox, today=lambda: day[0])
    log = structlog.get_logger()
    for _ in range(50):
        log.warning("webhook_rejected", provider="stripe", path="/a")
    log.warning("webhook_rejected", provider="twilio", path="/b")
    day[0] += timedelta(days=1)
    log.warning("webhook_rejected", provider="stripe", path="/a")
    sending.close()
    assert [e["message"] for e in inbox.items] == [
        "A notice from a provider was refused: stripe",
        "A notice from a provider was refused: twilio",
        "A notice from a provider was refused: stripe",
    ]
    first, _, next_day = [e["fingerprint"] for e in inbox.items]
    assert first != next_day  # so a second day is a new issue, and a new email


async def test_a_flood_of_different_faults_stops(inbox: Inbox) -> None:
    sending = alerts(inbox)
    for number in range(300):
        structlog.get_logger().error("odd", code=f"c{number}")
        await asyncio.sleep(0)
    sending.close()
    assert 0 < len(inbox.items) <= 100


async def test_routine_lines_and_jobs_to_be_tried_again_are_not_sent(inbox: Inbox) -> None:
    sending = alerts(inbox)
    log = structlog.get_logger()
    log.info("request", status=500)
    log.warning("rate_limited", limit="sign_in")
    log.warning("spending_limit", scope="business")
    log.error("outbox_attempt_failed", kind="call_email", final=False)
    log.error("outbox_attempt_failed", kind="customer_email", final=True)
    sending.close()
    assert [e["message"] for e in inbox.items] == [
        "A background job failed for good: customer_email"
    ]


async def test_a_report_sentry_refused_is_tried_with_the_next_one(inbox: Inbox) -> None:
    inbox.answer = 429
    sending = alerts(inbox)
    structlog.get_logger().error("worker_error")
    for _ in range(100):
        if inbox.requests and not sending._sent:
            break
        await asyncio.sleep(0.02)
    inbox.answer = 200
    structlog.get_logger().error("worker_error")
    sending.close()
    assert len(inbox.requests) == 2


async def test_an_unreachable_sentry_holds_nothing_up() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        time.sleep(0.5)
        raise httpx.ConnectError("no route")

    sending = Alerts(Sentry(DSN, transport=httpx.MockTransport(refuse)))
    configure_logging(sending)
    started = time.monotonic()
    structlog.get_logger().error("worker_error")
    assert time.monotonic() - started < 0.1
    sending.close()
    configure_logging()


def test_the_address_is_checked() -> None:
    assert Settings(_env_file=None, sentry_dsn=SecretStr(DSN)).sentry_dsn
    for wrong in ("https://example.com/1", "http://ab@example.com/1", "nonsense"):
        with pytest.raises(ValidationError) as caught:
            Settings(_env_file=None, sentry_dsn=SecretStr(wrong))
        assert "SENTRY_DSN must look like" in str(caught.value)
        assert wrong not in str(caught.value)


async def test_the_app_reports_when_it_is_set_up(
    inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Sentry
    monkeypatch.setattr(
        "app.dependencies.Sentry",
        lambda dsn, environment: real(dsn, transport=httpx.MockTransport(inbox)),
    )
    app = create_app(Settings(_env_file=None, app_env="test", sentry_dsn=SecretStr(DSN)))
    async with app.router.lifespan_context(app):
        structlog.get_logger().error("worker_error")
    assert len(inbox.items) == 1  # sent by the time the app has stopped


async def test_the_operator_can_send_a_test(
    inbox: Inbox, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(operator, "get_settings", lambda: given)
    assert await operator.main(["test-alert"]) == 2
    given = Settings(_env_file=None, app_env="test", sentry_dsn=SecretStr(DSN))
    real = Sentry
    monkeypatch.setattr(
        operator,
        "Sentry",
        lambda dsn, environment: real(dsn, transport=httpx.MockTransport(inbox)),
    )
    assert await operator.main(["test-alert"]) == 0
    inbox.answer = 403
    assert await operator.main(["test-alert"]) == 1
    assert "did not accept" in capsys.readouterr().out
    first, second = (e["fingerprint"] for e in inbox.items)
    assert first != second  # each test is a new email


# The app freezing


async def paused(blocking: bool) -> dict[str, Any]:
    watch = PauseWatch(report_after=0.3, every=0.02)
    with capture_logs() as lines:
        watch.start()
        await asyncio.sleep(0.1)
        if blocking:
            time.sleep(0.8)  # noqa: ASYNC251 - the fault being tried
        await asyncio.sleep(0.1)
        await watch.stop()
    found = [line for line in lines if line["event"] == "app_paused"]
    assert len(found) == blocking
    return dict(found[0]) if found else {}


async def test_a_freeze_is_noticed() -> None:
    await paused(blocking=False)
    line = await paused(blocking=True)
    assert 600 <= line["ms"] <= 3000
    assert line["cpu_ms"] < 400  # it waited; it wasn't busy
    assert line["whole_process"] is False  # only the main thread stopped


async def test_a_freeze_in_our_code_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.utils.alerts.APP", Path(__file__).parent)
    assert any("test_alerts.py" in place for place in (await paused(blocking=True))["at"])


# The outside check


@pytest.fixture
async def running(migrated: TestDatabaseSettings) -> FastAPI:
    engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
    async with engine.begin() as connection:  # other tests leave jobs waiting
        await connection.execute(
            text(
                "UPDATE outbox_events SET status = 'done', payload = '{}' "
                "WHERE status IN ('pending', 'processing')"
            )
        )
    await engine.dispose()
    return create_app(
        Settings(
            _env_file=None,
            app_env="test",
            database_url=migrated.test_database_url,
            redis_url=migrated.redis_url,
        )
    )


async def add_job(migrated: TestDatabaseSettings, status: str, minutes: int) -> None:
    engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO outbox_events "
                "(kind, payload, dedupe_key, status, available_at, locked_until) "
                "VALUES ('example', '{}', :key, :status, now() - CAST(:age AS interval), "
                "now() - CAST(:age AS interval))"
            ),
            {"key": uuid4().hex, "status": status, "age": timedelta(minutes=minutes)},
        )
    await engine.dispose()


@pytest.mark.parametrize(
    ("status", "minutes", "expected"),
    [
        ("pending", 14, (200, "working", "on_time")),
        ("pending", 16, (503, "not_working", "late")),
        ("processing", 14, (200, "working", "on_time")),
        ("processing", 16, (503, "not_working", "late")),
        ("done", 999, (200, "working", "on_time")),
        ("failed", 999, (200, "working", "on_time")),  # reported when it failed
    ],
)
async def test_a_stuck_job_fails_the_outside_check(
    running: FastAPI,
    migrated: TestDatabaseSettings,
    status: str,
    minutes: int,
    expected: tuple[int, str, str],
) -> None:
    await add_job(migrated, status, minutes)
    async with (
        running.router.lifespan_context(running),
        AsyncClient(transport=ASGITransport(app=running), base_url="http://test") as http,
    ):
        answer = await http.get("/api/v1/health/working")
        ready = await http.get("/api/v1/health/ready")
    assert (answer.status_code, *answer.json().values()) == expected
    assert ready.status_code == 200  # so the hosting provider can still start a version to fix it


async def test_the_outside_check_fails_without_a_database(client: AsyncClient) -> None:
    answer = await client.get("/api/v1/health/working")
    assert answer.status_code == 503
    assert answer.json() == {"status": "not_working", "jobs": "unknown"}


# The daily Claude limit


async def test_the_operator_is_told_once_most_of_the_daily_limit_is_used(
    auth: Auth, shop: Shop, migrated: TestDatabaseSettings
) -> None:
    tenant_id = UUID(shop.id)
    async with auth.app.state.resources.database.tenant_session(tenant_id) as session:
        access = Access(session, tenant_id, None, None, "owner")
        used = await spending.reserve(access, 1, spending.Limits(10**12, 10**12))
        total = await access.session.scalar(
            text("SELECT cost_micros FROM platform_spend WHERE day = :day"), {"day": used.day}
        )
        limits = spending.Limits(10**12, (total + 1000) * 10)
        gap = limits.platform_micros * 8 // 10 - total
        with capture_logs() as lines:
            await spending.reserve(access, gap - 5, limits)
            assert lines == []
            await spending.reserve(access, 10, limits)
            await spending.reserve(access, 10, limits)
        await access.session.rollback()
    assert [(line["event"], line["scope"]) for line in lines] == [("spending_low", "platform")]


# Backups


@pytest.mark.parametrize("fault", [None, SystemExit("refused"), KeyError("x")])
async def test_sentry_hears_how_the_backup_went(
    fault: BaseException | None, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = backups.BackupSettings.model_construct(sentry_dsn=SecretStr(DSN))
    monkeypatch.setattr(backups, "BackupSettings", lambda: settings)
    real = Sentry
    monkeypatch.setattr(
        backups, "Sentry", lambda dsn: real(dsn, transport=httpx.MockTransport(inbox))
    )

    def back_up(_: object) -> None:
        if fault:
            raise fault

    monkeypatch.setattr(backups, "back_up", back_up)
    if fault:
        with pytest.raises(type(fault)):
            backups.main()
    else:
        backups.main()
    started, ended = inbox.items
    assert (started["status"], ended["status"]) == ("in_progress", "error" if fault else "ok")
    assert started["check_in_id"] == ended["check_in_id"]
    assert started["monitor_config"]["schedule"] == {"type": "crontab", "value": "0 8 * * *"}
    assert "refused" not in inbox.raw


async def test_a_backup_is_made_even_if_sentry_is_down(
    inbox: Inbox, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox.answer = 500
    settings = backups.BackupSettings.model_construct(sentry_dsn=SecretStr(DSN))
    monkeypatch.setattr(backups, "BackupSettings", lambda: settings)
    real = Sentry
    monkeypatch.setattr(
        backups, "Sentry", lambda dsn: real(dsn, transport=httpx.MockTransport(inbox))
    )
    made: list[object] = []
    monkeypatch.setattr(backups, "back_up", made.append)
    backups.main()
    assert made == [settings]
    assert "Sentry could not be told" in capsys.readouterr().out
