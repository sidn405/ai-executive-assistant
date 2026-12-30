"""The background worker: jobs side by side, stopping without losing any, and old records."""

import asyncio
import os
import signal
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import resend
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncConnection
from structlog.testing import capture_logs

from app.config import Settings
from app.integrations.mock.mailer import DevOutboxMailer
from app.integrations.resend import mailer as resend_mailer
from app.models import OutboxEvent, WebhookEvent
from app.services import outbox
from app.workers import __main__ as service
from app.workers.outbox import AT_ONCE, AT_ONCE_IN_API, Event, OutboxWorker, build_worker
from tests.browser import ORIGIN, Auth, new_email, register
from tests.database import TestDatabaseSettings
from tests.shop import Shop, open_shop


class Slow(OutboxWorker):
    """Jobs that wait until they are let go. It queues none of its own, or it would also have
    those of every business that other tests made."""

    async def _nothing(self) -> None:
        pass

    clean_up = queue_calendar_syncs = queue_briefings = _nothing
    queue_automations = queue_supplies = _nothing

    def prepare(self) -> None:
        self.began: list[UUID] = []
        self.most = self.now = 0
        self.go = asyncio.Event()

    async def _handle(self, event: Event) -> None:
        if event.kind != "example":
            return
        self.began.append(event.id)
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            await self.go.wait()
        finally:
            self.now -= 1


def slow(auth: Auth, **changes: Any) -> Slow:
    resources = auth.app.state.resources
    worker = Slow(
        resources.database,
        DevOutboxMailer(auth.outbox),
        ORIGIN,
        lambda: resources.model,
        auth.worker._limits,
        **changes,
    )
    worker.prepare()
    return worker


async def queue(auth: Auth, shop: Shop, count: int, kind: str = "example") -> None:
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(
            insert(OutboxEvent)
            .inline()
            .values(
                [
                    {
                        "tenant_id": UUID(shop.id),
                        "kind": kind,
                        "payload": {},
                        "dedupe_key": str(uuid4()),
                    }
                    for _ in range(count)
                ]
            )
        )


async def statuses(owner: AsyncConnection, shop: Shop) -> list[str]:
    await owner.rollback()
    found = await owner.scalars(
        text("SELECT status FROM outbox_events WHERE tenant_id = :t AND kind = 'example'"),
        {"t": UUID(shop.id)},
    )
    return sorted(found.all())


async def until(check: Any, seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not check():  # noqa: ASYNC110 - it asks about another task's work
            await asyncio.sleep(0.02)


@pytest.fixture(autouse=True)
async def nothing_left_over(auth: Auth, owner: AsyncConnection) -> None:
    """Jobs other tests left behind, some of them waiting to be tried again."""
    await owner.execute(
        text("UPDATE outbox_events SET status = 'done', locked_until = NULL WHERE status <> 'done'")
    )
    await owner.commit()


@pytest.fixture
async def running(auth: Auth, shop: Shop) -> AsyncIterator[tuple[Slow, asyncio.Task[None]]]:
    worker = slow(auth, at_once=3, stop_seconds=0.3)
    task = asyncio.create_task(worker.run())
    yield worker, task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
async def another(auth: Auth) -> AsyncIterator[Shop]:
    made = await open_shop(auth)
    yield made
    await made.http.aclose()


async def test_jobs_run_side_by_side_up_to_a_limit(
    auth: Auth, shop: Shop, owner: AsyncConnection, running: tuple[Slow, asyncio.Task[None]]
) -> None:
    worker, _ = running
    await queue(auth, shop, 1)
    await until(lambda: len(worker.began) == 1)
    await queue(auth, shop, 6)
    await until(lambda: len(worker.began) == 3)
    await asyncio.sleep(1.3)  # it looks for more every second
    assert (worker.most, len(worker.began)) == (3, 3)
    worker.go.set()
    await until(lambda: len(worker.began) == 7)
    async with asyncio.timeout(5):
        while await statuses(owner, shop) != ["done"] * 7:  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    assert (worker.most, len(set(worker.began))) == (3, 7)


async def test_a_slow_job_holds_up_no_one_else(
    auth: Auth, shop: Shop, running: tuple[Slow, asyncio.Task[None]]
) -> None:
    worker, _ = running
    await queue(auth, shop, 1)
    await until(lambda: worker.began)
    email = new_email()
    await register(auth.browser(), email)
    # `_handle` above drops other kinds, so what matters is that the job is taken and finished.
    before = time.monotonic()
    database = auth.app.state.resources.database
    while time.monotonic() - before < 5:
        async with database.system_session() as session:
            late = await session.scalar(text("SELECT overdue_outbox_events(interval '0')"))
        if late == 0:
            break
        await asyncio.sleep(0.05)
    assert late == 0
    assert worker.now == 1  # the slow one still runs


async def test_stopping_finishes_the_jobs_in_hand_and_takes_no_more(
    auth: Auth, shop: Shop, owner: AsyncConnection, running: tuple[Slow, asyncio.Task[None]]
) -> None:
    worker, task = running
    worker._stop_seconds = 5
    await queue(auth, shop, 5)
    await until(lambda: len(worker.began) == 3)
    task.cancel()
    await asyncio.sleep(0.1)
    assert not task.done()
    worker.go.set()
    await asyncio.gather(task, return_exceptions=True)
    assert await statuses(owner, shop) == ["done"] * 3 + ["pending"] * 2


async def test_a_job_that_wont_finish_is_left_for_the_next_worker(
    auth: Auth, shop: Shop, owner: AsyncConnection, running: tuple[Slow, asyncio.Task[None]]
) -> None:
    worker, task = running
    await queue(auth, shop, 1)
    await until(lambda: worker.began)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert await statuses(owner, shop) == ["processing"]
    await owner.execute(
        text("UPDATE outbox_events SET locked_until = now() WHERE tenant_id = :t"),
        {"t": UUID(shop.id)},
    )
    await owner.commit()
    following = slow(auth)
    following.go.set()
    assert await following.run_once() >= 1
    assert await statuses(owner, shop) == ["done"]


async def test_a_job_that_cant_be_marked_done_doesnt_stop_the_others(
    auth: Auth, shop: Shop, owner: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = slow(auth)
    worker.go.set()
    whole, failed = worker._finish, list[UUID]()

    async def breaks_once(event: Event, error: str | None) -> None:
        if not failed:
            failed.append(event.id)
            raise ConnectionError
        await whole(event, error)

    monkeypatch.setattr(worker, "_finish", breaks_once)
    await queue(auth, shop, 3)
    with capture_logs() as logs:
        assert await worker.run_once() == 3
    assert await statuses(owner, shop) == ["done", "done", "processing"]
    assert [e["error_type"] for e in logs if e["event"] == "worker_error"] == ["ConnectionError"]


@pytest.mark.parametrize("kind", ["calendar_sync", "quickbooks_invoice"])
async def test_some_jobs_of_one_business_take_turns(
    auth: Auth, shop: Shop, another: Shop, owner: AsyncConnection, kind: str
) -> None:
    """Its calendars and its QuickBooks company take one at a time."""
    await queue(auth, shop, 3, kind)
    worker, done = slow(auth), list[UUID]()

    async def taken() -> list[Event]:
        return [e for e in await worker._claim(10) if e.tenant_id == UUID(shop.id)]

    (first,) = await taken()
    assert await taken() == []  # the others wait, and it costs them none of their tries
    await queue(auth, another, 1, kind)
    assert [e.tenant_id for e in await worker._claim(10)] == [UUID(another.id)]
    # Two whose workers both died don't wait for each other.
    await owner.execute(
        text(
            "UPDATE outbox_events SET status = 'processing', attempts = 1, "
            "locked_until = now() - interval '1 second' WHERE tenant_id = :t AND kind = :kind"
        ),
        {"t": UUID(shop.id), "kind": kind},
    )
    await owner.commit()
    for _ in range(3):
        (event,) = await taken()
        assert event.attempts == 2
        done.append(event.id)
        await worker._finish(event, None)
    assert first.id in done and len(set(done)) == 3
    assert await taken() == []


async def test_other_jobs_of_one_business_dont_wait(auth: Auth, shop: Shop) -> None:
    await queue(auth, shop, 3)
    assert len(await slow(auth)._claim(10)) == 3


async def test_the_service_stops_when_told_to(
    migrated: TestDatabaseSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[OutboxWorker] = []

    def remember(*args: Any, **changes: Any) -> OutboxWorker:
        made.append(build_worker(*args, **changes))
        return made[0]

    monkeypatch.setattr(service, "build_worker", remember)
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=migrated.test_database_url,
        redis_url=migrated.redis_url,
        dev_outbox_dir=tmp_path,
    )
    # Nothing is due, so that no other test's job is done here.
    monkeypatch.setattr(OutboxWorker, "_claim", lambda self, most: asyncio.sleep(0, []))
    monkeypatch.setattr(OutboxWorker, "clean_up", lambda self: asyncio.sleep(0))
    task = asyncio.create_task(service.main(settings))
    await until(lambda: made)
    await asyncio.sleep(0.2)
    os.kill(os.getpid(), signal.SIGTERM)
    stopped, _ = await asyncio.wait({task}, timeout=5)
    task.cancel()
    assert stopped
    assert made[0]._at_once == AT_ONCE
    assert made[0]._stop_seconds >= 45  # as long as a job may take


def test_the_api_runs_fewer_jobs_at_once() -> None:
    """They share its database connections with live calls."""
    assert AT_ONCE_IN_API < AT_ONCE


async def test_only_old_finished_records_are_forgotten(
    auth: Auth, shop: Shop, owner: AsyncConnection
) -> None:
    async def add(status: str, days: int) -> str:
        key = str(uuid4())
        await owner.execute(
            text(
                "INSERT INTO outbox_events (tenant_id, kind, payload, dedupe_key, status,"
                " available_at) VALUES (:t, 'example', '{}', :key, :status,"
                " now() - :days * interval '1 day')"
            ),
            {"t": UUID(shop.id), "key": key, "status": status, "days": days},
        )
        return key

    await add("done", 91)
    kept = {await add("done", 89), await add("failed", 400)}
    waiting = await add("pending", -100)  # for a time to come
    database = auth.app.state.resources.database
    old, new = str(uuid4()), str(uuid4())
    await owner.commit()
    async with database.system_session() as session:
        for key in (old, new):
            await session.execute(
                insert(WebhookEvent).inline().values(provider="mock", event_key=key)
            )
    await owner.execute(
        text(
            "UPDATE webhook_events SET created_at = now() - interval '91 days' "
            "WHERE event_key = :key"
        ),
        {"key": old},
    )
    await owner.commit()
    await auth.worker.clean_up()
    left = await owner.scalars(
        text("SELECT dedupe_key FROM outbox_events WHERE tenant_id = :t AND kind = 'example'"),
        {"t": UUID(shop.id)},
    )
    assert set(left.all()) == {*kept, waiting}
    seen = await owner.scalars(
        text("SELECT event_key FROM webhook_events WHERE event_key IN (:old, :new)"),
        {"old": old, "new": new},
    )
    assert list(seen.all()) == [new]


def test_records_outlast_what_they_protect_against() -> None:
    assert outbox.KEEP_FINISHED.days >= 60  # Stripe sends a notice again for up to 30 days


async def test_emails_are_spaced_out_for_resend(monkeypatch: pytest.MonkeyPatch) -> None:
    times: list[float] = []
    monkeypatch.setattr(resend.Emails, "send", lambda *_: times.append(time.monotonic()))
    monkeypatch.setattr(resend_mailer, "GAP_SECONDS", 0.05)
    mailer = resend_mailer.ResendMailer(api_key="test", sender="Example <a@example.com>")
    await asyncio.gather(
        *(mailer.send(to="b@example.com", subject="Hi", text="Hi") for _ in range(5))
    )
    times.sort()
    assert times[-1] - times[0] >= 0.05 * 4 - 0.02
