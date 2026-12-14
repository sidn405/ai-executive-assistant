"""Saving background work. `app.workers.outbox` carries it out."""

from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent

ACCOUNT_EMAIL = "account_email"
AccountEmailPurpose = Literal["verify", "reset", "password_changed"]


async def enqueue_account_email(
    session: AsyncSession, email: str, purpose: AccountEmailPurpose
) -> None:
    """Queue an email to an address that may or may not have an account.

    The worker decides what to send. The request does the same work either way, so neither
    its answer nor its timing reveals whether the account exists.
    """
    await _add(session, ACCOUNT_EMAIL, {"email": email, "purpose": purpose})


async def _add(session: AsyncSession, kind: str, payload: dict[str, Any]) -> None:
    # `inline` avoids RETURNING, which needs read access the application does not have.
    await session.execute(
        insert(OutboxEvent)
        .inline()
        .values(kind=kind, payload=payload, dedupe_key=str(uuid4()), tenant_id=None)
    )
