"""Calls to customers. Owners and admins prepare them; only an owner approves one."""

from datetime import datetime, time
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.api.fields import ClockTime, Input, Question, phone
from app.auth import rate_limit
from app.auth.dependencies import AppSettings, Limiter
from app.auth.tenancy import CurrentBusiness
from app.dependencies import Resources
from app.services import call_consents, plans
from app.services import outbound_calls as service
from app.services.spending import Limits

router = APIRouter(prefix="/outbound-calls", tags=["outbound calls"])
Number = Annotated[str, AfterValidator(phone)]
How = Annotated[Question, Field(max_length=200)]
Objective = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=5, max_length=500, pattern=r"^[^\x00-\x08\x0e-\x1f]*$"
    ),
]


def _zone(value: str) -> str:
    if value not in call_consents.ZONES:
        raise ValueError("choose a time zone from the list")
    return value


class FromService(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CallingRules(FromService):
    starts_at: time
    ends_at: time
    weekends: bool
    daily_most: int


class CallingRulesInput(Input):
    starts_at: Annotated[ClockTime, Field(ge=time(8), description="8 AM at the earliest")]
    ends_at: Annotated[ClockTime, Field(le=time(20), description="8 PM at the latest")]
    weekends: bool
    daily_most: Annotated[int, Field(ge=1, le=50)]

    @model_validator(mode="after")
    def in_order(self) -> Self:
        if self.starts_at >= self.ends_at:
            raise ValueError("calls must start before they end")
        return self


class AgreedInput(Input):
    number: Number
    how: How = Field(description="How they agreed, for your record")
    timezone: Annotated[str, AfterValidator(_zone)] = Field(description="Where they are")
    confirmed: Literal[True] = Field(
        description="They agreed to calls from an AI assistant at this number"
    )
    again: bool = Field(
        False, description="They had asked for no calls and have agreed again since. Owners only"
    )


class NumberInput(Input):
    number: Number


class CallPerson(FromService):
    customer_id: UUID
    name: str | None
    number: str
    state: call_consents.State = Field(
        description="`removed`: by the business. `stopped`: they asked for no more calls"
    )
    how: str | None
    timezone: str | None
    agreed_at: datetime | None
    ended_at: datetime | None


class CallSubject(FromService):
    kind: Literal["appointment", "invoice"]
    id: UUID
    text: str


class OutboundCallInput(Input):
    customer_id: UUID
    number: Number
    purpose: service.Purpose
    objective: Objective | None = Field(
        None, description="What to ask or tell them. Needed for `information` and `other`"
    )
    appointment_id: UUID | None = None
    document_id: UUID | None = Field(None, description="The invoice, for `invoice`")
    not_selling: Literal[True] = Field(description="The call doesn't sell or advertise anything")


class CallApproval(Input):
    seen: str = Field(max_length=64, description="The call's `seen`, from when you looked at it")


class OutboundCall(BaseModel):
    id: UUID
    customer_id: UUID
    customer_name: str | None
    number: str
    purpose: service.Purpose
    objective: str | None
    about: str | None = Field(description="The invoice or appointment, from your records")
    status: service.Status
    reason: str | None = Field(
        description="Why it was missed, stopped, cancelled or failed, to show"
    )
    unheard: bool = Field(description="It was dialled, and nobody knows how it went")
    opening: str | None = Field(description="While it waits: the assistant's first words")
    problem: str | None = Field(description="While it waits: why it can't be made now")
    seen: str | None = Field(description="While it waits: send it back to approve this version")
    timezone: str | None
    due_at: datetime | None = Field(description="Once approved: when it is made")
    created_at: datetime
    dialled_at: datetime | None
    call_id: UUID | None = Field(description="In the call history, once someone answered")


class OutboundCalls(BaseModel):
    available: bool = Field(description="Whether this site makes calls to customers yet")
    practice: bool = Field(description="True where no real call is ever placed")
    included: bool = Field(description="Whether the business's plan has them")
    plans: list[str]
    line: str | None = Field(description="The number customers see. Null: there is none yet")
    rules: CallingRules
    timezones: list[str] = Field(description="Where a customer can be")
    calls: list[OutboundCall] = Field(description="Those to come first, then the latest 100")


def present(found: service.Described) -> OutboundCall:
    c = found.call
    problem = found.problem
    return OutboundCall.model_validate(
        {
            "id": c.id,
            "customer_id": c.customer_id,
            "customer_name": found.customer_name,
            "number": c.number,
            "purpose": c.purpose,
            "objective": c.objective,
            "about": found.about,
            "status": c.status,
            "reason": (service.PROBLEMS | service.ENDINGS).get(c.reason or ""),
            "unheard": found.unheard,
            "opening": found.opening,
            "problem": service.PROBLEMS[problem] if problem else None,
            "seen": found.seen,
            "timezone": found.timezone,
            "due_at": c.due_at,
            "created_at": c.created_at,
            "dialled_at": c.dialled_at,
            "call_id": c.call_id,
        }
    )


def _on(request: Request) -> dict[str, bool]:
    resources: Resources = request.app.state.resources
    return {"calls_on": resources.outbound, "plans_on": resources.billing is not None}


@router.get("")
async def list_outbound_calls(request: Request, current: CurrentBusiness) -> OutboundCalls:
    resources: Resources = request.app.state.resources
    async with current.open("admin") as access:
        has = await plans.includes(
            access.session, "outbound_calls", plans_on=resources.billing is not None
        )
        return OutboundCalls(
            available=resources.outbound,
            practice=resources.calls.name == "mock",
            included=has.allowed,
            plans=has.plans,
            line=await service.line(access),
            rules=CallingRules.model_validate(await service.rules(access)),
            timezones=list(call_consents.ZONES),
            calls=[present(c) for c in await service.listed(access, **_on(request))],
        )


@router.put("/rules")
async def set_calling_rules(body: CallingRulesInput, current: CurrentBusiness) -> CallingRules:
    """Owners only. Never outside 8 AM to 8 PM where the customer is."""
    async with current.open("owner") as access:
        return CallingRules.model_validate(await service.set_rules(access, **body.model_dump()))


@router.get("/people")
async def list_call_people(current: CurrentBusiness, q: str | None = None) -> list[CallPerson]:
    """Customers' phone numbers and what each agreed to, the first 500. `q` is part of a name or
    number."""
    async with current.open("admin") as access:
        return [CallPerson.model_validate(p) for p in await call_consents.people(access, q)]


@router.post("/people/agreed", status_code=204)
async def record_agreed_to_calls(body: AgreedInput, current: CurrentBusiness) -> None:
    """`409 asked_to_stop` for someone who asked for no calls, unless `again`."""
    async with current.open("admin") as access:
        await call_consents.record_agreed(
            access, body.number, body.how, body.timezone, again=body.again
        )


@router.post("/people/remove", status_code=204)
async def remove_from_calls(body: NumberInput, current: CurrentBusiness) -> None:
    """Works on any plan. Any call waiting for them is cancelled."""
    async with current.open("admin") as access:
        await call_consents.remove(access, body.number)


@router.get("/subjects")
async def list_call_subjects(customer_id: UUID, current: CurrentBusiness) -> list[CallSubject]:
    """What a call to this customer can be about: coming appointments and unpaid invoices."""
    async with current.open("admin") as access:
        return [CallSubject.model_validate(s) for s in await service.subjects(access, customer_id)]


@router.post("", status_code=201)
async def prepare_outbound_call(
    body: OutboundCallInput,
    request: Request,
    current: CurrentBusiness,
    settings: AppSettings,
    limiter: Limiter,
) -> OutboundCall:
    """For the owner to approve: nobody is called yet. Claude reads `objective` first, and
    `422 objective_selling` refuses anything that sells or advertises."""
    if body.objective:
        await limiter.hit(rate_limit.OUTBOUND_CHECK, str(current.tenant_id))
        async with current.open("admin") as access:  # not for a plan without calls
            has = await plans.includes(
                access.session, "outbound_calls", plans_on=_on(request)["plans_on"]
            )
        if not has.allowed:
            raise service.refused("plan")
        await service.check_objective(
            current,
            request.app.state.resources.model,
            Limits.from_settings(settings),
            body.objective,
        )
    async with current.open("admin") as access:
        made = await service.prepare(
            access,
            customer_id=body.customer_id,
            number=body.number,
            purpose=body.purpose,
            objective=body.objective,
            appointment_id=body.appointment_id,
            document_id=body.document_id,
            **_on(request),
        )
        return present(await service.get(access, made, **_on(request)))


@router.post("/{call_id}/approve")
async def approve_outbound_call(
    call_id: UUID, body: CallApproval, request: Request, current: CurrentBusiness
) -> OutboundCall:
    """Owners only. It is made now, or when calling hours next open where the customer is.
    `409 call_changed` if it isn't what `seen` came from."""
    async with current.open("owner") as access:
        await service.approve(access, call_id, body.seen, **_on(request))
        return present(await service.get(access, call_id, **_on(request)))


@router.post("/{call_id}/cancel", status_code=204)
async def cancel_outbound_call(call_id: UUID, current: CurrentBusiness) -> None:
    """Until it is dialled. Works on any plan."""
    async with current.open("admin") as access:
        await service.cancel(access, call_id)
