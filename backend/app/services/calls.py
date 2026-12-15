"""Incoming calls.

The business is found from the number that was dialled, and only after the provider's signature
has been checked. That is why this module may open a business's data without a signed-in member.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.agents.instructions import opening
from app.auth.tenancy import Access, Role
from app.database import Database
from app.errors import AppError
from app.models import Assistant, BusinessProfile, Conversation, Tenant, WebhookEvent

CLOSED_STATUSES = ("suspended", "deleting")


@dataclass(frozen=True)
class Business:
    """A business that can take a call, and how its assistant greets callers."""

    tenant_id: UUID
    greeting: str
    language: str  # BCP 47, e.g. en-US


@dataclass(frozen=True)
class CallerLine:
    """A business's data on behalf of someone on the phone: what the assistant's tools may read.

    There is no member, so anything that needs one is refused.
    """

    database: Database
    tenant_id: UUID

    @asynccontextmanager
    async def open(self, at_least: Role) -> AsyncIterator[Access]:
        if at_least != "member":
            raise AppError(403, "not_allowed", "A caller cannot do this.")
        async with self.database.tenant_session(self.tenant_id) as session:
            yield Access(session, self.tenant_id, None, None, "caller")


NOT_IN_SERVICE = "Sorry, this number is not in service. Goodbye."
TROUBLE = {
    "en": "Sorry, this line is having trouble. Please call back later. Goodbye.",
    "es": "Lo sentimos, esta línea tiene problemas. Por favor, llame más tarde. Adiós.",
}


async def first_time(database: Database, provider: str, event_key: str) -> bool:
    """Records a provider's request. False if it was seen before, so it must change nothing."""
    async with database.system_session() as session:
        statement = (
            insert(WebhookEvent)
            .values(provider=provider, event_key=event_key)
            .on_conflict_do_nothing(index_elements=["provider", "event_key"])
            .returning(WebhookEvent.id)
        )
        return await session.scalar(statement) is not None


async def find(database: Database, dialled: str) -> Business | None:
    """The business that answers this number, if one does and it is open for calls."""
    async with database.system_session() as session:
        tenant_id: UUID | None = await session.scalar(select(func.tenant_for_number(dialled)))
    if tenant_id is None:
        return None
    async with database.tenant_session(tenant_id) as session:
        tenant = await session.get(Tenant, tenant_id)
        profile = await session.scalar(select(BusinessProfile))
        assistant = await session.scalar(select(Assistant))
    if tenant is None or tenant.status in CLOSED_STATUSES or profile is None or assistant is None:
        return None
    return Business(tenant_id, opening(assistant, profile), assistant.language)


def trouble(business: Business | None) -> tuple[str, str]:
    """What to say when the live conversation could not continue, and in which language."""
    if business is None:
        return NOT_IN_SERVICE, "en-US"
    return TROUBLE[business.language.split("-")[0]], business.language


async def start_conversation(line: CallerLine) -> UUID:
    """A conversation with no member: phone conversations never show in anyone's chat list."""
    async with line.open("member") as access:
        conversation = Conversation(tenant_id=access.tenant_id, channel="phone")
        access.session.add(conversation)
        await access.session.flush()
        return conversation.id
