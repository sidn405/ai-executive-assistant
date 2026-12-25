"""How the business's calls are handled. Changed only by the owner: the transfer number rings
their own phone."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import AnsweringRules, PhoneNumber
from app.services import audit, lookups


@dataclass(frozen=True)
class Rules:
    transfer_number: str | None = None
    transfer_when: str = "never"
    after_hours: str = "answer"
    screen_spam: bool = True
    blocked_numbers: tuple[str, ...] = ()
    own_number: str | None = None
    forwarding: str = "none"  # none, all, unanswered
    assistant_numbers: tuple[str, ...] = ()  # the numbers that ring the assistant
    version: int = 0  # 0 until first saved

    @property
    def transfer_loops(self) -> bool:
        """Transfers would ring the assistant itself, or the number whose every call comes
        straight back here."""
        return self.transfer_number in self.assistant_numbers or (
            self.forwarding == "all" and self.transfer_number == self.own_number
        )

    def transfers_now(self, open_now: bool | None, *, emergency: bool = False) -> bool:
        """Whether a caller, with an emergency or without, may be put through to the owner at
        this moment."""
        if self.transfer_number is None or self.transfer_when == "never" or self.transfer_loops:
            return False
        if self.transfer_when == "emergency":
            return emergency
        return self.transfer_when == "always" or open_now is True


async def get_rules(access: Access) -> Rules:
    found = await access.session.scalar(select(AnsweringRules))
    if found is None:
        return Rules()
    return Rules(
        transfer_number=found.transfer_number,
        transfer_when=found.transfer_when,
        after_hours=found.after_hours,
        screen_spam=found.screen_spam,
        blocked_numbers=tuple(found.blocked_numbers),
        own_number=found.own_number,
        forwarding=found.forwarding,
        assistant_numbers=await _assistant_numbers(access),
        version=found.version,
    )


async def _assistant_numbers(access: Access) -> tuple[str, ...]:
    active = select(PhoneNumber.e164).where(PhoneNumber.status == "active")
    return tuple(await access.session.scalars(active))


async def update_rules(access: Access, *, version: int, values: dict[str, Any]) -> Rules:
    found = await access.session.scalar(select(AnsweringRules).with_for_update())
    if (found.version if found else 0) != version:
        raise AppError(
            409,
            "changed_elsewhere",
            "Someone else saved changes first. Reload the page to see them, then try again.",
        )
    if found is None:
        defaults = Rules()
        found = AnsweringRules(
            tenant_id=access.tenant_id,
            transfer_number=defaults.transfer_number,
            transfer_when=defaults.transfer_when,
            after_hours=defaults.after_hours,
            screen_spam=defaults.screen_spam,
            blocked_numbers=list(defaults.blocked_numbers),
            own_number=defaults.own_number,
            forwarding=defaults.forwarding,
        )
        access.session.add(found)
    for name, value in values.items():
        setattr(found, name, list(value) if name == "blocked_numbers" else value)
    if found.transfer_when != "never" and not found.transfer_number:
        raise AppError(
            422,
            "transfer_number_needed",
            "Add the number to transfer calls to, or turn off transfers.",
        )
    if found.transfer_when != "never" and found.transfer_number in await _assistant_numbers(access):
        raise AppError(
            422,
            "transfer_to_assistant",
            "Your phone number is set to your assistant's own number, so it would be calling "
            "itself. Enter the phone you want to answer, such as your cell phone.",
        )
    if found.forwarding != "none" and not found.own_number:
        raise AppError(422, "own_number_needed", "Add the number you forward to the assistant.")
    if (
        found.forwarding == "all"
        and found.transfer_when != "never"
        and found.transfer_number == found.own_number
    ):
        raise AppError(
            422,
            "transfer_loops",
            "Every call to that number comes to the assistant, so a transfer there would come "
            "straight back. Transfer to another phone, or turn off transfers.",
        )
    found.version = version + 1
    audit.record(access, "answering_rules.update", target=None, changes={"fields": sorted(values)})
    await access.session.flush()
    return await get_rules(access)


async def open_now(access: Access) -> bool | None:
    """True or false from the opening hours, or None if the owner has not set any."""
    facts = await lookups.business_hours(access)
    found = facts.get("open_now")
    return found if isinstance(found, bool) else None
