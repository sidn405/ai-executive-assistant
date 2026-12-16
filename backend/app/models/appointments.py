from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

HOLDING = ("pending", "confirmed")


class Appointment(Updated, TenantOwned, Base):
    """A time with a customer. A pending one holds its time until the owner decides.

    `held_until` is the end plus the business's buffer at booking. The database refuses two
    held or confirmed appointments whose [starts_at, held_until) overlap, so two callers can never
    be given the same time, however close together they ask.
    """

    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # for calendar links
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        ForeignKeyConstraint(["tenant_id", "service_id"], ["services.tenant_id", "services.id"]),
        ExcludeConstraint(
            ("tenant_id", "="),
            (text("tstzrange(starts_at, held_until)"), "&&"),
            using="gist",
            where=text("status IN ('pending', 'confirmed')"),
            name="appointments_no_overlap",
        ),
        one_of("status", "pending", "confirmed", "declined", "cancelled"),
        one_of("source", "assistant", "manual"),
        CheckConstraint("ends_at > starts_at", name="times"),
        CheckConstraint("held_until >= ends_at", name="held_until"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 200", name="title_length"),
        CheckConstraint("char_length(notes) <= 2000", name="notes_length"),
        Index("ix_appointments_tenant_id_starts_at", "tenant_id", "starts_at"),
    )

    title: Mapped[str]
    notes: Mapped[str | None]
    customer_id: Mapped[UUID | None]
    service_id: Mapped[UUID | None]
    call_id: Mapped[UUID | None]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    held_until: Mapped[datetime]
    status: Mapped[str]
    source: Mapped[str]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]
