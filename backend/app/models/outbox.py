from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, one_of


class OutboxEvent(Base):
    """Background work, saved in the same transaction as the change that caused it.

    `tenant_id` is null only for account email, which is sent before any business is known.
    """

    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "dedupe_key"),
        one_of("status", "pending", "processing", "done", "failed"),
        Index(
            "ix_outbox_events_unfinished",
            "available_at",
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
    )

    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str]
    payload: Mapped[dict[str, Any]]
    dedupe_key: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    available_at: Mapped[datetime] = mapped_column(server_default=func.now())
    locked_until: Mapped[datetime | None]
    last_error: Mapped[str | None]
