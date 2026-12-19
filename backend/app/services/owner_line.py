"""The owner's phone line: calls from their own phone, opened with a PIN.

Caller ID only decides whether to ask for the PIN, because it can be faked. The PIN is typed on
the keypad before any conversation starts, so it never reaches the assistant, a transcript or a
log. After MOST_WRONG wrong ones in a row the line stays locked until the owner sets a new PIN
in the dashboard: a short PIN must not be open to slow guessing.
"""

from dataclasses import dataclass
from itertools import pairwise
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import hash_password, verify_password
from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.models import AuditEntry, Call, Membership, OwnerLine, User
from app.services import audit
from app.services.calls import Business, CallerLine

log = structlog.get_logger()

MOST_WRONG = 5  # in a row, over any number of calls
TRIES_PER_CALL = 3
PIN_LENGTH = (6, 8)

ASK = {
    "en": "Hello. Enter your PIN, then press pound. To speak to the assistant as a caller "
    "would, just press pound.",
    "es": "Hola. Marque su PIN y luego la tecla numeral. Para hablar con el asistente como un "
    "cliente, marque solo la tecla numeral.",
}
ASK_AGAIN = {
    "en": "That PIN isn't right. Try again, then press pound.",
    "es": "Ese PIN no es correcto. Inténtelo de nuevo y marque la tecla numeral.",
}
WRONG = {
    "en": "That PIN isn't right. Goodbye.",
    "es": "Ese PIN no es correcto. Adiós.",
}
LOCKED = {
    "en": "This line is locked after too many wrong PINs. Set a new PIN in your dashboard, under "
    "Settings, Calls. Goodbye.",
    "es": "Esta línea está bloqueada por demasiados PIN incorrectos. Cree un PIN nuevo en su "
    "panel, en Ajustes, Llamadas. Adiós.",
}
TROUBLE = {
    "en": "Sorry, something went wrong on our side. Please use your dashboard. Goodbye.",
    "es": "Lo siento, algo falló de nuestro lado. Use su panel, por favor. Adiós.",
}


@dataclass(frozen=True)
class Line:
    phone: str | None = None
    wrong_tries: int = 0

    @property
    def locked(self) -> bool:
        return self.wrong_tries >= MOST_WRONG


# Setting it up, in the dashboard


async def get(access: Access) -> Line:
    found = await _mine(access)
    return Line(found.phone, found.wrong_tries) if found else Line()


async def save(access: Access, *, phone: str, pin: str) -> Line:
    """A new PIN also unlocks the line."""
    if problem := pin_problem(pin, phone):
        raise AppError(422, "weak_pin", problem)
    pin_hash = await hash_password(pin)
    taken = await access.session.scalar(
        select(OwnerLine.id).where(OwnerLine.phone == phone, OwnerLine.user_id != access.user_id)
    )
    if taken:
        raise AppError(409, "phone_in_use", "Another owner uses that phone for their line.")
    values = {"phone": phone, "pin_hash": pin_hash, "wrong_tries": 0}
    await access.session.execute(
        insert(OwnerLine)
        .values(tenant_id=access.tenant_id, user_id=access.user_id, **values)
        .on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_=values)
    )
    audit.record(access, "owner_line.update")
    return Line(phone)


async def remove(access: Access) -> None:
    found = await _mine(access)
    if found:
        await access.session.delete(found)
        audit.record(access, "owner_line.remove")


async def _mine(access: Access) -> OwnerLine | None:
    found: OwnerLine | None = await access.session.scalar(
        select(OwnerLine).where(OwnerLine.user_id == access.user_id)
    )
    return found


def pin_problem(pin: str, phone: str) -> str | None:
    """Why this PIN is too easy to guess, for the person choosing it."""
    if len(set(pin)) < 3:
        return "Use at least three different digits."
    steps = {(int(b) - int(a)) % 10 for a, b in pairwise(pin)}
    if steps in ({1}, {9}):
        return "Don't use digits in order, such as 123456."
    if pin in phone:
        return "Don't use part of your phone number."
    return None


# On a call


async def state(database: Database, business: Business, caller: str) -> Line | None:
    """The line this number opens, or None for an ordinary caller."""
    async with CallerLine(database, business.tenant_id).open("member") as access:
        found = await _active(access.session, caller)
    return Line(found.phone, found.wrong_tries) if found else None


async def _active(session: AsyncSession, caller: str) -> OwnerLine | None:
    """Only while its person is still an active owner."""
    found: OwnerLine | None = await session.scalar(
        select(OwnerLine)
        .join(Membership, Membership.user_id == OwnerLine.user_id)
        .join(User, User.id == OwnerLine.user_id)
        .where(
            OwnerLine.phone == caller,
            Membership.role == "owner",
            Membership.status == "active",
            User.status == "active",
        )
    )
    return found


async def check_pin(
    database: Database, business: Business, *, call_id: str, caller: str, pin: str, first: bool
) -> Literal["right", "wrong", "locked"]:
    """Checks one try, and opens the call to its owner if it is right.

    The try is counted before the PIN is compared, so many calls at once get no extra tries.
    `first` is False when the provider repeats a request: it gets the same answer, uncounted.
    """
    async with CallerLine(database, business.tenant_id).open("member") as access:
        line = await _active(access.session, caller)
        if line is None:
            return "wrong"
        line_id, user_id = line.id, line.user_id
        counted = (
            await access.session.execute(
                update(OwnerLine)
                .where(OwnerLine.id == line_id, OwnerLine.wrong_tries < MOST_WRONG)
                .values(wrong_tries=OwnerLine.wrong_tries + (1 if first else 0))
                .returning(OwnerLine.pin_hash, OwnerLine.wrong_tries)
                .execution_options(synchronize_session=False)
            )
        ).first()
    if counted is None:
        return "locked"
    pin_hash, tries = counted
    if not await verify_password(pin_hash, pin):
        locked = tries >= MOST_WRONG
        log.warning("owner_pin_wrong", tenant_id=business.tenant_id, locked=locked)
        if locked and first:
            await _note(database, business, user_id, "owner_line.lock", call_id)
        return "locked" if locked else "wrong"
    async with CallerLine(database, business.tenant_id).open("member") as access:
        # Not if the PIN was changed meanwhile: its count belongs to the new one.
        await access.session.execute(
            update(OwnerLine)
            .where(OwnerLine.id == line_id, OwnerLine.pin_hash == pin_hash)
            .values(wrong_tries=0)
        )
        await access.session.execute(
            insert(Call)
            .values(
                tenant_id=business.tenant_id,
                phone_number_id=business.phone_number_id,
                owner_id=user_id,
                provider_call_id=call_id,
                from_number=caller,
                transcript_expires_at=func.now()
                + func.make_interval(0, 0, 0, 0, 24 * business.transcript_days),
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "provider_call_id"])
        )
    if first:
        await _note(database, business, user_id, "owner_line.open", call_id)
    log.info("owner_line_opened", tenant_id=business.tenant_id)
    return "right"


async def _note(
    database: Database, business: Business, user_id: UUID, action: str, call_id: str
) -> None:
    opened = action == "owner_line.open"
    async with CallerLine(database, business.tenant_id).open("member") as access:
        access.session.add(
            AuditEntry(
                tenant_id=business.tenant_id,
                # A wrong PIN may not have been them.
                actor_type="user" if opened else "system",
                actor_id=user_id if opened else None,
                action=action,
                target_type="owner_line",
                request_id=call_id,
            )
        )
