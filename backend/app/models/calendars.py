from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

PROBLEMS = ("signed_out", "calendar_gone", "unavailable", "unexpected")


class CalendarConnection(Updated, TenantOwned, Base):
    """The owner's own calendar account; one a business.

    `credentials` is sealed with CALENDAR_CREDENTIALS_KEY and bound to this row, so it never
    leaves the server readable and can't be copied to another business's row.
    """

    __tablename__ = "calendar_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        UniqueConstraint("tenant_id", "id"),
        one_of("provider", "apple", "google", "microsoft", "mock"),
        CheckConstraint(
            "problem IS NULL OR problem IN ('signed_out', 'calendar_gone', 'unavailable', "
            "'unexpected')",
            name="problem",
        ),
        CheckConstraint("char_length(account_name) <= 320", name="account_name_length"),
        CheckConstraint(
            "write_calendar_id IS NULL OR char_length(write_calendar_id) <= 2000",
            name="write_calendar_id_length",
        ),
        CheckConstraint("cardinality(busy_calendar_ids) <= 20", name="busy_calendar_count"),
    )

    provider: Mapped[str]
    account_name: Mapped[str]
    credentials: Mapped[bytes] = mapped_column(LargeBinary)
    write_calendar_id: Mapped[str | None]
    write_calendar_name: Mapped[str | None]
    busy_calendar_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    last_synced_at: Mapped[datetime | None]
    problem: Mapped[str | None]
    problem_at: Mapped[datetime | None]
    # Only one sync at a time: a job takes this lease, and another waits for it to pass.
    sync_lease_until: Mapped[datetime | None]
    connected_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class CalendarBusyTime(TenantOwned, Base):
    """When the owner's own calendar is busy. Times only: no titles or details are kept."""

    __tablename__ = "calendar_busy_times"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["calendar_connections.tenant_id", "calendar_connections.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("ends_at > starts_at", name="times"),
        Index("ix_calendar_busy_times_tenant_id_starts_at", "tenant_id", "starts_at"),
    )

    connection_id: Mapped[UUID]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]


class CalendarEventLink(Updated, TenantOwned, Base):
    """An appointment as written to the owner's calendar, and the times written there.

    `pushed_version` is the appointment's `updated_at` when it was last written: a newer one
    means the app changed it since. Times differing from `starts_at`/`ends_at` here mean the
    owner moved it in their calendar.
    """

    __tablename__ = "calendar_event_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "appointment_id"],
            ["appointments.tenant_id", "appointments.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["calendar_connections.tenant_id", "calendar_connections.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "appointment_id"),
        UniqueConstraint("tenant_id", "connection_id", "event_id"),
        CheckConstraint("ends_at > starts_at", name="times"),
    )

    appointment_id: Mapped[UUID]
    connection_id: Mapped[UUID]
    calendar_id: Mapped[str]
    event_id: Mapped[str]
    etag: Mapped[str | None]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    pushed_version: Mapped[datetime]
