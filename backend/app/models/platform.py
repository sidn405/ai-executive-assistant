from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, one_of


class PlatformAccess(Base):
    """What the site's operator did on the admin page. Append-only for the application role.

    Global, and `business_id` is not a tenant column: it says which business was looked at, and
    is never used to reach one."""

    __tablename__ = "platform_access_log"
    __table_args__ = (
        one_of(
            "action",
            "unlock",
            "list",
            "view",
            "set_plan",
            "change_plan",
            "resume_newsletters",
            "suspend",
            "reinstate",
        ),
        CheckConstraint("action IN ('unlock', 'list') OR reason IS NOT NULL", name="reason"),
        Index(None, "created_at"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str]
    business_id: Mapped[UUID | None]
    reason: Mapped[str | None]
    changes: Mapped[dict[str, Any] | None]
