from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class Task(Updated, TenantOwned, Base):
    """Something to do, with an optional due time and one email reminder.

    `reminded_at` is set when the reminder for the current `remind_at` was sent. Changing
    `remind_at` clears it, so the new time gets its own reminder.
    """

    __tablename__ = "tasks"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "call_id"], ["calls.tenant_id", "calls.id"]),
        UniqueConstraint("tenant_id", "call_id"),  # one task from a call, however often summarised
        one_of("source", "call", "manual", "automation"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 200", name="title_length"),
        CheckConstraint("char_length(notes) <= 2000", name="notes_length"),
        Index("ix_tasks_tenant_id_done_at", "tenant_id", "done_at"),
    )

    title: Mapped[str]
    notes: Mapped[str | None]
    customer_id: Mapped[UUID | None]
    call_id: Mapped[UUID | None]
    source: Mapped[str]
    due_at: Mapped[datetime | None]
    remind_at: Mapped[datetime | None]
    reminded_at: Mapped[datetime | None]
    done_at: Mapped[datetime | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
