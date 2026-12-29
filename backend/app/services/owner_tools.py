"""What the assistant can do for the owner on their own phone line.

Lookups and the owner's own to-do list run at once. Anything that changes an appointment is only
proposed here: the phone system reads the change out and the owner confirms it on the keypad,
which the model cannot do. `apply` then runs the same code as the dashboard's buttons.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    Appointment,
    ApprovalRequest,
    BillingDocument,
    BusinessProfile,
    Call,
    CallSummary,
    Customer,
)
from app.models.appointments import HOLDING
from app.services import appointments, tasks
from app.services.calls import lock_times
from app.services.lookups import WEEKDAYS, Facts

MOST = 20
Kind = Literal["move", "cancel", "approve", "decline"]


@dataclass(frozen=True)
class Change:
    """A change waiting for the owner's key press. Plain values, so it can be kept in Redis."""

    kind: Kind
    appointment_id: str
    expected_start: str  # if the appointment has moved since, the change is dropped
    new_start: str | None
    spoken: str  # what the phone system reads out, from the records and not from the model


SPANISH_DAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
SPANISH_MONTHS = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
    "octubre", "noviembre", "diciembre",
)  # fmt: skip
CHANGES: dict[str, dict[Kind, str]] = {
    "en": {
        "move": "Move {what} from {old} to {new}.",
        "cancel": "Cancel {what} on {old}.",
        "approve": "Approve {what} on {old}.",
        "decline": "Decline {what} on {old}.",
    },
    "es": {
        "move": "Mover {what} del {old} al {new}.",
        "cancel": "Cancelar {what} del {old}.",
        "approve": "Aprobar {what} del {old}.",
        "decline": "Rechazar {what} del {old}.",
    },
}
PRESS = {
    "en": "Press 1 to confirm, or 2 to leave it as it is.",
    "es": "Marque 1 para confirmar, o 2 para dejarlo como está.",
}
DONE = {
    "en": "Done. I haven't told the customer.",
    "es": "Hecho. No he avisado al cliente.",
}
DROPPED = {"en": "Okay, nothing was changed.", "es": "De acuerdo, no se cambió nada."}
NOTHING = {
    "en": "There's nothing waiting to confirm.",
    "es": "No hay nada pendiente de confirmar.",
}
TAKEN = {
    "en": "That time overlaps another appointment, so nothing was changed.",
    "es": "Esa hora coincide con otra cita, así que no se cambió nada.",
}
CHANGED = {
    "en": "That appointment has changed since, so nothing was done.",
    "es": "Esa cita ha cambiado mientras tanto, así que no se hizo nada.",
}


def reference(identifier: UUID) -> str:
    """Short enough for a model to copy. The end, because ids begin with the time."""
    return identifier.hex[-8:]


async def _zone(access: Access) -> ZoneInfo:
    return ZoneInfo((await access.session.scalars(select(BusinessProfile.timezone))).one())


def _when(moment: datetime, zone: ZoneInfo) -> str:
    local = moment.astimezone(zone)
    return f"{WEEKDAYS[local.weekday()]} {local:%Y-%m-%d %H:%M}"


def _spoken(moment: datetime, zone: ZoneInfo, language: str) -> str:
    local = moment.astimezone(zone)
    if language == "es":
        return (
            f"{SPANISH_DAYS[local.weekday()]} {local.day} de {SPANISH_MONTHS[local.month - 1]} "
            f"a las {local:%H:%M}"
        )
    return f"{local:%A, %B} {local.day} at {local:%I:%M %p}".replace(" 0", " ")


def _appointment(row: appointments.AppointmentRow, zone: ZoneInfo) -> Facts:
    a = row.appointment
    facts: Facts = {
        "ref": reference(a.id),
        "title": a.title,
        "start": _when(a.starts_at, zone),
        "end": _when(a.ends_at, zone),
        "status": "confirmed" if a.status == "confirmed" else "held, waiting for your decision",
    }
    if row.customer_name:
        facts["customer"] = row.customer_name
    if a.notes:
        facts["notes"] = a.notes
    return facts


def _task(row: tasks.TaskRow, zone: ZoneInfo) -> Facts:
    facts: Facts = {"ref": reference(row.task.id), "title": row.task.title}
    if row.task.due_at:
        facts["due"] = _when(row.task.due_at, zone)
    if row.customer_name:
        facts["customer"] = row.customer_name
    return facts


def _some(name: str, found: Sequence[Facts]) -> Facts:
    """A list, saying so when there is more than is shown."""
    facts: Facts = {name: list(found[:MOST])}
    if len(found) > MOST:
        facts[f"more_{name}_not_shown"] = len(found) - MOST
    return facts


async def day(access: Access, wanted: date | None, now: datetime) -> Facts:
    zone = await _zone(access)
    today = now.astimezone(zone).date()
    wanted = wanted or today
    start = datetime.combine(wanted, time(), zone)
    end = datetime.combine(wanted + timedelta(days=1), time(), zone)
    booked = [
        r
        for r in await appointments.list_appointments(access, starts_from=start, starts_before=end)
        if r.appointment.status in HOLDING
    ]
    listed = [r for r in await tasks.list_tasks(access) if r.task.due_at]
    due = [r for r in listed if r.task.due_at and start <= r.task.due_at < end]
    facts: Facts = {
        "day": f"{WEEKDAYS[wanted.weekday()]} {wanted}",
        "now": _when(now, zone),
        **_some("appointments", [_appointment(r, zone) for r in booked]),
        **_some("tasks_due", [_task(r, zone) for r in due]),
    }
    if wanted == today:
        late = [r for r in listed if r.task.due_at and r.task.due_at < start]
        facts |= _some("overdue_tasks", [_task(r, zone) for r in late])
    return facts


async def _upcoming(access: Access, now: datetime) -> list[appointments.AppointmentRow]:
    rows = await appointments.list_appointments(access, starts_from=now - timedelta(days=1))
    return [r for r in rows if r.appointment.status in HOLDING and r.appointment.ends_at > now]


async def find_appointments(access: Access, words: str, now: datetime) -> Facts:
    """Upcoming ones whose customer or title has every word."""
    zone = await _zone(access)
    wanted = words.casefold().split()
    found = [
        _appointment(r, zone)
        for r in await _upcoming(access, now)
        if all(w in f"{r.customer_name or ''} {r.appointment.title}".casefold() for w in wanted)
    ]
    return _some("appointments", found) | (
        {} if found else {"note": "No upcoming appointment matches. Ask for the name or the day."}
    )


async def waiting(access: Access, now: datetime) -> Facts:
    zone = await _zone(access)
    held = [
        _appointment(r, zone)
        for r in await _upcoming(access, now)
        if r.appointment.status == "pending"
    ]
    requests = (
        await access.session.execute(
            select(ApprovalRequest.kind, ApprovalRequest.details, Customer.display_name)
            .outerjoin(Customer, Customer.id == ApprovalRequest.customer_id)
            .where(ApprovalRequest.status == "pending")
            .order_by(ApprovalRequest.created_at.desc())
            .limit(200)
        )
    ).all()
    quotes = await access.session.scalar(
        select(func.count()).where(
            BillingDocument.kind == "quote",
            BillingDocument.status == "draft",
            BillingDocument.source == "assistant",
        )
    )
    return (
        _some("held_appointments", held)
        | _some(
            "requests_from_calls",
            [{"kind": k, "details": d, "customer": c} for k, d, c in requests],
        )
        | {
            "drafted_quotes_to_check": quotes or 0,
            "note": "Held appointments can be approved or declined here with propose_change. "
            "Requests and quotes are decided in the dashboard.",
        }
    )


async def recent_calls(access: Access, now: datetime) -> Facts:
    zone = await _zone(access)
    rows = (
        await access.session.execute(
            select(Call, CallSummary, Customer.display_name)
            .join(CallSummary, CallSummary.call_id == Call.id)
            .outerjoin(Customer, Customer.id == Call.customer_id)
            .where(
                ~Call.screened_as_spam,
                Call.direction == "inbound",
                CallSummary.source != "silent",
                Call.created_at >= now - timedelta(days=7),
            )
            .order_by(Call.created_at.desc())
            .limit(10)
        )
    ).all()
    return {
        "calls": [
            {
                "when": _when(call.created_at, zone),
                "from": summary.caller_name or name or call.from_number or "number withheld",
                "number": call.from_number,
                "summary": summary.summary,
                "message": summary.message,
                "urgent": summary.urgent,
            }
            for call, summary, name in rows
        ],
        "note": "The last seven days, newest first, up to ten. Without spam and silent calls.",
    }


def _local(text: str, zone: ZoneInfo) -> datetime | None:
    """A date and time in the business's time zone, with or without its weekday."""
    given = text.split(" ", 1)[1] if text[0].isalpha() else text
    try:
        return datetime.strptime(given, "%Y-%m-%d %H:%M").replace(tzinfo=zone).astimezone(UTC)
    except ValueError:
        return None


async def add_task(access: Access, title: str, due: str | None, now: datetime) -> Facts:
    zone = await _zone(access)
    due_at = _local(due, zone) if due else None
    if due and due_at is None:
        return {"added": False, "note": "Give the time as YYYY-MM-DD HH:MM."}
    await tasks.create(
        access,
        title=title,
        notes=None,
        due_at=due_at,
        remind_at=None,
        customer_id=None,
        now=now,
    )
    return {"added": True, "title": title, "due": _when(due_at, zone) if due_at else None}


async def finish_task(access: Access, ref: str, now: datetime) -> Facts:
    found = [r.task for r in await tasks.list_tasks(access) if reference(r.task.id) == ref]
    if len(found) != 1:
        return {"done": False, "note": "No open task has that ref. Look at the day again."}
    await tasks.update(access, found[0].id, {"done": True}, now)
    return {"done": True, "title": found[0].title}


async def propose(
    access: Access, ref: str, kind: Kind, new_start: str | None, now: datetime, language: str
) -> Change | Facts:
    """The change as it will be read to the owner, or why it can't be made."""
    zone = await _zone(access)
    found = [r for r in await _upcoming(access, now) if reference(r.appointment.id) == ref]
    if len(found) != 1:
        return _refused("No upcoming appointment has that ref. Look it up again.")
    a, customer = found[0].appointment, found[0].customer_name
    if kind in ("approve", "decline") and a.status != "pending":
        return _refused("It is already confirmed, so it can only be moved or cancelled.")
    start = None
    if kind == "move":
        start = _local(new_start, zone) if new_start else None
        if start is None:
            return _refused("Give new_start as YYYY-MM-DD HH:MM, in the business's time zone.")
        if start <= now:
            return _refused("That time has passed. Ask which time they mean.")
        if start == a.starts_at:
            return _refused("It is already at that time.")
    what = " ".join(a.title.split())
    if customer:
        what += f" {'para' if language == 'es' else 'for'} {' '.join(customer.split())}"
    sentence = CHANGES[language][kind].format(
        what=what,
        old=_spoken(a.starts_at, zone, language),
        new=_spoken(start, zone, language) if start else "",
    )
    return Change(
        kind,
        str(a.id),
        a.starts_at.isoformat(),
        start.isoformat() if start else None,
        f"{sentence} {PRESS[language]}",
    )


def _refused(why: str) -> Facts:
    return {"proposed": False, "note": why}


async def apply(access: Access, change: Change, language: str) -> str:
    """Carries out a change the owner confirmed. Returns what to tell them."""
    appointment_id = UUID(change.appointment_id)
    await lock_times(access.session, access.tenant_id)
    start = await access.session.scalar(
        select(Appointment.starts_at).where(Appointment.id == appointment_id).with_for_update()
    )
    if start is None or start != datetime.fromisoformat(change.expected_start):
        return CHANGED[language]
    values: dict[str, Any] = {}
    try:
        if change.kind == "move" and change.new_start:
            values["starts_at"] = datetime.fromisoformat(change.new_start)
            await appointments.update(access, appointment_id, values)
        elif change.kind == "cancel":
            await appointments.cancel(access, appointment_id)
        else:
            await appointments.decide(
                access, appointment_id, "approved" if change.kind == "approve" else "declined"
            )
    except AppError as refused:
        if refused.code == "time_taken":
            return TAKEN[language]
        if refused.code in ("already_decided", "not_active"):
            return CHANGED[language]
        raise
    return DONE[language]
