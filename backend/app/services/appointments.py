"""Appointments and the free times they leave.

Free times come only from stored records: opening hours, closures, the service's length, the
buffer, the appointments already held, and busy times copied from the owner's own calendar.
The database's exclusion constraint is what stops two held or confirmed appointments from
overlapping; the free-time check before it only avoids offering times known to be taken.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    Appointment,
    BusinessClosure,
    BusinessHours,
    BusinessProfile,
    CalendarBusyTime,
    Customer,
    Service,
)
from app.models.appointments import HOLDING
from app.services import audit, customer_emails
from app.services.automation_events import finish_key, happened
from app.services.calls import lock_times
from app.services.customers import changeable
from app.services.integration_events import tell_zapier

STEP = timedelta(minutes=30)  # free times start on the hour and half hour
NOTICE = timedelta(hours=1)  # nothing is offered sooner than this
LIMIT = 500
EXCLUSION_VIOLATION = "23P01"

Decision = Literal["approved", "declined"]


@dataclass(frozen=True)
class Calendar:
    zone: ZoneInfo
    buffer: timedelta
    days_ahead: int
    hours: Sequence[BusinessHours]
    closures: Sequence[BusinessClosure]

    def periods(self, day: date) -> list[tuple[datetime, datetime]]:
        """The day's opening periods, as moments. One may end after midnight."""
        if any(c.starts_on <= day <= c.ends_on for c in self.closures):
            return []
        found = []
        for period in self.hours:
            if period.weekday != day.weekday():
                continue
            opens = datetime.combine(day, period.opens_at, tzinfo=self.zone)
            closes = datetime.combine(day, period.closes_at, tzinfo=self.zone)
            if period.closes_at <= period.opens_at:
                closes = datetime.combine(day + timedelta(days=1), period.closes_at, self.zone)
            found.append((opens.astimezone(UTC), closes.astimezone(UTC)))
        return sorted(found)


async def calendar(access: Access) -> Calendar:
    profile = (await access.session.scalars(select(BusinessProfile))).one()
    return Calendar(
        ZoneInfo(profile.timezone),
        timedelta(minutes=profile.buffer_minutes),
        profile.booking_days_ahead,
        (await access.session.scalars(select(BusinessHours))).all(),
        (await access.session.scalars(select(BusinessClosure))).all(),
    )


async def free_times(
    access: Access, length: timedelta, first_day: date, days: int, now: datetime
) -> list[datetime]:
    """Start times on `days` local days from `first_day`, within the booking window."""
    cal = await calendar(access)
    today = now.astimezone(cal.zone).date()
    first_day = max(first_day, today)
    last_day = min(first_day + timedelta(days=days - 1), today + timedelta(days=cal.days_ahead))
    if last_day < first_day:
        return []
    window = (
        datetime.combine(first_day, datetime.min.time(), cal.zone),
        datetime.combine(last_day + timedelta(days=2), datetime.min.time(), cal.zone),
    )
    busy = (
        await access.session.execute(
            select(Appointment.starts_at, Appointment.held_until).where(
                Appointment.status.in_(HOLDING),
                Appointment.starts_at < window[1],
                Appointment.held_until > window[0],
            )
        )
    ).all()
    # The owner's own events, with the same buffer after them as after an appointment.
    owners = (
        await access.session.execute(
            select(CalendarBusyTime.starts_at, CalendarBusyTime.ends_at + cal.buffer).where(
                CalendarBusyTime.starts_at < window[1], CalendarBusyTime.ends_at > window[0]
            )
        )
    ).all()
    busy = [*busy, *owners]
    earliest = now + NOTICE
    found: list[datetime] = []
    day = first_day
    while day <= last_day:
        for opens, closes in cal.periods(day):
            start = opens
            while start + length <= closes:
                held = start + length + cal.buffer
                if start >= earliest and not any(s < held and start < h for s, h in busy):
                    found.append(start)
                start += STEP
        day += timedelta(days=1)
    return found


async def is_free(access: Access, start: datetime, length: timedelta, now: datetime) -> bool:
    """One of the times `free_times` offers. The day before counts: its hours may run late."""
    zone = (await calendar(access)).zone
    day = start.astimezone(zone).date() - timedelta(days=1)
    return start in await free_times(access, length, day, 2, now)


async def book(
    access: Access,
    *,
    title: str,
    starts_at: datetime,
    length: timedelta,
    status: Literal["pending", "confirmed"],
    source: Literal["assistant", "manual"],
    notes: str | None = None,
    customer_id: UUID | None = None,
    service_id: UUID | None = None,
    call_id: UUID | None = None,
) -> Appointment:
    await lock_times(access.session, access.tenant_id)
    if customer_id is not None and source == "manual":
        await changeable(access, customer_id)
    buffer = (await calendar(access)).buffer
    appointment = Appointment(
        tenant_id=access.tenant_id,
        title=title,
        notes=notes,
        customer_id=customer_id,
        service_id=service_id,
        call_id=call_id,
        starts_at=starts_at,
        ends_at=starts_at + length,
        held_until=starts_at + length + buffer,
        status=status,
        source=source,
        created_by=access.user_id,
    )
    async with _refused_if_taken(access):
        access.session.add(appointment)
    audit.record(
        access,
        "appointment.create",
        target=appointment.id,
        changes={"status": status},
        actor_type="user" if access.user_id else "assistant",
    )
    if status == "confirmed":
        await customer_emails.appointment_event(access, appointment, "confirmed")
        await tell_zapier(access.session, access.tenant_id, "appointment_confirmed", appointment.id)
        await _will_finish(access, appointment)
    await request_calendar_sync(access)
    return appointment


async def _will_finish(access: Access, appointment: Appointment) -> None:
    """For automations that follow up: noted ahead, for its end. If it is moved or cancelled
    before then, that run finds it so and does nothing."""
    if appointment.status == "confirmed" and appointment.ends_at > datetime.now(UTC):
        await happened(
            access.session,
            access.tenant_id,
            "appointment_finished",
            appointment.id,
            key=finish_key(appointment.id, appointment.ends_at),
            at=appointment.ends_at,
        )


async def request_calendar_sync(access: Access) -> None:
    """Soon after any change, if the business has a calendar connected. Queues nothing if not."""
    await access.session.execute(text("SELECT request_calendar_sync()"))


@asynccontextmanager
async def _refused_if_taken(access: Access) -> AsyncIterator[None]:
    """A savepoint, so a refused time leaves the rest of the transaction usable."""
    savepoint = await access.session.begin_nested()
    try:
        yield
        await access.session.flush()
    except IntegrityError as refused:
        await savepoint.rollback()
        if getattr(refused.orig, "sqlstate", None) == EXCLUSION_VIOLATION:
            raise AppError(409, "time_taken", "That time overlaps another appointment.") from None
        raise
    except BaseException:
        await savepoint.rollback()
        raise
    await savepoint.commit()


@dataclass(frozen=True)
class AppointmentRow:
    appointment: Appointment
    customer_name: str | None
    service_name: str | None


def _query() -> Any:
    return (
        select(Appointment, Customer.display_name, Service.name)
        .outerjoin(Customer, Customer.id == Appointment.customer_id)
        .outerjoin(Service, Service.id == Appointment.service_id)
    )


async def list_appointments(
    access: Access,
    *,
    starts_from: datetime | None = None,
    starts_before: datetime | None = None,
    status: str | None = None,
    customer_id: UUID | None = None,
) -> list[AppointmentRow]:
    query = _query()
    if starts_from is not None:
        query = query.where(Appointment.starts_at >= starts_from)
    if starts_before is not None:
        query = query.where(Appointment.starts_at < starts_before)
    if status is not None:
        query = query.where(Appointment.status == status)
    if customer_id is not None:
        query = query.where(Appointment.customer_id == customer_id)
    rows = await access.session.execute(
        query.order_by(Appointment.starts_at, Appointment.id).limit(LIMIT)
    )
    return [AppointmentRow(*row) for row in rows.all()]


async def get_appointment(access: Access, appointment_id: UUID) -> AppointmentRow:
    row = (await access.session.execute(_query().where(Appointment.id == appointment_id))).first()
    if row is None:
        raise AppError(404, "not_found", "There is no such appointment.")
    return AppointmentRow(*row)


async def _locked(access: Access, appointment_id: UUID) -> Appointment:
    await lock_times(access.session, access.tenant_id)
    found = await access.session.scalar(
        select(Appointment).where(Appointment.id == appointment_id).with_for_update()
    )
    if found is None:
        raise AppError(404, "not_found", "There is no such appointment.")
    return found


async def decide(access: Access, appointment_id: UUID, decision: Decision) -> None:
    appointment = await _locked(access, appointment_id)
    if appointment.status != "pending":
        raise AppError(409, "already_decided", "This appointment has already been decided.")
    appointment.status = "confirmed" if decision == "approved" else "declined"
    appointment.decided_by = access.user_id
    appointment.decided_at = func.now()
    audit.record(
        access, "appointment.decide", target=appointment_id, changes={"decision": decision}
    )
    await customer_emails.appointment_event(
        access, appointment, "confirmed" if decision == "approved" else "declined"
    )
    if decision == "approved":
        await tell_zapier(access.session, access.tenant_id, "appointment_confirmed", appointment_id)
    await _will_finish(access, appointment)
    await request_calendar_sync(access)


async def cancel(access: Access, appointment_id: UUID) -> None:
    appointment = await _locked(access, appointment_id)
    if appointment.status not in HOLDING:
        raise AppError(409, "not_active", "This appointment was already declined or cancelled.")
    was_confirmed = appointment.status == "confirmed"
    appointment.status = "cancelled"
    audit.record(access, "appointment.cancel", target=appointment_id)
    if was_confirmed:
        await customer_emails.appointment_event(access, appointment, "cancelled")
    await request_calendar_sync(access)


async def update(access: Access, appointment_id: UUID, changes: dict[str, Any]) -> None:
    """Title, notes, or a new start that keeps the length and buffer."""
    appointment = await _locked(access, appointment_id)
    changes = {k: v for k, v in changes.items() if getattr(appointment, k) != v}
    if not changes:
        return
    if appointment.status not in HOLDING:
        raise AppError(409, "not_active", "This appointment was already declined or cancelled.")
    if "starts_at" in changes:
        length = appointment.ends_at - appointment.starts_at
        buffer = appointment.held_until - appointment.ends_at
        start = changes["starts_at"]
        changes |= {"ends_at": start + length, "held_until": start + length + buffer}
    async with _refused_if_taken(access):
        for name, value in changes.items():
            setattr(appointment, name, value)
    fields = sorted(changes.keys() - {"ends_at", "held_until"})
    audit.record(access, "appointment.update", target=appointment_id, changes={"fields": fields})
    if "starts_at" in changes and appointment.status == "confirmed":
        await customer_emails.appointment_event(access, appointment, "moved")
        await _will_finish(access, appointment)
    await request_calendar_sync(access)


async def move_from_calendar(
    access: Access, appointment_id: UUID, starts_at: datetime, ends_at: datetime
) -> bool:
    """The owner moved the appointment in their own calendar. False, and nothing changed, if the
    new time overlaps another held appointment: the database still allows only one."""
    appointment = await _locked(access, appointment_id)
    if appointment.status not in HOLDING or ends_at <= starts_at:
        return False
    buffer = appointment.held_until - appointment.ends_at
    try:
        async with _refused_if_taken(access):
            appointment.starts_at, appointment.ends_at = starts_at, ends_at
            appointment.held_until = ends_at + buffer
    except AppError as refused:
        if refused.code != "time_taken":
            raise
        await access.session.refresh(appointment)
        return False
    audit.record(
        access,
        "appointment.update",
        target=appointment_id,
        changes={"fields": ["starts_at"], "source": "calendar"},
        actor_type="system",
    )
    await _will_finish(access, appointment)
    return True


async def cancel_from_calendar(access: Access, appointment_id: UUID) -> bool:
    """The owner deleted the appointment from their own calendar."""
    appointment = await _locked(access, appointment_id)
    if appointment.status not in HOLDING:
        return False
    appointment.status = "cancelled"
    audit.record(
        access,
        "appointment.cancel",
        target=appointment_id,
        changes={"source": "calendar"},
        actor_type="system",
    )
    return True


async def settings(access: Access) -> tuple[int, int]:
    profile = (await access.session.scalars(select(BusinessProfile))).one()
    return profile.buffer_minutes, profile.booking_days_ahead


async def save_settings(access: Access, buffer_minutes: int, booking_days_ahead: int) -> None:
    """For appointments held from now on; held ones keep the buffer they were booked with."""
    profile = (await access.session.scalars(select(BusinessProfile).with_for_update())).one()
    before = (profile.buffer_minutes, profile.booking_days_ahead)
    if before == (buffer_minutes, booking_days_ahead):
        return
    profile.buffer_minutes = buffer_minutes
    profile.booking_days_ahead = booking_days_ahead
    profile.version += 1
    audit.record(
        access,
        "business.booking_settings",
        changes={"buffer_minutes": buffer_minutes, "booking_days_ahead": booking_days_ahead},
    )
