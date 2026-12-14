"""Runs the tools in `app/agents/tools.py`, after checking each call.

The model only proposes a call. The permission is read again for every call, so switching one
off takes effect in the middle of a conversation.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

import structlog
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from app.agents.tools import TOOLS
from app.auth.tenancy import Access
from app.integrations.ports import ToolDefinition
from app.services import lookups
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


@dataclass(frozen=True)
class Ability:
    description: str
    arguments: type[BaseModel]
    run: Callable[[Access, Any], Awaitable[Facts]]


@dataclass(frozen=True)
class Outcome:
    content: str
    is_error: bool = False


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
}


async def offered(access: Access) -> list[ToolDefinition]:
    """The tools to tell the model about: only those that may run."""
    modes = await get_permissions_by_key(access)
    return [
        ToolDefinition(key, ability.description, ability.arguments.model_json_schema())
        for key, ability in ABILITIES.items()
        if modes[key] == "allow"
    ]


async def run(access: Access, name: str, arguments: object) -> Outcome:
    ability = ABILITIES.get(name)
    if ability is None or name not in TOOLS:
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
    return Outcome(json.dumps(await ability.run(access, given), ensure_ascii=False))
