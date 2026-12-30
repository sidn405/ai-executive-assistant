"""Calendar sync with Apple, Google and Outlook, against stand-ins for their servers."""

import secrets
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.calendars import NONCE_COOKIE
from app.auth.sealed import Sealer, SealError
from app.config import Settings
from app.database import Database
from app.integrations import ical
from app.integrations.apple import AppleCalendar, allowed
from app.integrations.calendars import App, CalendarProviders
from app.integrations.mock.mailer import DevOutboxMailer
from app.integrations.ports import CalendarError, EventDraft
from app.models import (
    AuditEntry,
    CalendarBusyTime,
    CalendarConnection,
    CalendarEventLink,
    Membership,
    OutboxEvent,
)
from app.services import appointments, calendar_sync
from app.services.calls import CallerLine
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import ORIGIN, Auth
from tests.calendar_fakes import APP_PASSWORD, APPLE_ID, Network, ics
from tests.demo import open_demo
from tests.shop import Shop, open_shop, refused, set_membership

CHICAGO = ZoneInfo("America/Chicago")
TWO_HOURS = timedelta(hours=2)


def weekday(ahead: int = 3) -> date:
    """A weekday at least `ahead` days away, when the demo business is open 08:00 to 18:00."""
    day = datetime.now(CHICAGO).date() + timedelta(days=ahead)
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day


DAY = weekday()


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=CHICAGO)


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def providers(auth: Auth, network: Network, monkeypatch: pytest.MonkeyPatch) -> CalendarProviders:
    made = CalendarProviders(
        Sealer(secrets.token_bytes(32)),
        google=App("google-client", "google-secret"),
        microsoft=App("microsoft-client", "microsoft-secret"),
        mock=True,
        transport=network.transport(),
    )
    monkeypatch.setattr(auth.app.state.resources, "calendars", made)
    return made


@pytest.fixture
async def demo(auth: Auth, providers: CalendarProviders) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture
def database(auth: Auth) -> Database:
    found: Database = auth.app.state.resources.database
    return found


def only(status: dict[str, Any]) -> Any:
    """The one connected account, or None."""
    found = status["connections"]
    assert len(found) <= 1, found
    return found[0] if found else None


async def path(shop: Shop, after: str = "") -> str:
    found = only(await shop.get("calendar/connections"))
    return f"calendar/connections/{found['id']}{after}"


async def connect_apple(shop: Shop, *, choose: bool = True, busy: tuple[str, ...] = ()) -> Any:
    response = await shop.http.post(
        "calendar/connections/apple", json={"apple_id": APPLE_ID, "app_password": APP_PASSWORD}
    )
    assert response.status_code == 201, response.text
    if choose:
        home = "https://p01-caldav.icloud.com:443/123/calendars/home/"
        response = await shop.http.put(
            await path(shop, "/calendars"),
            json={"write_calendar_id": home, "busy_calendar_ids": list(busy)},
        )
        assert response.status_code == 200, response.text
    return response.json()


async def connection(database: Database, shop: Shop) -> CalendarConnection:
    async with database.tenant_session(UUID(shop.id)) as session:
        found: CalendarConnection | None = await session.scalar(select(CalendarConnection))
        assert found is not None
        return found


async def sync(database: Database, providers: CalendarProviders, shop: Shop) -> None:
    found = await connection(database, shop)
    await calendar_sync.sync(database, providers, UUID(shop.id), found.id)


async def book(shop: Shop, start: datetime, title: str = "Standard home clean") -> str:
    response = await shop.http.post(
        "appointments", json={"title": title, "starts_at": start.isoformat(), "minutes": 120}
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def hold(database: Database, shop: Shop, start: datetime) -> str:
    async with CallerLine(database, UUID(shop.id)).open("member") as access:
        made = await appointments.book(
            access,
            title="Deep clean",
            starts_at=start,
            length=TWO_HOURS,
            status="pending",
            source="assistant",
        )
        return str(made.id)


async def appointment(shop: Shop, appointment_id: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = await shop.get("appointments")
    return next(a for a in found if a["id"] == appointment_id)


def home_events(network: Network) -> dict[str, list[ical.Occurrence]]:
    return {
        name: ical.occurrences(
            stored.data, at(0) - timedelta(days=400), at(0) + timedelta(days=400), CHICAGO
        )
        for name, stored in network.icloud.events("home").items()
    }


def event_text(network: Network, appointment_id: str) -> str:
    return network.icloud.events("home")[f"{appointment_id}.ics"].data.decode()


async def free_times(database: Database, shop: Shop, day: date = DAY) -> list[datetime]:
    async with CallerLine(database, UUID(shop.id)).open("member") as access:
        return await appointments.free_times(access, TWO_HOURS, day, 1, datetime.now(UTC))


# ----- Connecting -----


async def test_apple_password_is_checked_then_sealed_and_never_shown(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    wrong = await demo.http.post(
        "calendar/connections/apple", json={"apple_id": APPLE_ID, "app_password": "wrong"}
    )
    refused(wrong, 422, "calendar_password_refused")
    assert only(await demo.get("calendar/connections")) is None

    status = await connect_apple(demo, choose=False)
    assert only(status)["provider"] == "apple"
    assert only(status)["account_name"] == APPLE_ID
    # Two calendars can take events, so the owner chooses; nothing is written meanwhile.
    assert only(status)["write_calendar_id"] is None
    assert APP_PASSWORD not in str(status) and APP_PASSWORD not in str(
        await demo.get("calendar/connections")
    )
    stored = await connection(database, demo)
    assert APP_PASSWORD.encode() not in stored.credentials
    assert providers.sealer
    opened = providers.sealer.open(stored.credentials, UUID(demo.id), stored.id)
    assert opened["password"] == APP_PASSWORD
    with pytest.raises(SealError):  # bound to its business and row
        providers.sealer.open(stored.credentials, UUID(int=1), stored.id)
    with pytest.raises(SealError):
        Sealer(secrets.token_bytes(32)).open(stored.credentials, UUID(demo.id), stored.id)

    listed = await demo.get(await path(demo, "/calendars"))
    assert {c["name"]: c["writable"] for c in listed} == {
        "Home": True,
        "Work": True,
        "US Holidays": False,
    }  # Reminders holds tasks, not events
    again = await demo.http.post(
        "calendar/connections/apple", json={"apple_id": APPLE_ID, "app_password": APP_PASSWORD}
    )
    refused(again, 409, "calendar_already_connected")


async def test_only_listed_writable_calendars_can_be_chosen(demo: Shop) -> None:
    await connect_apple(demo, choose=False)
    base = "https://p01-caldav.icloud.com:443/123/calendars/"
    for body, code in [
        ({"write_calendar_id": base + "holidays/"}, "calendar_not_writable"),
        ({"write_calendar_id": "https://evil.example/cal/"}, "calendar_not_writable"),
        (
            {"write_calendar_id": base + "home/", "busy_calendar_ids": ["https://evil.example/"]},
            "unknown_calendar",
        ),
    ]:
        refused(await demo.http.put(await path(demo, "/calendars"), json=body), 422, code)
    response = await demo.http.put(
        await path(demo, "/calendars"),
        json={"write_calendar_id": base + "home/", "busy_calendar_ids": [base + "holidays/"]},
    )
    assert response.status_code == 200, response.text
    found = only(response.json())
    assert found["write_calendar_name"] == "Home"
    assert found["busy_calendar_ids"] == [base + "home/", base + "holidays/"]


async def test_only_the_owner_can_connect_or_see_the_calendar(
    demo: Shop, database: Database, auth: Auth, providers: CalendarProviders
) -> None:
    await set_membership(database, demo, role="admin")
    refused(await demo.http.get("calendar/connections"), 403, "not_allowed")
    refused(
        await demo.http.post(
            "calendar/connections/apple", json={"apple_id": APPLE_ID, "app_password": APP_PASSWORD}
        ),
        403,
        "not_allowed",
    )
    await set_membership(database, demo, role="owner")
    await connect_apple(demo)
    mine = await path(demo)
    other = await open_shop(auth)
    try:
        assert only(await other.get("calendar/connections")) is None
        # This business's account can't be reached by its id from another business.
        refused(await other.http.delete(mine), 404, "no_calendar")
        refused(await other.http.get(mine + "/calendars"), 404, "no_calendar")
        choice: dict[str, Any] = {"write_calendar_id": None, "busy_calendar_ids": []}
        refused(await other.http.put(mine + "/calendars", json=choice), 404, "no_calendar")
        refused(await other.http.delete(f"calendar/connections/{uuid4()}"), 404, "no_calendar")
        # Another business's id in the header is refused before anything is read.
        other.http.headers["X-Tenant-Id"] = demo.id
        refused(await other.http.get("calendar/connections"), 404, "business_not_found")
    finally:
        await other.http.aclose()


async def test_nothing_can_connect_without_the_key(
    auth: Auth, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth.app.state.resources, "calendars", CalendarProviders(None, mock=True))
    shop = await open_shop(auth)
    try:
        status = await shop.get("calendar/connections")
        assert status["available"] == {
            "apple": False,
            "google": False,
            "microsoft": False,
            "mock": False,
        }
        refused(
            await shop.http.post(
                "calendar/connections/apple",
                json={"apple_id": APPLE_ID, "app_password": APP_PASSWORD},
            ),
            409,
            "calendar_not_set_up",
        )
    finally:
        await shop.http.aclose()


def test_the_practice_calendar_is_refused_in_production() -> None:
    with pytest.raises(ValueError, match="mocks are refused in production"):
        Settings(
            _env_file=None,
            app_env="production",
            public_app_url="https://example.com",
            database_url="postgresql://x",
            redis_url="redis://x",
            llm_provider="anthropic",
            anthropic_api_key="test-key",
            mail_provider="resend",
            resend_api_key="test-key",
            mail_from="a@example.com",
            telephony_provider="twilio",
            twilio_account_sid="AC1",
            twilio_auth_token="test-token",
            calendar_mock=True,
        )
    # Even if the settings check were bypassed, production offers no practice calendar.
    unchecked = Settings.model_construct(
        app_env="production",
        calendar_mock=True,
        calendar_credentials_key=SecretStr("A" * 43 + "="),
    )
    assert CalendarProviders.from_settings(unchecked).available()["mock"] is False
    local = Settings(_env_file=None, calendar_mock=True, calendar_credentials_key="A" * 43 + "=")
    assert CalendarProviders.from_settings(local).available()["mock"] is True
    with pytest.raises(ValueError, match="CALENDAR_CREDENTIALS_KEY"):
        Settings(_env_file=None, calendar_credentials_key="short")
    with pytest.raises(ValueError, match="GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET"):
        Settings(_env_file=None, google_client_id="only-the-id")


# ----- Apple: writing, following the owner's changes, and busy times -----


async def test_appointments_are_written_and_removed_as_they_change(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    confirmed = await book(demo, at(9))
    pending = await hold(database, demo, at(13))
    await sync(database, providers, demo)
    assert set(network.icloud.events("home")) == {f"{confirmed}.ics", f"{pending}.ics"}
    assert "STATUS:CONFIRMED" in event_text(network, confirmed)
    assert "STATUS:TENTATIVE" in event_text(network, pending)
    assert "SUMMARY:Pending: Deep clean" in event_text(network, pending)
    times = home_events(network)[f"{confirmed}.ics"][0]
    assert (times.starts_at, times.ends_at) == (at(9), at(11))

    # Approved: no longer tentative. Moved in the app: moved there. Cancelled: removed.
    decided = await demo.http.post(
        f"appointments/{pending}/decision", json={"decision": "approved"}
    )
    assert decided.status_code == 200, decided.text
    moved = await demo.http.patch(
        f"appointments/{confirmed}", json={"starts_at": at(10).isoformat()}
    )
    assert moved.status_code == 200, moved.text
    await sync(database, providers, demo)
    assert "STATUS:CONFIRMED" in event_text(network, pending)
    assert "Pending" not in event_text(network, pending)
    assert home_events(network)[f"{confirmed}.ics"][0].starts_at == at(10)
    assert (await appointment(demo, confirmed))["status"] == "confirmed"

    cancelled = await demo.http.post(f"appointments/{confirmed}/cancel")
    assert cancelled.status_code < 300, cancelled.text
    declined_id = await hold(database, demo, at(15))
    await sync(database, providers, demo)
    assert f"{declined_id}.ics" in network.icloud.events("home")
    await demo.http.post(f"appointments/{declined_id}/decision", json={"decision": "declined"})
    await sync(database, providers, demo)
    assert set(network.icloud.events("home")) == {f"{pending}.ics"}
    # Syncing again changes nothing on either side.
    before = {n: s.etag for n, s in network.icloud.events("home").items()}
    await sync(database, providers, demo)
    assert {n: s.etag for n, s in network.icloud.events("home").items()} == before


async def test_a_change_in_the_app_queues_a_sync_that_the_worker_runs(
    demo: Shop,
    database: Database,
    network: Network,
    providers: CalendarProviders,
    auth: Auth,
    tmp_path: Any,
) -> None:
    await connect_apple(demo)
    resources = auth.app.state.resources
    worker = OutboxWorker(
        database,
        DevOutboxMailer(tmp_path),
        ORIGIN,
        lambda: resources.model,
        Limits.from_settings(Settings(_env_file=None)),
        calendars=providers,
    )
    while await worker.run_once():
        pass
    made = await book(demo, at(9))
    async with database.tenant_session(UUID(demo.id)) as session:
        queued = await session.scalar(
            select(func.count()).where(
                OutboxEvent.kind == "calendar_sync", OutboxEvent.status == "pending"
            )
        )
    assert queued == 1
    while await worker.run_once():
        pass
    assert f"{made}.ics" in network.icloud.events("home")
    assert only(await demo.get("calendar/connections"))["last_synced_at"]
    # The five-minute sweep queues it again, and only once however often it runs.
    async with database.system_session() as session:
        await session.execute(text("SELECT queue_calendar_syncs()"))
        await session.execute(text("SELECT queue_calendar_syncs()"))
    async with database.tenant_session(UUID(demo.id)) as session:
        queued = await session.scalar(
            select(func.count()).where(
                OutboxEvent.kind == "calendar_sync", OutboxEvent.status == "pending"
            )
        )
    assert queued == 1


@pytest.mark.parametrize("ask", ["request_calendar_sync", "queue_calendar_syncs"])
async def test_a_change_during_a_sync_is_synced_afterwards_every_time(
    demo: Shop, database: Database, owner: AsyncConnection, ask: str
) -> None:
    connected = only(await connect_apple(demo))["id"]
    running = text(
        "UPDATE outbox_events SET status = 'processing' "
        "WHERE kind = 'calendar_sync' AND dedupe_key = :key"
    )
    await owner.execute(running, {"key": connected})
    await owner.commit()
    for _ in range(2):  # the second time, the same job is used again
        async with database.tenant_session(UUID(demo.id)) as session:
            await session.execute(text(f"SELECT {ask}()"))
        job = await owner.execute(
            text(
                "SELECT status, payload FROM outbox_events "
                "WHERE kind = 'calendar_sync' AND dedupe_key = :key"
            ),
            {"key": f"{connected}/again"},
        )
        assert tuple(job.one()) == ("pending", {"connection_id": connected})
        # As the worker leaves a finished job.
        await owner.execute(
            text(
                "UPDATE outbox_events SET status = 'done', payload = '{}' "
                "WHERE kind = 'calendar_sync' AND dedupe_key = :key"
            ),
            {"key": f"{connected}/again"},
        )
        await owner.commit()


async def test_moving_or_deleting_in_the_calendar_changes_the_appointment(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    moved_id = await book(demo, at(9))
    deleted_id = await book(demo, at(14))
    await sync(database, providers, demo)

    network.icloud.put("home", f"{moved_id}.ics", ics(at(11), at(13, 30), uid=f"{moved_id}@vea"))
    del network.icloud.events("home")[f"{deleted_id}.ics"]
    await sync(database, providers, demo)

    moved = await appointment(demo, moved_id)
    assert (moved_starts := datetime.fromisoformat(moved["starts_at"])) == at(11)
    assert datetime.fromisoformat(moved["ends_at"]) - moved_starts == timedelta(hours=2.5)
    assert (await appointment(demo, deleted_id))["status"] == "cancelled"
    async with database.tenant_session(UUID(demo.id)) as session:
        entries = (
            await session.scalars(
                select(AuditEntry).where(
                    AuditEntry.target_id.in_([UUID(moved_id), UUID(deleted_id)]),
                    AuditEntry.actor_type == "system",
                )
            )
        ).all()
    assert {(e.action, (e.changes or {}).get("source")) for e in entries} == {
        ("appointment.update", "calendar"),
        ("appointment.cancel", "calendar"),
    }
    # The move is now the agreed time: the next sync leaves it alone.
    before = network.icloud.events("home")[f"{moved_id}.ics"].etag
    await sync(database, providers, demo)
    assert network.icloud.events("home")[f"{moved_id}.ics"].etag == before


async def test_a_move_onto_another_appointment_is_refused_and_put_back(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    first = await book(demo, at(9))
    second = await book(demo, at(13))
    await sync(database, providers, demo)
    network.icloud.put("home", f"{first}.ics", ics(at(12), at(14), uid=f"{first}@vea"))
    await sync(database, providers, demo)
    assert datetime.fromisoformat((await appointment(demo, first))["starts_at"]) == at(9)
    await sync(database, providers, demo)  # the next sync writes the app's time back
    assert home_events(network)[f"{first}.ics"][0].starts_at == at(9)
    assert second


async def test_when_both_sides_changed_the_app_wins(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    made = await book(demo, at(9))
    await sync(database, providers, demo)
    network.icloud.put("home", f"{made}.ics", ics(at(15), at(17), uid=f"{made}@vea"))
    await demo.http.patch(f"appointments/{made}", json={"starts_at": at(10).isoformat()})
    await sync(database, providers, demo)
    assert datetime.fromisoformat((await appointment(demo, made))["starts_at"]) == at(10)
    assert home_events(network)[f"{made}.ics"][0].starts_at == at(10)


async def test_the_owners_own_events_block_times_and_only_their_times_are_kept(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    work = "https://p01-caldav.icloud.com:443/123/calendars/work/"
    await connect_apple(demo, busy=(work,))
    network.icloud.put("work", "dentist.ics", ics(at(10), at(11), SUMMARY="Dentist: private"))
    network.icloud.put("work", "lunch.ics", ics(at(12), at(13), TRANSP="TRANSPARENT"))
    network.icloud.put("work", "gone.ics", ics(at(14), at(15), STATUS="CANCELLED"))
    network.icloud.put("work", "birthday.ics", ics(DAY, DAY + timedelta(days=1)))
    before = await free_times(database, demo)
    await sync(database, providers, demo)
    after = await free_times(database, demo)
    blocked = set(before) - set(after)
    # A two-hour visit can't overlap 10:00 to 11:00. The free, cancelled and all-day ones don't
    # count.
    assert blocked == {at(8, 30), at(9), at(9, 30), at(10), at(10, 30)}
    async with database.tenant_session(UUID(demo.id)) as session:
        kept = (
            await session.execute(select(CalendarBusyTime.starts_at, CalendarBusyTime.ends_at))
        ).all()
        columns = {c.name for c in CalendarBusyTime.__table__.columns}
    assert [(s, e) for s, e in kept] == [(at(10), at(11))]
    assert columns == {"id", "tenant_id", "connection_id", "starts_at", "ends_at", "created_at"}
    # The assistant's own appointments aren't counted twice as busy.
    made = await book(demo, at(15))
    await sync(database, providers, demo)
    async with database.tenant_session(UUID(demo.id)) as session:
        assert await session.scalar(select(func.count()).select_from(CalendarBusyTime)) == 1
    assert made


async def test_the_owners_busy_times_keep_the_buffer_after_them(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    response = await demo.http.put(
        "appointments/settings", json={"buffer_minutes": 30, "booking_days_ahead": 30}
    )
    assert response.status_code == 200, response.text
    work = "https://p01-caldav.icloud.com:443/123/calendars/work/"
    await connect_apple(demo, busy=(work,))
    network.icloud.put("work", "dentist.ics", ics(at(8), at(9)))
    assert at(9) in await free_times(database, demo)
    await sync(database, providers, demo)
    after = await free_times(database, demo)
    assert at(9) not in after and at(9, 30) in after


async def test_a_repeating_event_blocks_each_occurrence(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    data = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:standup\r\n"
        f"DTSTART;TZID=America/Chicago:{at(8):%Y%m%dT%H%M%S}\r\n"
        f"DTEND;TZID=America/Chicago:{at(9):%Y%m%dT%H%M%S}\r\n"
        "RRULE:FREQ=DAILY;COUNT=3\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()
    network.icloud.put("home", "standup.ics", data)
    await sync(database, providers, demo)
    async with database.tenant_session(UUID(demo.id)) as session:
        kept = sorted((await session.scalars(select(CalendarBusyTime.starts_at))).all())
    assert kept == [at(8, day=DAY + timedelta(days=n)) for n in range(3)]


async def test_a_revoked_password_stops_syncing_until_connected_again(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    network.icloud.password = "revoked"
    await sync(database, providers, demo)
    status = await demo.get("calendar/connections")
    assert only(status)["problem"] == "signed_out"

    async def jobs() -> list[tuple[str, Any]]:
        async with database.tenant_session(UUID(demo.id)) as session:
            rows = await session.execute(
                select(OutboxEvent.status, OutboxEvent.available_at).where(
                    OutboxEvent.kind == "calendar_sync"
                )
            )
            return [(s, a) for s, a in rows]

    before = await jobs()
    await book(demo, at(9))  # no sync is queued for a calendar that refuses the password
    assert await jobs() == before
    refused(await demo.http.post("calendar/sync"), 409, "calendar_signed_out")
    assert (await demo.http.delete(await path(demo))).status_code == 204
    network.icloud.password = "new-password"  # the owner made a new one at Apple
    refused(
        await demo.http.post(
            "calendar/connections/apple",
            json={"apple_id": APPLE_ID, "app_password": APP_PASSWORD},
        ),
        422,
        "calendar_password_refused",
    )
    network.icloud.password = APP_PASSWORD
    await connect_apple(demo)
    assert only(await demo.get("calendar/connections"))["problem"] is None


async def test_an_unreachable_calendar_is_tried_again(
    demo: Shop,
    database: Database,
    network: Network,
    providers: CalendarProviders,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await connect_apple(demo)

    def down(request: Any) -> Any:
        import httpx

        raise httpx.ConnectError("down")

    monkeypatch.setattr(network.icloud, "handle", down)
    with pytest.raises(CalendarError):
        await sync(database, providers, demo)
    found = await connection(database, demo)
    assert found.problem == "unavailable" and found.sync_lease_until is None


async def test_two_syncs_of_one_business_never_run_at_once(
    demo: Shop, database: Database, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    found = await connection(database, demo)
    async with database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            text("UPDATE calendar_connections SET sync_lease_until = now() + interval '1 minute'")
        )
    with pytest.raises(calendar_sync.SyncBusy):
        await calendar_sync.sync(database, providers, UUID(demo.id), found.id)


async def test_disconnecting_forgets_the_account_and_its_busy_times(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    await connect_apple(demo)
    made = await book(demo, at(9))
    network.icloud.put("home", "own.ics", ics(at(14), at(15)))
    await sync(database, providers, demo)
    assert (await demo.http.delete(await path(demo))).status_code == 204
    assert only(await demo.get("calendar/connections")) is None
    async with database.tenant_session(UUID(demo.id)) as session:
        for model in (CalendarConnection, CalendarBusyTime, CalendarEventLink):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
        actions = set(await session.scalars(select(AuditEntry.action)))
    assert {"calendar.connect", "calendar.choose", "calendar.disconnect"} <= actions
    assert f"{made}.ics" in network.icloud.events("home")  # left in the owner's calendar


def test_apple_requests_go_only_to_icloud() -> None:
    assert allowed("https://p01-caldav.icloud.com:443/123/calendars/")
    for url in [
        "http://caldav.icloud.com/",
        "https://icloud.com.evil.example/",
        "https://evil.example/?x=.icloud.com",
        "https://user:pass@caldav.icloud.com/",
    ]:
        assert not allowed(url)


async def test_a_server_cant_send_the_password_elsewhere(network: Network) -> None:
    client = AppleCalendar(
        APPLE_ID,
        APP_PASSWORD,
        home="https://evil.example/123/calendars/",
        transport=network.transport(),
    )
    with pytest.raises(CalendarError):
        await client.calendars()
    client = AppleCalendar(APPLE_ID, APP_PASSWORD, transport=network.transport())
    home = "https://p01-caldav.icloud.com:443/123/calendars/home/"
    draft = EventDraft(UUID(int=7), "x", "y", at(9), at(10), False)
    with pytest.raises(CalendarError):  # an event id outside the chosen calendar
        await client.update(
            home, "https://p01-caldav.icloud.com:443/123/calendars/work/a.ics", draft, None
        )
    with pytest.raises(CalendarError):
        await client.delete(home, home + "../work/a.ics")
    await client.close()
    assert set(network.hosts) <= {"caldav.icloud.com", "p01-caldav.icloud.com"}


# ----- Google and Outlook -----


async def sign_in(shop: Shop, network: Network, provider: str) -> tuple[str, str]:
    response = await shop.http.post(f"calendar/sign-in/{provider}")
    assert response.status_code == 200, response.text
    url = response.json()["url"]
    fake = network.google if provider == "google" else network.graph
    code = fake.approve(url)
    state = parse_qs(urlsplit(url).query)["state"][0]
    return state, code


async def come_back(shop: Shop, provider: str, **query: str) -> str:
    response = await shop.http.get(f"calendar/sign-in/{provider}/callback", params=query)
    assert response.status_code == 303, response.text
    return str(response.headers["location"])


async def test_google_sign_in_with_pkce_then_two_way_sync(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    response = await demo.http.post("calendar/sign-in/google")
    url = response.json()["url"]
    query = parse_qs(urlsplit(url).query)
    assert urlsplit(url).netloc == "accounts.google.com"
    assert query["code_challenge_method"] == ["S256"] and query["access_type"] == ["offline"]
    assert query["redirect_uri"] == [f"{ORIGIN}/api/v1/calendar/sign-in/google/callback"]

    state, code = await sign_in(demo, network, "google")
    assert (
        await come_back(demo, "google", state=state, code=code)
        == f"{ORIGIN}/calendar?connected=google"
    )
    status = only(await demo.get("calendar/connections"))
    assert status["account_name"] == "owner@gmail.example"
    assert status["write_calendar_id"] == "owner@gmail.example"  # the only one it can write to

    made = await book(demo, at(9))
    pending = await hold(database, demo, at(13))
    await sync(database, providers, demo)
    events = network.google.events["owner@gmail.example"]
    assert set(events) == {"vea" + UUID(made).hex, "vea" + UUID(pending).hex}
    assert events["vea" + UUID(pending).hex]["status"] == "tentative"

    events["vea" + UUID(made).hex]["start"] = {"dateTime": at(11).isoformat()}
    events["vea" + UUID(made).hex]["end"] = {"dateTime": at(13).isoformat()}
    events["vea" + UUID(pending).hex]["status"] = "cancelled"  # deleted in Google
    await sync(database, providers, demo)
    assert datetime.fromisoformat((await appointment(demo, made))["starts_at"]) == at(11)
    assert (await appointment(demo, pending))["status"] == "cancelled"

    assert (await demo.http.delete(await path(demo))).status_code == 204
    assert network.google.revoked


def tampered(state: str) -> str:
    """With the first character of its signature changed, which always changes what it says. The
    last one doesn't: only some of its bits count."""
    body, _, mac = state.rpartition(".")
    return f"{body}.{'B' if mac[0] == 'A' else 'A'}{mac[1:]}"


async def test_a_sign_in_must_come_back_to_the_browser_and_owner_that_started_it(
    demo: Shop, auth: Auth, network: Network, providers: CalendarProviders
) -> None:
    state, code = await sign_in(demo, network, "google")
    # Another signed-in owner given the link (no cookie, different user) gets nowhere.
    other = await open_shop(auth)
    try:
        assert "calendar_error=sign_in_expired" in await come_back(
            other, "google", state=state, code=code
        )
    finally:
        await other.http.aclose()
    # This browser, with the state changed, gets nowhere either.
    assert "calendar_error=sign_in_expired" in await come_back(
        demo, "google", state=tampered(state), code=code
    )
    assert "calendar_error=sign_in_expired" in await come_back(
        demo, "microsoft", state=state, code=code
    )
    state, code = await sign_in(demo, network, "google")
    assert "calendar_error=sign_in_cancelled" in await come_back(
        demo, "google", state=state, error="access_denied"
    )
    assert only(await demo.get("calendar/connections")) is None


async def test_a_sign_in_cant_be_finished_by_another_owner_in_the_same_browser(
    demo: Shop, auth: Auth, database: Database, network: Network, providers: CalendarProviders
) -> None:
    state, code = await sign_in(demo, network, "google")
    nonce = demo.http.cookies.get(NONCE_COOKIE)
    assert nonce
    second = await open_shop(auth)
    try:
        me = await second.get("auth/me")
        async with database.tenant_session(UUID(demo.id)) as session:
            session.add(Membership(tenant_id=UUID(demo.id), user_id=UUID(me["id"]), role="owner"))
        second.http.headers["X-Tenant-Id"] = demo.id
        jar = "; ".join(f"{k}={v}" for k, v in second.http.cookies.items())
        response = await second.http.get(
            "calendar/sign-in/google/callback",
            params={"state": state, "code": code},
            headers={"Cookie": f"{jar}; {NONCE_COOKIE}={nonce}"},
        )
        assert response.status_code == 303, response.text
        assert "calendar_error=sign_in_expired" in response.headers["location"]
    finally:
        await second.http.aclose()
    assert only(await demo.get("calendar/connections")) is None


async def test_a_further_page_on_another_host_is_never_fetched(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    state, code = await sign_in(demo, network, "microsoft")
    await come_back(demo, "microsoft", state=state, code=code)
    network.graph.next_link = "https://graph.example.net/v1.0/me/calendarView?page=2"
    await sync(database, providers, demo)  # recorded, not retried: retrying wouldn't help
    assert "graph.example.net" not in network.hosts
    assert (await connection(database, demo)).problem == "unexpected"


async def test_outlook_sign_in_then_two_way_sync(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    state, code = await sign_in(demo, network, "microsoft")
    assert (
        await come_back(demo, "microsoft", state=state, code=code)
        == f"{ORIGIN}/calendar?connected=microsoft"
    )
    status = only(await demo.get("calendar/connections"))
    assert status["account_name"] == "owner@outlook.example"
    made = await book(demo, at(9))
    other = await book(demo, at(14))
    await sync(database, providers, demo)
    by_key = {e["transactionId"]: e for e in network.graph.events.values()}
    assert set(by_key) == {made, other}
    assert by_key[made]["showAs"] == "busy"
    network.graph.move(by_key[made]["id"], at(11), at(13))
    del network.graph.events[by_key[other]["id"]]
    await sync(database, providers, demo)
    assert datetime.fromisoformat((await appointment(demo, made))["starts_at"]) == at(11)
    assert (await appointment(demo, other))["status"] == "cancelled"


async def test_an_expired_access_token_is_renewed_and_kept(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    state, code = await sign_in(demo, network, "google")
    await come_back(demo, "google", state=state, code=code)
    network.google.access.clear()  # every access token now refused
    await book(demo, at(9))
    await sync(database, providers, demo)
    assert network.google.refreshes == 1
    assert len(network.google.events["owner@gmail.example"]) == 1
    await sync(database, providers, demo)  # the renewed token was stored with the connection
    assert network.google.refreshes == 1


async def test_the_practice_calendar_works_end_to_end(
    demo: Shop, database: Database, providers: CalendarProviders
) -> None:
    response = await demo.http.post("calendar/connections/practice")
    assert response.status_code == 201, response.text
    assert only(response.json())["write_calendar_name"].startswith("Practice calendar (mock")
    made = await book(demo, at(9))
    await sync(database, providers, demo)
    async with database.tenant_session(UUID(demo.id)) as session:
        link = await session.scalar(select(CalendarEventLink))
    assert link is not None and str(link.appointment_id) == made
    # Another process, or the same one after a restart, finds the event where it was left: the
    # practice calendar must not look emptied, which would cancel the appointment.
    stored = await connection(database, demo)
    assert providers.sealer is not None
    kept = providers.sealer.open(stored.credentials, UUID(demo.id), stored.id)
    assert [e["id"] for e in kept["events"]] == [link.event_id]
    elsewhere = CalendarProviders(providers.sealer, mock=True)
    await sync(database, elsewhere, demo)
    await sync(database, providers, demo)
    response = await demo.http.get("appointments", params={"status": "confirmed"})
    assert [a["id"] for a in response.json()] == [made]


# ----- Several accounts -----

GMAIL = "owner@gmail.example"
HOME = "https://p01-caldav.icloud.com:443/123/calendars/home/"


async def connect_google(shop: Shop, network: Network) -> dict[str, Any]:
    state, code = await sign_in(shop, network, "google")
    assert await come_back(shop, "google", state=state, code=code) == (
        f"{ORIGIN}/calendar?connected=google"
    )
    found = await shop.get("calendar/connections")
    return next(c for c in found["connections"] if c["provider"] == "google")


async def sync_each(
    database: Database, providers: CalendarProviders, shop: Shop, *ids: str
) -> None:
    for connection_id in ids:
        await calendar_sync.sync(database, providers, UUID(shop.id), UUID(connection_id))


def google_busy(network: Network, event_id: str, starts: datetime, ends: datetime) -> None:
    network.google.events[GMAIL][event_id] = {
        "id": event_id,
        "status": "confirmed",
        "start": {"dateTime": starts.isoformat()},
        "end": {"dateTime": ends.isoformat()},
        "etag": '"1"',
    }


def google_appointments(network: Network) -> set[str]:
    return {
        e["id"]
        for e in network.google.events[GMAIL].values()
        if e.get("status") != "cancelled" and "start" in e and e["id"] != "dentist"
    }


async def test_appointments_go_to_one_account_and_every_account_blocks_times(
    demo: Shop,
    database: Database,
    network: Network,
    providers: CalendarProviders,
    owner: AsyncConnection,
) -> None:
    apple = (await connect_apple(demo))["connections"][0]
    google = await connect_google(demo, network)
    # Appointments already go to Apple, so Google only blocks times, from its one calendar.
    assert google["write_calendar_id"] is None and google["busy_calendar_ids"] == [GMAIL]
    status = await demo.get("calendar/connections")
    assert [c["provider"] for c in status["connections"]] == ["apple", "google"]
    assert status["max_connections"] == 5

    made = await book(demo, at(14))
    google_busy(network, "dentist", at(10), at(11))
    network.icloud.put("home", "gym.ics", ics(at(16), at(17)))
    await sync_each(database, providers, demo, apple["id"], google["id"])
    assert f"{made}.ics" in network.icloud.events("home")
    assert google_appointments(network) == set()
    free = await free_times(database, demo)
    assert at(10) not in free and at(9, 30) not in free  # Google's event
    assert at(15) not in free  # Apple's own event, with a two-hour visit
    assert at(8) in free

    # Appointments now go to Google: Apple stops taking them, and keeps blocking times.
    response = await demo.http.put(
        f"calendar/connections/{google['id']}/calendars",
        json={"write_calendar_id": GMAIL, "busy_calendar_ids": []},
    )
    assert response.status_code == 200, response.text
    by_id = {c["id"]: c for c in response.json()["connections"]}
    assert by_id[apple["id"]]["write_calendar_id"] is None
    assert by_id[apple["id"]]["busy_calendar_ids"] == [HOME]
    assert by_id[google["id"]]["write_calendar_name"] == "Owner"
    # Google waits until Apple has taken its event out, so it is never in both.
    await sync_each(database, providers, demo, google["id"])
    assert google_appointments(network) == set()
    await owner.execute(  # as if every queued sync had run
        text("UPDATE outbox_events SET status = 'done' WHERE kind = 'calendar_sync'")
    )
    await owner.commit()
    await sync_each(database, providers, demo, apple["id"])
    assert f"{made}.ics" not in network.icloud.events("home")
    async with database.tenant_session(UUID(demo.id)) as session:
        again = await session.scalar(
            select(func.count()).where(
                OutboxEvent.kind == "calendar_sync", OutboxEvent.status == "pending"
            )
        )
    assert again == 2  # Apple's sync queued another round, Google's included
    await sync_each(database, providers, demo, google["id"])
    assert google_appointments(network) == {"vea" + UUID(made).hex}
    # Google's own appointment event isn't counted as busy; Apple's gym still is.
    async with database.tenant_session(UUID(demo.id)) as session:
        kept = sorted((await session.execute(select(CalendarBusyTime.starts_at))).scalars())
    assert kept == [at(10), at(16)]
    assert (await appointment(demo, made))["status"] == "confirmed"


async def test_no_account_need_take_appointments(
    demo: Shop,
    database: Database,
    network: Network,
    providers: CalendarProviders,
    owner: AsyncConnection,
) -> None:
    await connect_apple(demo)
    made = await book(demo, at(9))
    await sync(database, providers, demo)
    await owner.execute(  # as if every sync had run
        text("UPDATE outbox_events SET status = 'done' WHERE kind = 'calendar_sync'")
    )
    await owner.commit()
    # Nothing goes here or blocks times now, but its written event must still be taken out:
    # that alone queues a sync.
    response = await demo.http.put(
        await path(demo, "/calendars"), json={"write_calendar_id": None, "busy_calendar_ids": []}
    )
    assert response.status_code == 200, response.text
    assert only(response.json())["write_calendar_id"] is None
    async with database.tenant_session(UUID(demo.id)) as session:
        queued = await session.scalar(
            select(func.count()).where(
                OutboxEvent.kind == "calendar_sync", OutboxEvent.status == "pending"
            )
        )
    assert queued == 1
    await sync(database, providers, demo)
    assert f"{made}.ics" not in network.icloud.events("home")
    refused(await demo.http.post("calendar/sync"), 409, "no_calendar_chosen")
    response = await demo.http.put(
        await path(demo, "/calendars"),
        json={"write_calendar_id": None, "busy_calendar_ids": [HOME]},
    )
    assert response.status_code == 200, response.text
    assert (await demo.http.post("calendar/sync")).status_code == 202  # it still blocks times


async def test_an_account_is_connected_once_and_at_most_five(
    demo: Shop, database: Database, providers: CalendarProviders
) -> None:
    await connect_apple(demo, choose=False)
    response = await demo.http.post(
        "calendar/connections/apple",
        json={"apple_id": APPLE_ID.upper(), "app_password": APP_PASSWORD},
    )
    refused(response, 409, "calendar_already_connected")
    async with database.tenant_session(UUID(demo.id)) as session:
        for n in range(3):
            session.add(
                CalendarConnection(
                    tenant_id=UUID(demo.id),
                    provider="microsoft",
                    account_name=f"owner{n}@outlook.example",
                    credentials=b"sealed",
                )
            )
    assert (await demo.http.post("calendar/connections/practice")).status_code == 201
    refused(await demo.http.post("calendar/connections/practice"), 409, "too_many_calendars")
    async with database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            delete(CalendarConnection).where(CalendarConnection.provider == "microsoft")
        )
    refused(
        await demo.http.post("calendar/connections/practice"), 409, "calendar_already_connected"
    )
    # Two accounts can't both take appointments, even written straight to the database.
    async with database.tenant_session(UUID(demo.id)) as session:
        with pytest.raises(IntegrityError):
            await session.execute(text("UPDATE calendar_connections SET write_calendar_id = 'x'"))


async def test_disconnecting_one_account_leaves_the_others(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    apple = (await connect_apple(demo))["connections"][0]
    google = await connect_google(demo, network)
    google_busy(network, "dentist", at(10), at(11))
    await sync_each(database, providers, demo, apple["id"], google["id"])
    assert (await demo.http.delete(f"calendar/connections/{apple['id']}")).status_code == 204
    left = (await demo.get("calendar/connections"))["connections"]
    assert [c["id"] for c in left] == [google["id"]]
    assert left[0]["write_calendar_id"] is None  # appointments go nowhere until chosen
    assert not network.google.revoked
    async with database.tenant_session(UUID(demo.id)) as session:
        kept = list((await session.execute(select(CalendarBusyTime.starts_at))).scalars())
    assert kept == [at(10)]  # Google's busy times stay
    refused(await demo.http.delete(f"calendar/connections/{apple['id']}"), 404, "no_calendar")


async def test_two_accounts_of_one_business_never_sync_at_once(
    demo: Shop, database: Database, network: Network, providers: CalendarProviders
) -> None:
    apple = (await connect_apple(demo))["connections"][0]
    google = await connect_google(demo, network)
    async with database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            text(
                "UPDATE calendar_connections SET sync_lease_until = now() + interval '1 minute' "
                "WHERE id = :id"
            ),
            {"id": apple["id"]},
        )
    with pytest.raises(calendar_sync.SyncBusy):
        await sync_each(database, providers, demo, google["id"])
