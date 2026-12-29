"""Incoming calls.

The business is found from the number that was dialled, and only after the provider's signature
has been checked. That is why this module may open a business's data without a signed-in member.
"""

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy import Integer, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.instructions import opening, owner_opening
from app.auth.tenancy import CLOSED, Access, OpensBusiness, Role
from app.database import Database
from app.errors import AppError
from app.integrations.ports import Voice
from app.models import (
    Assistant,
    BusinessProfile,
    Call,
    Conversation,
    Customer,
    CustomerContact,
    Message,
    PhoneNumber,
    Tenant,
    WebhookEvent,
)
from app.models.telephony import E164
from app.services import answering, outbox, plans
from app.utils.cards import hide_card_numbers

log = structlog.get_logger()

E164_PATTERN = re.compile(E164)


@dataclass(frozen=True)
class Business:
    """A business that can take a call, and how its assistant greets callers."""

    tenant_id: UUID
    greeting: str
    owner_greeting: str  # on the owner's own line, after their PIN
    language: str  # BCP 47, e.g. en-US
    phone_number_id: UUID
    transcript_days: int
    voice: Voice
    live: bool = True  # False when its plan has no call minutes: callers leave a message

    @property
    def speech_prompt(self) -> str:
        """What a caller hears when the message is taken without the assistant."""
        prompts = SPEECH_PROMPT if self.live else LEAVE_MESSAGE
        return prompts[self.language.split("-")[0]]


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
BLOCKED = {
    "en": "Sorry, this business can't take your call. Goodbye.",
    "es": "Lo sentimos, este negocio no puede atender su llamada. Adiós.",
}
# When the live connection fails for good, Twilio's own speech recognition takes the message.
SPEECH_PROMPT = {
    "en": "Sorry, this line is having trouble. Please say your name, your phone number, and "
    "your message for the owner now.",
    "es": "Lo sentimos, esta línea tiene problemas. Diga ahora su nombre, su número de teléfono "
    "y su mensaje para el dueño.",
}
# When the business's plan has no call minutes.
LEAVE_MESSAGE = {
    "en": "Hello. No one can take your call right now. Please say your name, your phone number, "
    "and your message for the owner now.",
    "es": "Hola. Ahora nadie puede atender su llamada. Diga ahora su nombre, su número de teléfono "
    "y su mensaje para el dueño.",
}
SPEECH_THANKS = {
    "en": "Thank you. Your message will be passed on. Goodbye.",
    "es": "Gracias. Su mensaje será transmitido. Adiós.",
}
SPEECH_NOTHING = {
    "en": "Sorry, I didn't hear a message. Please call back later. Goodbye.",
    "es": "Lo siento, no escuché ningún mensaje. Por favor, llame más tarde. Adiós.",
}
# Said when a transfer to the owner goes unanswered and the assistant takes the call back.
NOT_ANSWERED = {
    "en": "Sorry, they couldn't come to the phone. I can take a message for them.",
    "es": "Lo siento, no pudieron atender. Puedo tomarle un mensaje.",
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


async def owner_of(database: Database, dialled: str) -> UUID | None:
    async with database.system_session() as session:
        tenant_id: UUID | None = await session.scalar(select(func.tenant_for_number(dialled)))
    return tenant_id


async def find(database: Database, dialled: str) -> Business | None:
    """The business that answers this number, if one does and it is open for calls."""
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return None
    async with database.tenant_session(tenant_id) as session:
        tenant = await session.get(Tenant, tenant_id)
        profile = await session.scalar(select(BusinessProfile))
        assistant = await session.scalar(select(Assistant))
        live = await plans.takes_calls(session)
        number_id = await session.scalar(
            select(PhoneNumber.id).where(
                PhoneNumber.e164 == dialled, PhoneNumber.status == "active"
            )
        )
    if (
        tenant is None
        or tenant.status in CLOSED
        or profile is None
        or assistant is None
        or number_id is None
    ):
        return None
    return Business(
        tenant_id,
        opening(assistant, profile),
        owner_opening(assistant),
        assistant.language,
        number_id,
        profile.call_transcript_days,
        Voice(assistant.voice_gender, assistant.voice_accent),
        live,
    )


async def record_call(database: Database, business: Business, *, call_id: str, caller: str) -> None:
    """The call's record, with the customer it came from when the caller's number is shown.

    A repeat of the same call changes nothing.
    """
    async with database.tenant_session(business.tenant_id) as session:
        number = caller if E164_PATTERN.match(caller) else None  # withheld, or not a phone
        customer_id = await _customer_for(session, business.tenant_id, number) if number else None
        # Whole 24-hour days: "90 days" in local time can come out an hour short around DST.
        expires = func.now() + func.make_interval(0, 0, 0, 0, 24 * business.transcript_days)
        await session.execute(
            insert(Call)
            .values(
                tenant_id=business.tenant_id,
                phone_number_id=business.phone_number_id,
                customer_id=customer_id,
                provider_call_id=call_id,
                from_number=number,
                transcript_expires_at=expires,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "provider_call_id"])
        )


async def lock_phone(session: AsyncSession, tenant_id: UUID, number: str) -> None:
    """Held until the transaction ends by anything that decides whose number this is: a call
    finding its customer, the owner adding the number, or a merge moving it."""
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"{tenant_id}:{number}", 0)))
    )


async def lock_times(session: AsyncSession, tenant_id: UUID) -> None:
    """Held until the transaction ends by anything that writes the business's appointments, and
    taken before any row is locked. Two that write overlapping times at once would otherwise
    each wait for the other in the exclusion constraint, and the database would end one of them
    with a deadlock instead of saying that the time is taken."""
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"times:{tenant_id}", 0)))
    )


async def _customer_for(session: AsyncSession, tenant_id: UUID, number: str) -> UUID:
    """The customer with this phone number, created if there is none."""
    # Two calls from a new number at once must not make two customers.
    await lock_phone(session, tenant_id, number)
    found: UUID | None = await session.scalar(
        select(CustomerContact.customer_id).where(
            CustomerContact.kind == "phone", CustomerContact.value == number
        )
    )
    if found:
        return found
    customer = Customer(tenant_id=tenant_id, source="phone")
    session.add(customer)
    await session.flush()
    session.add(
        CustomerContact(tenant_id=tenant_id, customer_id=customer.id, kind="phone", value=number)
    )
    await session.flush()
    return customer.id


async def call_connected(line: OpensBusiness, *, call_id: str, conversation_id: UUID) -> None:
    """The live conversation started. On a reconnect the same conversation is given again."""
    async with line.open("member") as access:
        await access.session.execute(
            update(Call)
            .where(Call.provider_call_id == call_id)
            .values(conversation_id=conversation_id, status="in_progress")
        )


async def resumed(line: OpensBusiness, call_id: str) -> tuple[UUID | None, str | None, str | None]:
    """The conversation already held on this call, how any transfer went, and whether a
    message was being taken without Claude. A new live conversation carries on from the
    first."""
    async with line.open("member") as access:
        found = (
            await access.session.execute(
                select(Call.conversation_id, Call.transfer_status, Call.fallback).where(
                    Call.provider_call_id == call_id
                )
            )
        ).first()
    return (found[0], found[1], found[2]) if found else (None, None, None)


async def owner_on_call(line: OpensBusiness, call_id: str) -> UUID | None:
    """The owner who opened this call with their PIN, if one did."""
    async with line.open("member") as access:
        found: UUID | None = await access.session.scalar(
            select(Call.owner_id).where(Call.provider_call_id == call_id)
        )
    return found


async def number_we_rang(line: OpensBusiness, call_id: str) -> str | None:
    """The customer's number, if this is a call the assistant made."""
    async with line.open("member") as access:
        found: str | None = await access.session.scalar(
            select(Call.from_number).where(
                Call.provider_call_id == call_id, Call.direction == "outbound"
            )
        )
    return found


async def is_owners(database: Database, dialled: str, call_id: str) -> bool:
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return False
    return await owner_on_call(CallerLine(database, tenant_id), call_id) is not None


async def handed_over(line: OpensBusiness, call_id: str, kind: str, reason: str | None) -> None:
    """The assistant chose to transfer or end the call."""
    values: dict[str, object] = {"transfer_status": "requested"} if kind == "transfer" else {}
    if kind == "end" and reason == "spam":
        values = {"screened_as_spam": True}
    if values:
        async with line.open("member") as access:
            await access.session.execute(
                update(Call).where(Call.provider_call_id == call_id).values(**values)
            )


async def transfer_target(
    database: Database, dialled: str, call_id: str, *, emergency: bool
) -> str | None:
    """The owner's number, if the assistant asked to transfer this call and the answering rules
    still allow it now. Checked again here: the rules may have changed during the call."""
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return None
    async with CallerLine(database, tenant_id).open("member") as access:
        asked = await access.session.scalar(
            select(Call.id).where(
                Call.provider_call_id == call_id, Call.transfer_status == "requested"
            )
        )
        rules = await answering.get_rules(access)
        allowed = rules.transfers_now(await answering.open_now(access), emergency=emergency)
    return rules.transfer_number if asked and allowed else None


async def transfer_ended(database: Database, dialled: str, call_id: str, *, answered: bool) -> None:
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return
    async with database.tenant_session(tenant_id) as session:
        await session.execute(
            update(Call)
            .where(Call.provider_call_id == call_id, Call.transfer_status == "requested")
            .values(transfer_status="answered" if answered else "unanswered")
        )


async def is_blocked(database: Database, business: Business, caller: str) -> bool:
    async with CallerLine(database, business.tenant_id).open("member") as access:
        return caller in (await answering.get_rules(access)).blocked_numbers


async def call_ended(
    database: Database,
    dialled: str,
    *,
    call_id: str,
    failed: bool,
    seconds: int | None,
    summary_after: timedelta | None = None,
) -> None:
    """Twilio reported the end of the conversation. Works even if the business has since closed."""
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return
    async with database.tenant_session(tenant_id) as session:
        ended = (
            await session.execute(
                update(Call)
                .where(Call.provider_call_id == call_id, Call.ended_at.is_(None))
                .values(
                    status="failed" if failed else "completed",
                    ended_at=func.now(),
                    # Without a figure from Twilio, the whole call, from the first ring.
                    duration_seconds=seconds
                    if seconds is not None
                    else func.extract("epoch", func.now() - Call.created_at).cast(Integer),
                )
                .returning(Call.id, Call.owner_id)
            )
        ).first()
        # In the same transaction, so a call is never closed without its summary. The owner's
        # own calls get none: they were there.
        if ended and ended.owner_id is None:
            await outbox.enqueue_for_call(
                session,
                tenant_id,
                outbox.CALL_SUMMARY,
                ended.id,
                summary_after or outbox.SUMMARY_DELAY,
            )


async def add_words(access: Access, conversation_id: UUID, said: Sequence[tuple[str, str]]) -> None:
    """Stores what was said without Claude, as (role, text), after what is there already."""
    last = await access.session.scalar(
        select(func.max(Message.sequence)).where(Message.conversation_id == conversation_id)
    )
    access.session.add_all(
        Message(
            tenant_id=access.tenant_id,
            conversation_id=conversation_id,
            sequence=(last or 0) + number,
            role=role,
            content=[{"type": "text", "text": hide_card_numbers(text.replace("\x00", ""))}],
        )
        for number, (role, text) in enumerate(said, start=1)
    )


async def fell_back(
    line: OpensBusiness, call_id: str, conversation_id: UUID, said: Sequence[tuple[str, str]]
) -> None:
    """Claude failed during the call: the assistant's script takes a message instead."""
    async with line.open("member") as access:
        await access.session.execute(
            update(Call).where(Call.provider_call_id == call_id).values(fallback="message_mode")
        )
        await add_words(access, conversation_id, said)


async def message_words(
    line: OpensBusiness, conversation_id: UUID, said: Sequence[tuple[str, str]]
) -> None:
    async with line.open("member") as access:
        await add_words(access, conversation_id, said)


async def left_by_speech(
    database: Database, dialled: str, call_id: str, prompt: str, words: str
) -> None:
    """The message Twilio's speech recognition took after the live connection failed."""
    tenant_id = await owner_of(database, dialled)
    if tenant_id is None:
        return
    async with CallerLine(database, tenant_id).open("member") as access:
        call = await access.session.scalar(select(Call).where(Call.provider_call_id == call_id))
        if call is None:
            return
        if call.conversation_id is None:  # the live connection never opened
            conversation = Conversation(tenant_id=tenant_id, channel="phone")
            access.session.add(conversation)
            await access.session.flush()
            call.conversation_id = conversation.id
        call.fallback = "speech"
        await add_words(access, call.conversation_id, [("assistant", prompt), ("user", words)])


async def start_conversation(line: OpensBusiness) -> UUID:
    """With no member, or the owner on their own line. Never shown in anyone's chat list."""
    async with line.open("member") as access:
        conversation = Conversation(
            tenant_id=access.tenant_id, channel="phone", user_id=access.user_id
        )
        access.session.add(conversation)
        await access.session.flush()
        return conversation.id


ERASE_BATCH = 200


async def erase_expired_transcripts(database: Database) -> int:
    """Erase what callers said once each business's retention period has passed."""
    erased = 0
    while True:
        async with database.system_session() as session:
            count = int(
                await session.scalar(select(func.erase_expired_call_transcripts(ERASE_BATCH))) or 0
            )
        erased += count
        if count < ERASE_BATCH:
            break
    if erased:
        log.info("call_transcripts_erased", count=erased)
    return erased
