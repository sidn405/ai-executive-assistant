from typing import Any, Literal
from uuid import UUID

from app.auth.tenancy import Access
from app.models import AuditEntry


def record(
    access: Access,
    action: str,
    *,
    target: UUID | None = None,
    changes: dict[str, Any] | None = None,
    actor_type: Literal["user", "assistant", "system"] = "user",
) -> None:
    """Note who did what, in the same transaction as the change itself.

    Pass field names and prices, not free text: the log cannot be edited or deleted.
    """
    if access.role == "zapier":
        actor_type, changes = "system", {**(changes or {}), "by": "zapier"}
    access.session.add(
        AuditEntry(
            tenant_id=access.tenant_id,
            actor_type=actor_type,
            actor_id=access.user_id,
            action=action,
            target_type=action.split(".")[0],
            target_id=target,
            changes=changes,
            request_id=access.request_id,
        )
    )
