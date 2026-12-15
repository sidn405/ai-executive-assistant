"""Incoming calls.

The business is found from the number that was dialled, and only after the provider's signature
has been checked. That is why this module may open a business's data without a signed-in member.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.agents.instructions import opening, spoken_language
from app.database import Database
from app.models import Assistant, BusinessProfile, Tenant, WebhookEvent


@dataclass(frozen=True)
class Answer:
    text: str
    language: str  # BCP 47, e.g. en-US
    tenant_id: UUID | None = None


NOT_IN_SERVICE = Answer("Sorry, this number is not in service. Goodbye.", "en-US")

# Until step 2.2 connects the live conversation, the line says so rather than pretending.
NOT_YET = {
    "en": "I can't take calls on this line yet. Please call back later. Goodbye.",
    "es": "Todavía no puedo atender llamadas en esta línea. Por favor, llame más tarde. Adiós.",
}
CLOSED_STATUSES = ("suspended", "deleting")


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


async def answer(database: Database, dialled: str) -> Answer:
    async with database.system_session() as session:
        tenant_id: UUID | None = await session.scalar(select(func.tenant_for_number(dialled)))
    if tenant_id is None:
        return NOT_IN_SERVICE
    async with database.tenant_session(tenant_id) as session:
        tenant = await session.get(Tenant, tenant_id)
        profile = await session.scalar(select(BusinessProfile))
        assistant = await session.scalar(select(Assistant))
    if tenant is None or tenant.status in CLOSED_STATUSES or profile is None or assistant is None:
        return NOT_IN_SERVICE
    text = f"{opening(assistant, profile)} {NOT_YET[spoken_language(assistant)]}"
    return Answer(text, assistant.language, tenant_id)
