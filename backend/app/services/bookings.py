"""The assistant's side of appointments: offering free times and holding one for the owner.

Every answer comes from stored records. A held time is pending until the owner approves it, and
the assistant is told to say so.
"""

from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import Appointment, Call, Service
from app.services import appointments
from app.services.lookups import CHECK, WEEKDAYS

log = structlog.get_logger()

Facts = dict[str, Any]

DAYS = 7  # looked at per request
HOLDS_PER_CALL = 2  # one caller cannot take up the whole diary


async def _service(access: Access, name: str) -> Service | Facts:
    found = (
        await access.session.scalars(select(Service).where(Service.active).order_by(Service.id))
    ).all()
    service = next((s for s in found if s.name.casefold() == name.strip().casefold()), None)
    if service is None:
        return {"note": CHECK, "services_offered": [s.name for s in found]}
    if not service.duration_minutes:
        return {"service": service.name, "note": "Its length is not on record. " + CHECK}
    return service


def _local(moment: datetime, zone: Any) -> str:
    local = moment.astimezone(zone)
    return f"{WEEKDAYS[local.weekday()]} {local:%Y-%m-%d %H:%M}"


async def free_times(access: Access, name: str, from_date: date | None, now: datetime) -> Facts:
    service = await _service(access, name)
    if not isinstance(service, Service):
        return service
    cal = await appointments.calendar(access)
    if not cal.hours:
        return {"service": service.name, "free_times": [], "note": "Opening hours: " + CHECK}
    first = from_date or now.astimezone(cal.zone).date()
    length = timedelta(minutes=service.duration_minutes or 0)
    found = await appointments.free_times(access, length, first, DAYS, now)
    by_day: dict[date, list[datetime]] = {}
    for start in found:
        local = start.astimezone(cal.zone)
        by_day.setdefault(local.date(), []).append(local)
    facts: Facts = {
        "service": service.name,
        "minutes": service.duration_minutes,
        "time_zone": str(cal.zone),
        "free_start_times": [
            {"day": f"{WEEKDAYS[day.weekday()]} {day}", "starts": _ranges(starts)}
            for day, starts in by_day.items()
        ],
    }
    if by_day:
        facts["note"] = (
            "A range means any start on the hour or half hour from its first time to its last."
        )
    else:
        last = first + timedelta(days=DAYS - 1)
        facts["note"] = (
            f"No free times from {first} to {last}. Offer to look at later dates, up to "
            f"{cal.days_ahead} days ahead, or to take a message."
        )
    return facts


def _ranges(starts: list[datetime]) -> list[str]:
    """Runs of starts every STEP, as "08:00 to 09:30"; a lone one as "12:00"."""
    runs: list[list[datetime]] = []
    for start in starts:
        if runs and start - runs[-1][-1] == appointments.STEP:
            runs[-1].append(start)
        else:
            runs.append([start])
    return [
        f"{run[0]:%H:%M}" if len(run) == 1 else f"{run[0]:%H:%M} to {run[-1]:%H:%M}" for run in runs
    ]


async def hold(
    access: Access,
    name: str,
    start: str,
    notes: str | None,
    *,
    phone: bool,
    conversation_id: UUID | None,
    now: datetime,
) -> Facts:
    service = await _service(access, name)
    if not isinstance(service, Service):
        return {"held": False} | service
    cal = await appointments.calendar(access)
    when = start.split(" ", 1)[1] if start[0].isalpha() else start  # without its weekday
    try:
        local = datetime.strptime(when, "%Y-%m-%d %H:%M")
    except ValueError:
        return {"held": False, "note": "Give the start as YYYY-MM-DD HH:MM."}
    starts_at = local.replace(tzinfo=cal.zone)
    length = timedelta(minutes=service.duration_minutes or 0)
    if not await appointments.is_free(access, starts_at, length, now):
        return {
            "held": False,
            "note": "That time is not free. Use find_free_times and offer only its times.",
        }
    if not phone:
        return {
            "held": False,
            "test_only": "This is a test conversation in the dashboard, so nothing was held. "
            "On a phone call the time would now be held for the owner to approve. Tell the "
            "customer the time is free and what would happen on a call.",
        }
    call = await access.session.scalar(select(Call).where(Call.conversation_id == conversation_id))
    if call is None:
        return {"held": False, "note": CHECK}
    held = await access.session.scalar(
        select(func.count()).where(
            Appointment.call_id == call.id, Appointment.status.in_(("pending", "confirmed"))
        )
    )
    if (held or 0) >= HOLDS_PER_CALL:
        return {
            "held": False,
            "note": f"This call already holds {HOLDS_PER_CALL} times, the most one call may. "
            "Offer to take a message for the owner.",
        }
    try:
        await appointments.book(
            access,
            title=service.name,
            starts_at=starts_at,
            length=length,
            status="pending",
            source="assistant",
            notes=notes,
            customer_id=call.customer_id,
            service_id=service.id,
            call_id=call.id,
        )
    except AppError as refused:
        if refused.code != "time_taken":
            raise
        return {
            "held": False,
            "note": "Someone else took that time a moment ago. Offer other times from "
            "find_free_times.",
        }
    log.info("appointment_held")
    return {
        "held": True,
        "service": service.name,
        "start": _local(starts_at, cal.zone),
        "status": "Waiting for the owner's approval. It is not confirmed: tell the caller the "
        "owner will confirm it.",
    }
