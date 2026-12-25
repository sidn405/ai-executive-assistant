from typing import Annotated, ClassVar, Literal

from fastapi import APIRouter
from pydantic import AfterValidator, BaseModel, Field

from app.api.fields import Changes, OptionalPhone, phone
from app.auth.tenancy import CurrentBusiness
from app.services import answering as service

router = APIRouter(prefix="/answering-rules", tags=["calls"])

TransferWhen = Literal["never", "emergency", "open_hours", "always"]
AfterHours = Literal["answer", "message_only"]
Forwarding = Literal["none", "all", "unanswered"]
Phone = Annotated[str, AfterValidator(phone)]


class AnsweringRules(BaseModel):
    transfer_number: str | None = Field(description="The owner's phone, in E.164")
    transfer_when: TransferWhen = Field(
        description="emergency: at any hour, but only when the caller has an emergency"
    )
    after_hours: AfterHours
    screen_spam: bool
    blocked_numbers: list[str]
    own_number: str | None = Field(description="The business's existing number, in E.164")
    forwarding: Forwarding = Field(
        description="How the existing number reaches the assistant: not at all, every call, "
        "or calls the owner doesn't answer (forwarded by their carrier)"
    )
    version: int = Field(description="0 until first saved")


class AnsweringChanges(Changes):
    not_null: ClassVar = frozenset(
        {"transfer_when", "after_hours", "screen_spam", "blocked_numbers", "forwarding"}
    )

    version: int = Field(description="The version these changes were made to")
    transfer_number: OptionalPhone = None
    transfer_when: TransferWhen | None = None
    after_hours: AfterHours | None = None
    screen_spam: bool | None = None
    blocked_numbers: Annotated[list[Phone], Field(max_length=200)] | None = None
    own_number: OptionalPhone = None
    forwarding: Forwarding | None = None


def present(rules: service.Rules) -> AnsweringRules:
    return AnsweringRules(
        transfer_number=rules.transfer_number,
        transfer_when=rules.transfer_when,
        after_hours=rules.after_hours,
        screen_spam=rules.screen_spam,
        blocked_numbers=list(rules.blocked_numbers),
        own_number=rules.own_number,
        forwarding=rules.forwarding,
        version=rules.version,
    )


# Only the owner: the transfer number is their own phone, and the rules decide who reaches it.
@router.get("")
async def get_rules(current: CurrentBusiness) -> AnsweringRules:
    async with current.open("owner") as access:
        return present(await service.get_rules(access))


@router.patch("")
async def update_rules(body: AnsweringChanges, current: CurrentBusiness) -> AnsweringRules:
    values = body.sent()
    values.pop("version")
    if "blocked_numbers" in values:
        values["blocked_numbers"] = sorted(set(values["blocked_numbers"]))
    async with current.open("owner") as access:
        return present(await service.update_rules(access, version=body.version, values=values))
