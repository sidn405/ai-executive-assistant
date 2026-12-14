from typing import Any
from uuid import UUID

from sqlalchemy import Index
from sqlalchemy.orm import Mapped

from app.models.base import Base, TenantOwned, one_of


class AuditEntry(TenantOwned, Base):
    """Append-only: the application role has no right to change or delete entries."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index(None, "tenant_id", "created_at"),
        one_of("actor_type", "user", "assistant", "system", "platform_admin"),
    )

    actor_type: Mapped[str]
    actor_id: Mapped[UUID | None]
    action: Mapped[str]
    target_type: Mapped[str | None]
    target_id: Mapped[UUID | None]
    changes: Mapped[dict[str, Any] | None]
    request_id: Mapped[str | None]
