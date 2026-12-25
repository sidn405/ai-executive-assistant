from datetime import datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

TRIGGERS = (
    "customer_added",
    "lead_added",
    "lead_won",
    "appointment_finished",
    "quote_unanswered",
    "quote_accepted",
    "invoice_unpaid",
    "invoice_paid",
    "caller_message",
    "task_added",
    "task_done",
    "schedule",
)
ACTIONS = ("add_task", "email_customer", "prepare_document")


class Automation(Updated, TenantOwned, Base):
    """ "When this happens, do that", set by the owner. `settings` holds what the action needs."""

    __tablename__ = "automations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="name_length"),
        one_of("trigger", *TRIGGERS),
        one_of("action", *ACTIONS),
        CheckConstraint("wait_hours BETWEEN 0 AND 2160", name="wait_hours"),
        one_of("every", "day", "week", "month"),
        CheckConstraint(
            "(trigger = 'schedule') = (every IS NOT NULL) "
            "AND (every IS NULL) = (at_time IS NULL) "
            "AND (every IS NOT DISTINCT FROM 'week') = (weekday IS NOT NULL) "
            "AND (every IS NOT DISTINCT FROM 'month') = (month_day IS NOT NULL)",
            name="schedule",
        ),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday"),
        CheckConstraint("month_day BETWEEN 1 AND 31", name="month_day"),
        CheckConstraint(
            "(enabled AND trigger = 'schedule') = (next_run_at IS NOT NULL)", name="next_run_at"
        ),
        CheckConstraint("customer_id IS NULL OR trigger = 'schedule'", name="customer"),
        Index("ix_automations_tenant_id_trigger", "tenant_id", "trigger"),
        Index(
            "ix_automations_next_run_at",
            "next_run_at",
            postgresql_where=text("next_run_at IS NOT NULL"),
        ),
    )

    name: Mapped[str]
    enabled: Mapped[bool] = mapped_column(server_default=true())
    trigger: Mapped[str]
    wait_hours: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    every: Mapped[str | None]  # the rest of a schedule, in the business's time zone
    weekday: Mapped[int | None] = mapped_column(SmallInteger)  # 0 is Monday
    month_day: Mapped[int | None] = mapped_column(SmallInteger)  # or the last, in a shorter month
    at_time: Mapped[time | None]
    next_run_at: Mapped[datetime | None]
    customer_id: Mapped[UUID | None]  # who a scheduled email or document is for
    action: Mapped[str]
    settings: Mapped[dict[str, Any]]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class AutomationRun(TenantOwned, Base):
    """One automation set off by one event, once: `event_key` names the event.

    `depth` is 1 when a person, a caller or a schedule set it off, and one more for each
    automation in between. One past the limit is kept as `stopped`, so the owner can see it.
    `subject_id` is the record the event was about, in the table its trigger names.
    """

    __tablename__ = "automation_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "automation_id"],
            ["automations.tenant_id", "automations.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        UniqueConstraint("tenant_id", "automation_id", "event_key"),
        one_of("status", "waiting", "done", "skipped", "failed", "stopped"),
        CheckConstraint("(status = 'waiting') = (finished_at IS NULL)", name="finished_at"),
        CheckConstraint("(status = 'done') = (made_id IS NOT NULL)", name="made_id"),
        CheckConstraint(
            "depth BETWEEN 1 AND 3 OR (depth = 4 AND status = 'stopped')", name="depth"
        ),
        Index("ix_automation_runs_tenant_id_created_at", "tenant_id", "created_at"),
    )

    automation_id: Mapped[UUID]
    event_key: Mapped[str]
    subject_id: Mapped[UUID | None]
    depth: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(server_default="waiting")
    note: Mapped[str | None]  # why it did nothing
    due_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    customer_id: Mapped[UUID | None]
    made_id: Mapped[UUID | None]  # the task, email or document
