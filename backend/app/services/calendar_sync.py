"""Two-way sync between appointments and the owner's own Apple, Google or Outlook calendars.

A business may connect up to five accounts. Appointments go to one calendar in one of them;
any calendar in any of them can block times. Each account syncs on its own.

- Appointments held or confirmed in the app are written to the calendar the owner chose; a held
  one is marked tentative. Declined and cancelled ones are removed from it. When the owner sends
  appointments to another account, the old one removes the events it wrote, then the new one
  writes them.
- When the owner moves or deletes one of those in their calendar, the app follows: audited as
  coming from the calendar. If the app changed it too since the last sync, the app's version wins.
  A move onto a time another appointment holds is refused, and the calendar is put back.
- The owner's other events block those times from being offered. Only their times are kept.

The provider is called with no transaction open. A lease on the account being synced keeps two
syncs of one business, of any of its accounts, from running at once.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import delete, func, insert, or_, select, text
from sqlalchemy import update as sql_update
from sqlalchemy.exc import IntegrityError

from app.auth.sealed import SealError, SignInState, challenge
from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.calendars import CalendarProviders
from app.integrations.ports import (
    CalendarClient,
    CalendarError,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    EventDraft,
)
from app.models import (
    Appointment,
    BusinessProfile,
    CalendarBusyTime,
    CalendarConnection,
    CalendarEventLink,
    Customer,
)
from app.models.appointments import HOLDING
from app.services import appointments, audit
from app.services.calls import lock_times

log = structlog.get_logger()

LEASE = timedelta(minutes=2)
MAX_WRITES = 60  # events written in one sync; the rest go in the next, queued at once
BEFORE = timedelta(days=1)  # how far back the window starts
MAX_BUSY = 5_000
MAX_BUSY_CALENDARS = 20
MAX_CONNECTIONS = 5
NEVER = datetime(1970, 1, 1, tzinfo=UTC)

Problem = Literal["signed_out", "calendar_gone", "unavailable", "unexpected"]


class SyncBusy(Exception):
    """Another sync of this business is running. Tried again later."""


# ----- Connecting, choosing calendars and disconnecting (the owner, in the app) -----


@dataclass(frozen=True)
class ConnectionsView:
    connections: list[CalendarConnection]
    available: dict[CalendarProvider, bool]


async def status(access: Access, providers: CalendarProviders) -> ConnectionsView:
    found = await access.session.scalars(
        select(CalendarConnection).order_by(CalendarConnection.created_at, CalendarConnection.id)
    )
    return ConnectionsView(list(found), providers.available())


async def connect_apple(
    access: Access, providers: CalendarProviders, username: str, password: str
) -> CalendarConnection:
    """Checks the password by listing the calendars before keeping it."""
    _require(providers, "apple")
    await _room(access, "apple", username)
    client = providers.client("apple", {"username": username, "password": password})
    try:
        found = await client.calendars()
    except CalendarError as error:
        raise _refused(error, "apple") from None
    finally:
        await client.close()
    return await _save(access, providers, client, username, found)


async def connect_mock(access: Access, providers: CalendarProviders) -> CalendarConnection:
    _require(providers, "mock")
    await _room(access, "mock", PRACTICE)
    client = providers.client("mock", {"account": f"mock-{uuid4()}"})
    return await _save(access, providers, client, PRACTICE, await client.calendars())


def start_sign_in(
    access: Access, providers: CalendarProviders, provider: str, redirect_uri: str
) -> tuple[str, str]:
    """The provider's sign-in page, and the nonce the browser must bring back in a cookie."""
    _require(providers, provider)
    if provider not in ("google", "microsoft") or access.user_id is None:
        raise AppError(422, "not_a_sign_in", "That calendar connects with a password instead.")
    assert providers.sealer  # noqa: S101 - checked by _require
    state = SignInState.new(provider, access.tenant_id, access.user_id)
    verifier = providers.sealer.verifier(state.nonce)
    url = providers.sign_in_url(
        provider, redirect_uri, providers.sealer.sign_state(state), challenge(verifier)
    )
    return url, state.nonce


def read_sign_in(providers: CalendarProviders, state: str, nonce: str | None) -> SignInState:
    """The state Google or Microsoft sent back, checked against the cookie this browser kept."""
    if providers.sealer is None:
        raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")
    try:
        found = providers.sealer.read_state(state)
    except SealError:
        raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.") from None
    if not nonce or nonce != found.nonce:
        raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")
    return found


async def finish_sign_in(
    access: Access,
    providers: CalendarProviders,
    state: SignInState,
    code: str,
    redirect_uri: str,
) -> CalendarConnection:
    if state.user_id != access.user_id or state.tenant_id != access.tenant_id:
        raise AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")
    _require(providers, state.provider)
    await _room(access, state.provider, None)
    assert providers.sealer  # noqa: S101 - checked by _require
    verifier = providers.sealer.verifier(state.nonce)
    try:
        client = await providers.finish_sign_in(state.provider, code, verifier, redirect_uri)
    except CalendarError as error:
        raise _refused(error, state.provider) from None
    try:
        found = await client.calendars()
    except CalendarError as error:
        raise _refused(error, state.provider) from None
    finally:
        await client.close()
    return await _save(access, providers, client, client.account, found)


async def calendars(
    access: Access, providers: CalendarProviders, connection_id: UUID
) -> list[CalendarInfo]:
    """One connected account's calendars, asked of the provider now."""
    connection, client = await _client(access, providers, connection_id)
    try:
        return await client.calendars()
    except CalendarError as error:
        raise _refused(error, connection.provider) from None
    finally:
        _keep_credentials(access, providers, connection, client)
        await client.close()


async def choose(
    access: Access,
    providers: CalendarProviders,
    connection_id: UUID,
    write_calendar_id: str | None,
    busy_calendar_ids: Sequence[str],
) -> CalendarConnection:
    """For one account: whether appointments go to one of its calendars, and which of its
    calendars block times. Choosing a calendar here stops appointments going to any other
    account. Only ids the provider lists are accepted, so a request can't point the sync
    anywhere else."""
    found = {c.id: c for c in await calendars(access, providers, connection_id)}
    chosen = found.get(write_calendar_id) if write_calendar_id is not None else None
    if write_calendar_id is not None and (chosen is None or not chosen.writable):
        raise AppError(422, "calendar_not_writable", "Choose a calendar you can add events to.")
    busy = list(dict.fromkeys([*([chosen.id] if chosen else []), *busy_calendar_ids]))
    if any(b not in found for b in busy) or len(busy) > MAX_BUSY_CALENDARS:
        raise AppError(422, "unknown_calendar", "Choose calendars from the list.")
    every = await _all_locked(access)
    connection = _one(every, connection_id)
    if chosen:
        for other in every:
            if other.id != connection.id and other.write_calendar_id is not None:
                other.write_calendar_id = other.write_calendar_name = None
        await access.session.flush()  # at most one account takes appointments
    connection.write_calendar_id = chosen.id if chosen else None
    connection.write_calendar_name = chosen.name if chosen else None
    connection.busy_calendar_ids = busy
    connection.problem = connection.problem_at = None
    audit.record(
        access,
        "calendar.choose",
        target=connection.id,
        changes={"busy": len(busy), "appointments": chosen is not None},
    )
    await appointments.request_calendar_sync(access)
    return connection


async def sync_now(access: Access) -> None:
    every = await _all_locked(access)
    if not every:
        raise AppError(404, "no_calendar", "No calendar is connected.")
    ready = [c for c in every if c.write_calendar_id or c.busy_calendar_ids]
    if not ready:
        raise AppError(409, "no_calendar_chosen", "Choose a calendar first.")
    if all(c.problem == "signed_out" for c in ready):
        raise AppError(409, "calendar_signed_out", "Connect the calendar again first.")
    await appointments.request_calendar_sync(access)


async def disconnect(access: Access, providers: CalendarProviders, connection_id: UUID) -> None:
    """Forgets one account and the busy times copied from it. Events already written to its
    calendar stay there. A Google sign-in is also revoked at Google, if it can be reached."""
    connection = _one(await _all_locked(access), connection_id)
    if connection.provider == "google" and providers.sealer:
        try:
            stored = providers.sealer.open(connection.credentials, access.tenant_id, connection.id)
            client = providers.client("google", stored)
            revoke = getattr(client, "revoke", None)
            if revoke:
                await revoke()
            await client.close()
        except (SealError, CalendarError, KeyError):
            pass
    await access.session.delete(connection)
    audit.record(
        access,
        "calendar.disconnect",
        target=connection.id,
        changes={"provider": connection.provider},
    )


def _require(providers: CalendarProviders, provider: str) -> None:
    if not providers.available().get(provider):  # type: ignore[call-overload]
        raise AppError(409, "calendar_not_set_up", "That calendar isn't set up on this site yet.")


PRACTICE = "Practice calendar"


def _already() -> AppError:
    return AppError(409, "calendar_already_connected", "That account is already connected.")


async def _room(
    access: Access, provider: str, account_name: str | None, *, hold: bool = False
) -> None:
    """Room for one more account, and not one already connected (when its name is known).
    Checked before asking the provider, without holding anything, then again when saving,
    holding the business's accounts so two connects can't both fit."""
    every = (
        await _all_locked(access)
        if hold
        else list(await access.session.scalars(select(CalendarConnection)))
    )
    if len(every) >= MAX_CONNECTIONS:
        raise AppError(
            409,
            "too_many_calendars",
            f"Up to {MAX_CONNECTIONS} calendar accounts can be connected.",
        )
    if account_name is not None and any(
        c.provider == provider and c.account_name.casefold() == account_name.casefold()
        for c in every
    ):
        raise _already()


async def _save(
    access: Access,
    providers: CalendarProviders,
    client: CalendarClient,
    account_name: str,
    found: list[CalendarInfo],
) -> CalendarConnection:
    assert providers.sealer  # noqa: S101 - checked by _require
    connection_id = uuid4()
    await _room(access, client.provider, account_name, hold=True)
    writable = [c for c in found if c.writable]
    only = writable[0] if len(writable) == 1 else None  # more than one: the owner chooses
    taken = await access.session.scalar(
        select(CalendarConnection.id).where(CalendarConnection.write_calendar_id.is_not(None))
    )
    chosen = None if taken else only  # appointments already go to another account
    connection = CalendarConnection(
        id=connection_id,
        tenant_id=access.tenant_id,
        provider=client.provider,
        account_name=account_name[:320],
        credentials=providers.sealer.seal(client.credentials(), access.tenant_id, connection_id),
        write_calendar_id=chosen.id if chosen else None,
        write_calendar_name=chosen.name if chosen else None,
        busy_calendar_ids=[only.id] if only else [],
        connected_by=access.user_id,
    )
    access.session.add(connection)
    try:
        await access.session.flush()
    except IntegrityError:
        raise _already() from None
    audit.record(
        access, "calendar.connect", target=connection_id, changes={"provider": client.provider}
    )
    if only:
        await appointments.request_calendar_sync(access)
    return connection


def _refused(error: CalendarError, provider: str) -> AppError:
    if error.failure == "signed_out":
        if provider == "apple":
            return AppError(
                422,
                "calendar_password_refused",
                "Apple didn't accept that Apple ID and app-specific password.",
            )
        return AppError(422, "calendar_signed_out", "The calendar refused the sign-in. Try again.")
    if error.failure == "unavailable":
        return AppError(503, "calendar_unavailable", "The calendar couldn't be reached. Try again.")
    return AppError(502, "calendar_failed", "The calendar answered unexpectedly. Try again.")


async def _all_locked(access: Access) -> list[CalendarConnection]:
    """The business's accounts, held until the request ends, oldest first."""
    found = await access.session.scalars(
        select(CalendarConnection)
        .order_by(CalendarConnection.created_at, CalendarConnection.id)
        .with_for_update()
    )
    return list(found)


def _one(every: list[CalendarConnection], connection_id: UUID) -> CalendarConnection:
    for connection in every:
        if connection.id == connection_id:
            return connection
    raise AppError(404, "no_calendar", "That calendar isn't connected.")


async def _client(
    access: Access, providers: CalendarProviders, connection_id: UUID
) -> tuple[CalendarConnection, CalendarClient]:
    connection = _one(await _all_locked(access), connection_id)
    if providers.sealer is None:
        raise AppError(409, "calendar_not_set_up", "That calendar isn't set up on this site yet.")
    try:
        stored = providers.sealer.open(connection.credentials, access.tenant_id, connection.id)
        return connection, providers.client(connection.provider, stored)
    except (SealError, CalendarError):
        raise AppError(409, "calendar_signed_out", "Connect the calendar again.") from None


def _keep_credentials(
    access: Access,
    providers: CalendarProviders,
    connection: CalendarConnection,
    client: CalendarClient,
) -> None:
    if providers.sealer:
        connection.credentials = providers.sealer.seal(
            client.credentials(), access.tenant_id, connection.id
        )


def _problem(error: CalendarError) -> Problem:
    return {
        "signed_out": "signed_out",
        "gone": "calendar_gone",
        "unavailable": "unavailable",
        "conflict": "unexpected",
        "unexpected": "unexpected",
    }[error.failure]  # type: ignore[return-value]


# ----- The background job -----


@dataclass(frozen=True)
class _Appointment:
    id: UUID
    title: str
    notes: str | None
    status: str
    starts_at: datetime
    ends_at: datetime
    updated_at: datetime
    customer_name: str | None


@dataclass(frozen=True)
class _Link:
    appointment_id: UUID
    calendar_id: str
    event_id: str
    etag: str | None
    starts_at: datetime
    ends_at: datetime
    pushed_version: datetime


@dataclass
class _Plan:
    """What the provider calls found, for the database to record afterwards."""

    links: dict[UUID, CalendarEvent | None]  # appointment -> its event now; None: link removed
    pushed: dict[UUID, tuple[datetime, str]]  # appointment -> version written, calendar id
    moves: dict[UUID, tuple[datetime, datetime]]
    cancels: set[UUID]
    busy: list[tuple[datetime, datetime]]
    seen: dict[UUID, datetime]  # each appointment's version when read, before the provider calls
    more: bool = False  # stopped at MAX_WRITES
    handed_over: bool = False  # removed events another account now takes
    write_id: str | None = None  # where this sync wrote


async def sync(
    database: Database,
    providers: CalendarProviders,
    tenant_id: UUID,
    connection_id: UUID,
    now: datetime | None = None,
) -> None:
    """One sync of one of a business's calendar accounts. Raises to be tried again only when
    the provider couldn't be reached or another sync of the business is running; a refused
    sign-in is noted and kept."""
    now = now or datetime.now(UTC)
    if providers.sealer is None:
        raise LookupError("calendar sync is not set up in this worker")
    async with database.tenant_session(tenant_id) as session:
        every = list(
            await session.scalars(
                select(CalendarConnection).order_by(CalendarConnection.id).with_for_update()
            )
        )
        connection = next((c for c in every if c.id == connection_id), None)
        if connection is None or connection.problem == "signed_out":
            return
        if any(c.sync_lease_until and c.sync_lease_until > now for c in every):
            raise SyncBusy
        write_id = connection.write_calendar_id
        busy_ids = list(
            dict.fromkeys([*([write_id] if write_id else []), *connection.busy_calendar_ids])
        )
        linked = await session.scalars(
            select(CalendarEventLink.appointment_id).where(
                CalendarEventLink.connection_id == connection_id
            )
        )
        if not busy_ids and linked.first() is None:
            return
        connection.sync_lease_until = now + LEASE
        profile = (await session.scalars(select(BusinessProfile))).one()
        zone = ZoneInfo(profile.timezone)
        window = (now - BEFORE, now + timedelta(days=profile.booking_days_ahead + 1))
        provider = connection.provider
        try:
            stored = providers.sealer.open(connection.credentials, tenant_id, connection.id)
        except SealError:
            stored = None
        elsewhere = set(
            await session.scalars(
                select(CalendarEventLink.appointment_id).where(
                    CalendarEventLink.connection_id != connection_id
                )
            )
        )
        links = {
            link.appointment_id: _Link(
                link.appointment_id,
                link.calendar_id,
                link.event_id,
                link.etag,
                link.starts_at,
                link.ends_at,
                link.pushed_version,
            )
            for link in await session.scalars(
                select(CalendarEventLink).where(CalendarEventLink.connection_id == connection_id)
            )
        }
        rows = await session.execute(
            select(Appointment, Customer.display_name)
            .outerjoin(Customer, Customer.id == Appointment.customer_id)
            .where(
                or_(
                    Appointment.id.in_(links.keys()),
                    (Appointment.status.in_(HOLDING))
                    & (Appointment.ends_at > window[0])
                    & (Appointment.starts_at < window[1]),
                )
            )
        )
        found = {
            a.id: _Appointment(
                a.id, a.title, a.notes, a.status, a.starts_at, a.ends_at, a.updated_at, name
            )
            for a, name in rows.all()
        }
    if stored is None:  # sealed with another key: the owner must connect again
        await _finish(database, tenant_id, connection_id, None, None, CalendarError("signed_out"))
        return

    client = providers.client(provider, stored)
    try:
        plan = await _exchange(client, write_id, busy_ids, window, zone, found, links, elsewhere)
    except CalendarError as error:
        await _finish(database, tenant_id, connection_id, client, providers, error)
        await client.close()
        if error.failure == "unavailable":
            raise
        return
    except BaseException:
        await _finish(database, tenant_id, connection_id, None, None, None, release_only=True)
        await client.close()
        raise
    await client.close()
    try:
        await _record(database, providers, tenant_id, connection_id, client, plan, window)
    except BaseException:
        await _finish(database, tenant_id, connection_id, None, None, None, release_only=True)
        raise


async def _exchange(
    client: CalendarClient,
    write_id: str | None,
    busy_ids: list[str],
    window: tuple[datetime, datetime],
    zone: ZoneInfo,
    found: dict[UUID, _Appointment],
    links: dict[UUID, _Link],
    elsewhere: set[UUID],
) -> _Plan:
    """`write_id` None: appointments don't go to this account (any more). `elsewhere`: written
    to another account, which keeps them until its own sync removes them."""
    events: dict[str, list[CalendarEvent]] = {}
    for calendar_id in busy_ids:
        try:
            events[calendar_id] = await client.events(calendar_id, window[0], window[1], zone)
        except CalendarError as error:
            if error.failure != "gone" or calendar_id == write_id:
                raise
            events[calendar_id] = []  # a busy calendar the owner deleted since
    ours = {e.id: e for e in events.get(write_id, [])} if write_id else {}
    plan = _Plan({}, {}, {}, set(), [], {a.id: a.updated_at for a in found.values()})
    plan.write_id = write_id

    for appointment_id, link in links.items():
        if len(plan.pushed) >= MAX_WRITES:
            plan.more = True
            break
        appointment = found.get(appointment_id)
        if write_id is None:  # appointments go to another account now: it writes them next
            await client.delete(link.calendar_id, link.event_id)
            plan.links[appointment_id] = None
            plan.handed_over = True
            continue
        if appointment is None or appointment.status not in HOLDING:
            await client.delete(link.calendar_id, link.event_id)
            plan.links[appointment_id] = None
            continue
        if link.calendar_id != write_id:  # the owner chose another calendar since
            await client.delete(link.calendar_id, link.event_id)
            plan.links[appointment_id] = await client.create(write_id, _draft(appointment))
            plan.pushed[appointment_id] = (appointment.updated_at, write_id)
            continue
        changed_here = appointment.updated_at > link.pushed_version
        in_window = appointment.ends_at > window[0] and appointment.starts_at < window[1]
        remote = ours.get(link.event_id)
        if remote is None and in_window:
            remote = await client.get(write_id, link.event_id, zone)
        if remote is None and not in_window:
            remote = CalendarEvent(link.event_id, link.starts_at, link.ends_at, True, link.etag)
        if changed_here:  # the app's version wins
            plan.links[appointment_id] = await _write(client, write_id, appointment, link, remote)
            plan.pushed[appointment_id] = (appointment.updated_at, write_id)
        elif remote is None:
            plan.cancels.add(appointment_id)
            plan.links[appointment_id] = None
        elif (remote.starts_at, remote.ends_at) != (link.starts_at, link.ends_at):
            plan.moves[appointment_id] = (remote.starts_at, remote.ends_at)
            plan.links[appointment_id] = remote

    new = [
        a
        for a in found.values()
        if write_id
        and a.id not in links
        and a.id not in elsewhere
        and a.status in HOLDING
        and a.ends_at > window[0]
    ]
    for appointment in new:
        assert write_id  # noqa: S101 - only listed when there is one
        if len(plan.pushed) >= MAX_WRITES:
            plan.more = True
            break
        plan.links[appointment.id] = await client.create(write_id, _draft(appointment))
        plan.pushed[appointment.id] = (appointment.updated_at, write_id)

    # Events this account holds for appointments are not the owner's own busy times. (Those
    # written just now were made after the events were listed.)
    written = {(link.calendar_id, link.event_id) for link in links.values()}
    for calendar_id, listed in events.items():
        for event in listed:
            if not event.busy or (calendar_id, event.id) in written:
                continue
            starts, ends = max(event.starts_at, window[0]), min(event.ends_at, window[1])
            if ends > starts and len(plan.busy) < MAX_BUSY:
                plan.busy.append((starts, ends))
    return plan


async def _write(
    client: CalendarClient,
    write_id: str,
    appointment: _Appointment,
    link: _Link,
    remote: CalendarEvent | None,
) -> CalendarEvent:
    draft = _draft(appointment)
    if remote is None:  # deleted there, but changed here since: put it back
        return await client.create(write_id, draft)
    try:
        return await client.update(write_id, link.event_id, draft, remote.etag or link.etag)
    except CalendarError as error:
        if error.failure == "conflict":  # edited there since it was read: the app wins
            return await client.update(write_id, link.event_id, draft, None)
        if error.failure == "gone":
            return await client.create(write_id, draft)
        raise


def _draft(appointment: _Appointment) -> EventDraft:
    pending = appointment.status == "pending"
    title = appointment.title + (
        f" - {appointment.customer_name}" if appointment.customer_name else ""
    )
    lines = [
        "Held by your assistant, waiting for your approval in the app."
        if pending
        else "Confirmed in your assistant app.",
        "Moving or deleting this event changes the appointment in the app.",
    ]
    if appointment.notes:
        lines.append("")
        lines.append(appointment.notes)
    return EventDraft(
        key=appointment.id,
        title=("Pending: " if pending else "") + title[:200],
        description="\n".join(lines),
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        tentative=pending,
    )


async def _record(
    database: Database,
    providers: CalendarProviders,
    tenant_id: UUID,
    connection_id: UUID,
    client: CalendarClient,
    plan: _Plan,
    window: tuple[datetime, datetime],
) -> None:
    async with database.tenant_session(tenant_id) as session:
        access = Access(session, tenant_id, None, None, "caller")
        await lock_times(session, tenant_id)
        connection = await session.scalar(
            select(CalendarConnection)
            .where(CalendarConnection.id == connection_id)
            .with_for_update()
        )
        if connection is None:  # disconnected while this ran
            return
        # Changed in the app while the calendar was being asked: the app's version wins, so the
        # calendar's change isn't applied and the event is written again next time.
        versions = {
            row[0]: row[1]
            for row in await session.execute(
                select(Appointment.id, Appointment.updated_at).where(
                    Appointment.id.in_(plan.moves.keys() | plan.cancels)
                )
            )
        }
        stale = {a for a in plan.moves.keys() | plan.cancels if versions.get(a) != plan.seen.get(a)}
        refused_moves = set(stale)
        for appointment_id, (starts, ends) in plan.moves.items():
            if appointment_id in stale:
                continue
            if not await appointments.move_from_calendar(access, appointment_id, starts, ends):
                refused_moves.add(appointment_id)
        for appointment_id in plan.cancels - stale:
            await appointments.cancel_from_calendar(access, appointment_id)
        for appointment_id in plan.cancels & stale:  # keep the link: written again next time
            plan.links.pop(appointment_id, None)
            await session.execute(
                sql_update(CalendarEventLink)
                .where(CalendarEventLink.appointment_id == appointment_id)
                .values(pushed_version=NEVER)
            )
        if refused_moves:
            audit.record(
                access,
                "calendar.move_refused",
                target=connection_id,
                changes={"appointments": len(refused_moves)},
                actor_type="system",
            )
        await session.flush()

        for appointment_id, event in plan.links.items():
            await session.execute(
                delete(CalendarEventLink).where(
                    CalendarEventLink.appointment_id == appointment_id,
                    CalendarEventLink.connection_id == connection_id,
                )
            )
            if event is None:
                continue
            if appointment_id in refused_moves:
                version = NEVER  # written again next time, putting the calendar back
            elif appointment_id in plan.pushed:
                version = plan.pushed[appointment_id][0]
            else:  # moved here from the calendar just now
                version = (
                    await session.scalar(
                        select(Appointment.updated_at).where(Appointment.id == appointment_id)
                    )
                    or NEVER
                )
            await session.execute(
                insert(CalendarEventLink).values(
                    tenant_id=tenant_id,
                    appointment_id=appointment_id,
                    connection_id=connection_id,
                    calendar_id=plan.write_id or "",
                    event_id=event.id,
                    etag=event.etag,
                    starts_at=event.starts_at,
                    ends_at=event.ends_at,
                    pushed_version=version,
                )
            )

        await session.execute(
            delete(CalendarBusyTime).where(CalendarBusyTime.connection_id == connection_id)
        )
        if plan.busy:
            await session.execute(
                insert(CalendarBusyTime),
                [
                    {
                        "tenant_id": tenant_id,
                        "connection_id": connection_id,
                        "starts_at": starts,
                        "ends_at": ends,
                    }
                    for starts, ends in plan.busy
                ],
            )
        assert providers.sealer  # noqa: S101 - checked before the sync started
        connection.credentials = providers.sealer.seal(
            client.credentials(), tenant_id, connection_id
        )
        connection.last_synced_at = func.now()
        connection.problem = connection.problem_at = None
        connection.sync_lease_until = None
        if refused_moves or plan.more or plan.handed_over:
            await session.execute(text("SELECT request_calendar_sync()"))
    log.info(
        "calendar_synced",
        written=len(plan.pushed),
        moved=len(plan.moves),
        cancelled=len(plan.cancels),
        busy=len(plan.busy),
    )


async def _finish(
    database: Database,
    tenant_id: UUID,
    connection_id: UUID,
    client: CalendarClient | None,
    providers: CalendarProviders | None,
    error: CalendarError | None,
    *,
    release_only: bool = False,
) -> None:
    async with database.tenant_session(tenant_id) as session:
        connection = await session.scalar(
            select(CalendarConnection)
            .where(CalendarConnection.id == connection_id)
            .with_for_update()
        )
        if connection is None:
            return
        connection.sync_lease_until = None
        if release_only or error is None:
            return
        connection.problem = _problem(error)
        connection.problem_at = func.now()
        if client and providers and providers.sealer and error.failure != "signed_out":
            connection.credentials = providers.sealer.seal(
                client.credentials(), tenant_id, connection_id
            )
    log.warning("calendar_sync_failed", failure=error.failure)
