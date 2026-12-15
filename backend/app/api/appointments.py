"""Appointments and the calendar's settings. Owners and admins only: appointments name customers."""

from datetime import UTC, date, datetime, timedelta
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.fields import Changes, Input, Moment, Name, OptionalText
from app.auth.tenancy import Access, CurrentBusiness
from app.errors import AppError
from app.models import Service
from app.services import appointments as service

Status = Literal["pending", "confirmed", "declined", "cancelled"]


class Appointment(BaseModel):
    id: UUID
    title: str
    notes: str | None
    customer_id: UUID | None
    customer_name: str | None
    service_id: UUID | None
    service_name: str | None
    call_id: UUID | None = Field(description="The call on which the assistant held it")
    starts_at: datetime
    ends_at: datetime
    status: Status = Field(description="pending: held by the assistant for the owner to decide")
    source: Literal["assistant", "manual"]
    decided_at: datetime | None
    created_at: datetime


class NewAppointment(Input):
    title: Name | None = Field(default=None, description="The service's name if left out")
    service_id: UUID | None = None
    starts_at: Moment
    minutes: Annotated[int, Field(ge=5, le=1440)] | None = Field(
        default=None, description="The service's length if left out"
    )
    customer_id: UUID | None = None
    notes: OptionalText = None


class AppointmentChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"title", "starts_at"})
    title: Name | None = None
    notes: OptionalText = None
    starts_at: Moment | None = Field(default=None, description="Keeps the length and buffer")


class Decision(Input):
    decision: Literal["approved", "declined"]


class FreeTimes(BaseModel):
    minutes: int
    times: list[datetime]


class Settings(Input):
    buffer_minutes: Annotated[int, Field(ge=0, le=240)] = Field(
        description="Kept free after each appointment held from now on"
    )
    booking_days_ahead: Annotated[int, Field(ge=1, le=365)] = Field(
        description="How far ahead the assistant offers times"
    )


def appointment(row: service.AppointmentRow) -> Appointment:
    a = row.appointment
    return Appointment(
        id=a.id,
        title=a.title,
        notes=a.notes,
        customer_id=a.customer_id,
        customer_name=row.customer_name,
        service_id=a.service_id,
        service_name=row.service_name,
        call_id=a.call_id,
        starts_at=a.starts_at,
        ends_at=a.ends_at,
        status=a.status,
        source=a.source,
        decided_at=a.decided_at,
        created_at=a.created_at,
    )


router = APIRouter(tags=["appointments"])


@router.get("/appointments")
async def list_appointments(
    current: CurrentBusiness,
    starts_from: datetime | None = None,
    starts_before: datetime | None = None,
    status: Status | None = None,
    customer_id: UUID | None = None,
) -> list[Appointment]:
    """By start time, up to 500."""
    async with current.open("admin") as access:
        found = await service.list_appointments(
            access,
            starts_from=starts_from,
            starts_before=starts_before,
            status=status,
            customer_id=customer_id,
        )
        return [appointment(r) for r in found]


@router.get("/appointments/settings")
async def get_settings(current: CurrentBusiness) -> Settings:
    async with current.open("admin") as access:
        buffer, ahead = await service.settings(access)
        return Settings(buffer_minutes=buffer, booking_days_ahead=ahead)


@router.put("/appointments/settings")
async def save_settings(body: Settings, current: CurrentBusiness) -> Settings:
    async with current.open("admin") as access:
        await service.save_settings(access, body.buffer_minutes, body.booking_days_ahead)
        return body


@router.get("/appointments/free-times")
async def free_times(
    current: CurrentBusiness, service_id: UUID, from_date: date | None = None
) -> FreeTimes:
    """The times the assistant would offer for this service over seven days."""
    async with current.open("admin") as access:
        length = await _length(access, service_id)
        now = datetime.now(UTC)
        first = from_date or now.astimezone((await service.calendar(access)).zone).date()
        times = await service.free_times(access, length, first, 7, now)
        return FreeTimes(minutes=int(length.total_seconds() // 60), times=times)


async def _length(access: Access, service_id: UUID) -> timedelta:
    found = await access.session.scalar(select(Service).where(Service.id == service_id))
    if found is None:
        raise AppError(404, "not_found", "There is no such service.")
    if not found.duration_minutes:
        raise AppError(422, "length_needed", "This service has no length. Give one in minutes.")
    return timedelta(minutes=found.duration_minutes)


@router.post("/appointments", status_code=201)
async def create_appointment(body: NewAppointment, current: CurrentBusiness) -> Appointment:
    """Confirmed at once: the owner is making it. Any time may be chosen, but `409 time_taken`
    if it overlaps another held or confirmed appointment and its buffer."""
    async with current.open("admin") as access:
        title = body.title
        if body.minutes is not None:
            length = timedelta(minutes=body.minutes)
        elif body.service_id is not None:
            length = await _length(access, body.service_id)
        else:
            raise AppError(422, "length_needed", "Give a length in minutes, or choose a service.")
        if title is None and body.service_id is not None:
            title = await access.session.scalar(
                select(Service.name).where(Service.id == body.service_id)
            )
        if title is None:
            raise AppError(422, "title_needed", "Give a title, or choose a service.")
        made = await service.book(
            access,
            title=title,
            starts_at=body.starts_at,
            length=length,
            status="confirmed",
            source="manual",
            notes=body.notes,
            customer_id=body.customer_id,
            service_id=body.service_id,
        )
        return appointment(await service.get_appointment(access, made.id))


@router.patch("/appointments/{appointment_id}")
async def update_appointment(
    appointment_id: UUID, body: AppointmentChanges, current: CurrentBusiness
) -> Appointment:
    """`409 time_taken` if the new time overlaps; `409 not_active` once declined or cancelled."""
    async with current.open("admin") as access:
        await service.update(access, appointment_id, body.sent())
        return appointment(await service.get_appointment(access, appointment_id))


@router.post("/appointments/{appointment_id}/decision")
async def decide(appointment_id: UUID, body: Decision, current: CurrentBusiness) -> Appointment:
    """For one the assistant held. Declining frees its time. Nobody is contacted: the owner
    tells the customer. `409 already_decided` otherwise."""
    async with current.open("admin") as access:
        await service.decide(access, appointment_id, body.decision)
        return appointment(await service.get_appointment(access, appointment_id))


@router.post("/appointments/{appointment_id}/cancel")
async def cancel(appointment_id: UUID, current: CurrentBusiness) -> Appointment:
    """Frees its time. `409 not_active` once declined or cancelled."""
    async with current.open("admin") as access:
        await service.cancel(access, appointment_id)
        return appointment(await service.get_appointment(access, appointment_id))
