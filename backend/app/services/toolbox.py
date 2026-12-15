"""Runs the tools in `app/agents/tools.py`, after checking each call.

The model only proposes a call. The permission is read again for every call, so switching one
off takes effect in the middle of a conversation.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from app.agents.instructions import Channel
from app.agents.tools import CALL_CONTROLS, TOOLS
from app.auth.tenancy import Access
from app.integrations.ports import ToolDefinition
from app.services import answering, lookups
from app.services.assistant import get_permissions_by_key
from app.services.lookups import Facts

log = structlog.get_logger()

Phrase = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern=r"^[^\x00]*$"),
]


class Nothing(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServiceName(Nothing):
    service: Phrase


class Search(Nothing):
    query: Phrase


class Ending(Nothing):
    reason: Literal["finished", "spam"]


@dataclass(frozen=True)
class CallAction:
    """What happens to the phone call once the reply has been spoken."""

    kind: Literal["transfer", "end"]
    reason: str | None = None


@dataclass(frozen=True)
class Outcome:
    content: str
    is_error: bool = False
    action: CallAction | None = None


@dataclass(frozen=True)
class Ability:
    description: str
    arguments: type[BaseModel]
    run: Callable[[Access, Any], Awaitable[Facts | Outcome]]


async def _transfer(access: Access, _: Nothing) -> Outcome:
    rules = await answering.get_rules(access)
    if not rules.transfers_now(await answering.open_now(access)):
        return Outcome(
            "Transfers are not available right now. Offer to take a message.", is_error=True
        )
    return Outcome(
        json.dumps(
            {
                "result": "The call goes to the owner's phone once you finish speaking. "
                "Say one short sentence telling the caller you are putting them through."
            }
        ),
        action=CallAction("transfer"),
    )


async def _end(access: Access, given: Ending) -> Outcome:
    if given.reason == "spam" and not (await answering.get_rules(access)).screen_spam:
        return Outcome("Spam screening is off. Take a message instead.", is_error=True)
    return Outcome(
        json.dumps({"result": "The call ends once you finish speaking. Say a short goodbye."}),
        action=CallAction("end", given.reason),
    )


ABILITIES = {
    "get_business_info": Ability(
        "Contact details, address, areas served, and the policies on appointments, cancellations, "
        "refunds and payment.",
        Nothing,
        lambda access, _: lookups.business_info(access),
    ),
    "get_business_hours": Ability(
        "The current local time, whether the business is open now, its weekly opening hours and "
        "its upcoming closures. Use it for any question about days or times.",
        Nothing,
        lambda access, _: lookups.business_hours(access),
    ),
    "list_services": Ability(
        "The services offered, with descriptions and usual length. It does not include prices.",
        Nothing,
        lambda access, _: lookups.services(access),
    ),
    "get_service_price": Ability(
        "The approved price of one service. `service` is its name as given by list_services. "
        "This is the only source of prices.",
        ServiceName,
        lambda access, given: lookups.service_price(access, given.service),
    ),
    "search_faqs": Ability(
        "Searches the owner's answers to common questions. If nothing matches, it lists the "
        "questions that have answers.",
        Search,
        lambda access, given: lookups.faqs(access, given.query),
    ),
    "transfer_call": Ability(
        "Puts the caller through to the owner's phone after your reply. Use it only when the "
        "caller asks for the owner or a person and call_handling says transfers are available. "
        "If the owner does not answer, the call comes back to you.",
        Nothing,
        _transfer,
    ),
    "end_call": Ability(
        "Hangs up after your reply. reason=finished once the caller has said goodbye; "
        "reason=spam only for a recorded message or someone selling to the business. When "
        "unsure, it is not spam.",
        Ending,
        _end,
    ),
}


async def offered(access: Access, channel: Channel = "dashboard") -> list[ToolDefinition]:
    """The tools to tell the model about: only those that may run."""
    modes = await get_permissions_by_key(access)
    return [
        ToolDefinition(key, ability.description, ability.arguments.model_json_schema())
        for key, ability in ABILITIES.items()
        if modes[key] == "allow" and (channel == "phone" or key not in CALL_CONTROLS)
    ]


async def run(
    access: Access, name: str, arguments: object, channel: Channel = "dashboard"
) -> Outcome:
    ability = ABILITIES.get(name)
    if ability is None or name not in TOOLS or (name in CALL_CONTROLS and channel != "phone"):
        return Outcome("There is no such tool.", is_error=True)
    # "ask" does not run either. Approval requests arrive with the first tool that needs them.
    if (await get_permissions_by_key(access))[name] != "allow":
        log.info("tool_refused", tool=name)
        return Outcome(
            "The owner has not allowed this. Say you need to check with the owner.", is_error=True
        )
    try:
        given = ability.arguments.model_validate(arguments)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in error.errors()
        )
        return Outcome(f"Invalid input. {problems}", is_error=True)
    log.info("tool_run", tool=name)
    result = await ability.run(access, given)
    if isinstance(result, Outcome):
        return result
    return Outcome(json.dumps(result, ensure_ascii=False))
