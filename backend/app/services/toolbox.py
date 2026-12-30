"""Runs the tools in `app/agents/tools.py`, after checking each call.

The model only proposes a call. The permission is read again for every call, so switching one
off takes effect in the middle of a conversation.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import structlog
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import exists, select

from app.agents.instructions import Channel
from app.agents.tools import CALL_CONTROLS, CALL_TOOLS, OWNER_TOOLS, TOOLS
from app.auth.tenancy import Access
from app.integrations.ports import Embedder, ToolDefinition
from app.models import Call, CallConsent
from app.services import (
    answering,
    bookings,
    call_consents,
    customer_emails,
    knowledge_documents,
    lookups,
    outbound_calls,
    owner_tools,
    payment_link_drafts,
    quote_drafts,
)
from app.services.assistant import get_permissions_by_key, get_settings
from app.services.card_payments import PayLinks
from app.services.lookups import Facts

log = structlog.get_logger()
PHONE = ("phone", "outbound")  # calls with customers, whoever rang

Phrase = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern=r"^[^\x00]*$"),
]


class Nothing(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Transfer(Nothing):
    emergency: bool = False


class ServiceName(Nothing):
    service: Phrase


Size = Annotated[float, Field(gt=0, le=99_999)]


class PriceWanted(ServiceName):
    size: Size | None = None


class Search(Nothing):
    query: Phrase


class Ending(Nothing):
    reason: Literal["finished", "spam"]


class CallDetailsWanted(Nothing):
    speaking_with_customer: bool


class QuoteItem(ServiceName):
    quantity: Annotated[int, Field(ge=1, le=20)] = 1
    size: Size | None = None


class QuoteWanted(Nothing):
    items: Annotated[list[QuoteItem], Field(min_length=1, max_length=5)]
    notes: Phrase | None = None


class EmailWanted(Nothing):
    subject: Annotated[Phrase, Field(max_length=150)]
    body: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=3000, pattern=r"^[^\x00]*$"
        ),
    ]
    email: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^\S+$")]
        | None
    ) = None


class FreeTimesWanted(ServiceName):
    from_date: date | None = None


class Holding(ServiceName):
    start: Annotated[
        str,
        StringConstraints(strip_whitespace=True, pattern=r"^(\w+ )?\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"),
    ]
    notes: Phrase | None = None


class InvoiceToPay(Nothing):
    invoice: Annotated[Phrase, Field(max_length=30)] | None = None


Ref = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9a-f]{8}$")]
LocalTime = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^(\w+ )?\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"),
]


class DayWanted(Nothing):
    day: date | None = None


class NewTask(Nothing):
    title: Annotated[Phrase, Field(max_length=200)]
    due: LocalTime | None = None


class TaskDone(Nothing):
    ref: Ref


class ChangeWanted(TaskDone):
    change: owner_tools.Kind
    new_start: LocalTime | None = None


@dataclass(frozen=True)
class Context:
    """Known to the server, never taken from the model."""

    channel: Channel
    conversation_id: UUID | None
    now: datetime
    embedder: Embedder | None = None
    pay_links: PayLinks | None = None  # None: customers can't pay online

    @property
    def on_phone(self) -> bool:
        return self.channel in PHONE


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
    change: owner_tools.Change | None = None  # waits for the owner's key press


@dataclass(frozen=True)
class Ability:
    description: str
    arguments: type[BaseModel]
    run: Callable[[Access, Any, Context], Awaitable[Facts | Outcome]]
    # Runs under "ask" too, because all it does is wait for the owner's decision.
    waits_for_owner: bool = False


async def _transfer(access: Access, given: Transfer, _: Context) -> Outcome:
    rules = await answering.get_rules(access)
    open_now = await answering.open_now(access)
    if not rules.transfers_now(open_now, emergency=given.emergency):
        if rules.transfers_now(open_now, emergency=True):
            return Outcome(
                "The owner takes calls only in an emergency. Offer to take a message.",
                is_error=True,
            )
        return Outcome(
            "Transfers are not available right now. Offer to take a message.", is_error=True
        )
    return Outcome(
        json.dumps(
            {
                "result": "The call goes to the owner's phone once you finish speaking. "
                "Say one short sentence telling the caller you are putting them through."
                + (
                    " If someone may be in danger and you have not said so yet, first tell them "
                    "to contact the local emergency services."
                    if given.emergency
                    else ""
                )
            }
        ),
        action=CallAction("transfer", "emergency" if given.emergency else None),
    )


async def _end(access: Access, given: Ending, context: Context) -> Outcome:
    if context.channel == "outbound":  # we rang them: they are never spam
        given = Ending(reason="finished")
    if given.reason == "spam" and not (await answering.get_rules(access)).screen_spam:
        return Outcome("Spam screening is off. Take a message instead.", is_error=True)
    return Outcome(
        json.dumps({"result": "The call ends once you finish speaking. Say a short goodbye."}),
        action=CallAction("end", given.reason),
    )


async def _faqs(access: Access, query: str) -> Facts:
    """Leads on to the owner's documents, if there are any: "not on record" here would otherwise
    end the search before they were tried."""
    found = await lookups.faqs(access, query)
    allowed = (await get_permissions_by_key(access))["search_documents"] == "allow"
    if allowed and await knowledge_documents.active_titles(access):
        found["if_these_do_not_answer_it"] = "Try search_documents before you say so."
    return found


ABILITIES = {
    "get_business_info": Ability(
        "Contact details, address, areas served, and the policies on appointments, cancellations, "
        "refunds and payment.",
        Nothing,
        lambda access, _, __: lookups.business_info(access),
    ),
    "get_business_hours": Ability(
        "The current local time, whether the business is open now, its weekly opening hours and "
        "its upcoming closures. Use it for any question about days or times.",
        Nothing,
        lambda access, _, __: lookups.business_hours(access),
    ),
    "list_services": Ability(
        "The services offered, with descriptions and usual length. It does not include prices.",
        Nothing,
        lambda access, _, __: lookups.services(access),
    ),
    "get_service_price": Ability(
        "The approved price of one service. `service` is its name as given by list_services. "
        "This is the only source of prices. Some are priced by size (per square foot, room "
        "and so on): ask the caller the size in that unit and give it as `size` to get the "
        "price of their job. Never work a price out yourself.",
        PriceWanted,
        lambda access, given, _: lookups.service_price(access, given.service, given.size),
    ),
    "search_faqs": Ability(
        "Searches the owner's answers to common questions. If nothing matches, it lists the "
        "questions that have answers.",
        Search,
        lambda access, given, _: _faqs(access, given.query),
    ),
    "search_documents": Ability(
        "Searches the documents the owner uploaded (handbooks, guides, policies) for passages "
        "about the question. Use it when the answers to common questions don't cover it. Each "
        "passage names its document and page.",
        Search,
        lambda access, given, context: lookups.documents(access, given.query, context.embedder),
    ),
    "find_free_times": Ability(
        "Free start times for one service, from from_date (YYYY-MM-DD, the business's local "
        "date; today if left out) over the next week. `service` is its name as given by "
        "list_services. Offer only times it gives.",
        FreeTimesWanted,
        lambda access, given, context: bookings.free_times(
            access, given.service, given.from_date, context.now
        ),
    ),
    "hold_appointment": Ability(
        "Holds one time that find_free_times gave, for the caller, until the owner approves or "
        "declines it. `start` is that date and time as given. It is not a confirmed booking: "
        "tell the caller the owner will confirm. Use it only after the caller chose the time.",
        Holding,
        lambda access, given, context: bookings.hold(
            access,
            given.service,
            given.start,
            given.notes,
            phone=context.on_phone,
            conversation_id=context.conversation_id,
            now=context.now,
        ),
        waits_for_owner=True,
    ),
    "draft_quote": Ability(
        "Drafts a quote for the caller from stored prices, for the owner to check and send. "
        "`items` are services by their names from list_services, each with a quantity (hours, "
        "for an hourly service), or for a service priced by size, the `size` the caller gave in "
        "its unit. Use it only when the caller asks for a quote. It is a draft: "
        "tell the caller the owner will check it and send the quote; agree no price.",
        QuoteWanted,
        lambda access, given, context: quote_drafts.draft(
            access,
            [(item.service, item.quantity, item.size) for item in given.items],
            given.notes,
            phone=context.on_phone,
            conversation_id=context.conversation_id,
        ),
        waits_for_owner=True,
    ),
    "draft_email": Ability(
        "Drafts an email to the caller, for the owner to check and send, when the caller asks to "
        "be emailed something. Write only what the tools gave you: no price, time or promise "
        "they didn't. `email` is an address the caller spelled out; leave it out to use the one "
        "on record. It is a draft: tell the caller the owner will check it and send it.",
        EmailWanted,
        lambda access, given, context: customer_emails.draft_from_call(
            access,
            given.subject,
            given.body,
            given.email,
            phone=context.on_phone,
            conversation_id=context.conversation_id,
        ),
        waits_for_owner=True,
    ),
    "draft_payment_link": Ability(
        "When the caller wants to pay an invoice: drafts an email with a secure payment link, for "
        "the owner to check and send to the address on the caller's record. `invoice` is the "
        "number on the invoice, if they gave it. It takes no payment, and says nothing about the "
        "amount. Never take a card number yourself.",
        InvoiceToPay,
        lambda access, given, context: payment_link_drafts.draft(
            access,
            given.invoice,
            context.pay_links,
            phone=context.on_phone,
            conversation_id=context.conversation_id,
        ),
        waits_for_owner=True,
    ),
    "transfer_call": Ability(
        "Puts the caller through to the owner's phone after your reply. Use it only as "
        "transfers_available_now in call_handling allows: yes, when the caller asks for the "
        "owner or a person; only_in_an_emergency, when the caller has an emergency. Set "
        "`emergency` to true only if what the caller described is one. "
        "If the owner does not answer, the call comes back to you.",
        Transfer,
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


async def _propose(access: Access, given: ChangeWanted, context: Context) -> Outcome:
    language = (await get_settings(access)).assistant.language.split("-")[0]
    found = await owner_tools.propose(
        access, given.ref, given.change, given.new_start, context.now, language
    )
    if not isinstance(found, owner_tools.Change):
        return Outcome(json.dumps(found))
    return Outcome(
        json.dumps(
            {
                "proposed": True,
                "result": "Nothing has changed yet. As soon as you finish speaking, the phone "
                "system reads the change out and asks the owner to press 1. Say only a few "
                "words, such as: Here is the change.",
            }
        ),
        change=found,
    )


async def _owner_ends(_: Access, __: Nothing, ___: Context) -> Outcome:
    return Outcome(
        json.dumps({"result": "The call ends once you finish speaking. Say a short goodbye."}),
        action=CallAction("end", "finished"),
    )


OWNER_ABILITIES = {
    "owner_day": Ability(
        "One day's appointments, confirmed and held, and the tasks due; for today, overdue "
        "tasks too. `day` is YYYY-MM-DD, today if left out.",
        DayWanted,
        lambda access, given, context: owner_tools.day(access, given.day, context.now),
    ),
    "owner_find_appointments": Ability(
        "Upcoming appointments whose customer or title has these words, such as a first name.",
        Search,
        lambda access, given, context: owner_tools.find_appointments(
            access, given.query, context.now
        ),
    ),
    "owner_waiting": Ability(
        "Everything waiting for the owner's decision: held appointments, requests from calls "
        "and quotes to check.",
        Nothing,
        lambda access, _, context: owner_tools.waiting(access, context.now),
    ),
    "owner_recent_calls": Ability(
        "Who called in the last seven days, what about, and any message they left.",
        Nothing,
        lambda access, _, context: owner_tools.recent_calls(access, context.now),
    ),
    "owner_free_times": Ability(
        "Free start times for one service, from from_date (YYYY-MM-DD; today if left out) over "
        "the next week. If the service name is not found, the result lists the names.",
        FreeTimesWanted,
        lambda access, given, context: bookings.free_times(
            access, given.service, given.from_date, context.now
        ),
    ),
    "owner_add_task": Ability(
        "Adds a task to the owner's list. `due` is YYYY-MM-DD HH:MM in the business's time zone; "
        "leave it out if they gave no time.",
        NewTask,
        lambda access, given, context: owner_tools.add_task(
            access, given.title, given.due, context.now
        ),
    ),
    "owner_finish_task": Ability(
        "Marks one task as done. `ref` is from owner_day.",
        TaskDone,
        lambda access, given, context: owner_tools.finish_task(access, given.ref, context.now),
    ),
    "owner_propose_change": Ability(
        "Proposes moving, cancelling, approving or declining one appointment. `ref` is from a "
        "lookup. For a move, `new_start` is YYYY-MM-DD HH:MM in the business's time zone. "
        "Nothing changes until the owner presses 1.",
        ChangeWanted,
        _propose,
    ),
    "owner_end_call": Ability(
        "Hangs up after your reply, once the owner has said goodbye.", Nothing, _owner_ends
    ),
}


async def _stop_calls(access: Access, _: Nothing, context: Context) -> Facts:
    number = await access.session.scalar(
        select(Call.from_number).where(Call.conversation_id == context.conversation_id)
    )
    if number is None:
        return {"done": False, "note": "Their number is withheld. Take it down for the owner."}
    await call_consents.customer_stops(access, number)
    return {
        "done": True,
        "result": "This number gets no more calls from the assistant. Tell them so, and say "
        "goodbye if there is nothing else.",
    }


CALL_ABILITIES = {
    "stop_calls": Ability(
        "Takes the number on this call off the list of those the business's assistant may ring. "
        "Use it at once when the person says they want no more calls.",
        Nothing,
        _stop_calls,
    ),
    "get_call_details": Ability(
        "Who this call is to and the facts it is about, from the records. Set "
        "speaking_with_customer to true only after the person said they are the customer.",
        CallDetailsWanted,
        lambda access, given, context: outbound_calls.details(
            access,
            context.conversation_id,
            speaking_with_customer=given.speaking_with_customer,
        ),
    ),
}


def _definition(key: str, ability: Ability) -> ToolDefinition:
    return ToolDefinition(key, ability.description, ability.arguments.model_json_schema())


def _on_calls(name: str, channel: Channel) -> bool:
    return channel == "outbound" or (channel == "phone" and name == "stop_calls")


async def offered(
    access: Access, channel: Channel = "dashboard", pay_links: PayLinks | None = None
) -> list[ToolDefinition]:
    """The tools to tell the model about: only those that may run."""
    if channel == "owner":
        return [_definition(key, ability) for key, ability in OWNER_ABILITIES.items()]
    modes = await get_permissions_by_key(access)
    tools = [
        _definition(key, ability)
        for key, ability in ABILITIES.items()
        if _runs(ability, modes[key])
        and (channel in PHONE or key not in CALL_CONTROLS)
        and (pay_links is not None or key != "draft_payment_link")
    ]
    # Someone who calls in can ask for it too, at a business that has ever called anyone.
    if channel == "outbound" or (
        channel == "phone"
        and await access.session.scalar(select(exists().select_from(CallConsent)))
    ):
        tools += [_definition(k, a) for k, a in CALL_ABILITIES.items() if _on_calls(k, channel)]
    return tools


def _runs(ability: Ability, mode: str) -> bool:
    return mode == "allow" or (mode == "ask" and ability.waits_for_owner)


async def run(
    access: Access,
    name: str,
    arguments: object,
    channel: Channel = "dashboard",
    conversation_id: UUID | None = None,
    embedder: Embedder | None = None,
    pay_links: PayLinks | None = None,
) -> Outcome:
    if channel == "owner":
        # Checked again on every call, like a permission: they may no longer be an owner.
        ability = OWNER_ABILITIES.get(name) if access.role == "owner" else None
        known = ability is not None and name in OWNER_TOOLS
    elif name in CALL_TOOLS:
        ability, known = CALL_ABILITIES.get(name), _on_calls(name, channel)
    else:
        ability = ABILITIES.get(name)
        known = name in TOOLS and (name not in CALL_CONTROLS or channel in PHONE)
    if ability is None or not known:
        return Outcome("There is no such tool.", is_error=True)
    # Under "ask" only tools whose whole effect is to wait for the owner's decision run.
    chosen = channel != "owner" and name not in CALL_TOOLS
    if chosen and not _runs(ability, (await get_permissions_by_key(access))[name]):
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
    context = Context(channel, conversation_id, datetime.now(UTC), embedder, pay_links)
    result = await ability.run(access, given, context)
    if isinstance(result, Outcome):
        return result
    return Outcome(json.dumps(result, ensure_ascii=False))
