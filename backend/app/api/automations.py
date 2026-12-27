"""Automations. Owners set them up; owners and admins see them and what they did."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator

from app.api.fields import ClockTime, EmailBody, Input, Name, OptionalText
from app.auth.tenancy import CurrentBusiness
from app.services import automations as service
from app.services.automation_events import Trigger

router = APIRouter(prefix="/automations", tags=["automations"])


class ScheduleTime(Input):
    """In the business's time zone."""

    every: service.Every
    at: ClockTime
    weekday: (
        Annotated[int, Field(ge=0, le=6, description="0 is Monday; only for `week`")] | None
    ) = None
    month_day: (
        Annotated[
            int,
            Field(ge=1, le=31, description="Only for `month`; the last day if it has fewer"),
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def _says_which_day(self) -> Self:
        if (self.every == "week") != (self.weekday is not None):
            raise ValueError("choose a day of the week for a weekly one, and only then")
        if (self.every == "month") != (self.month_day is not None):
            raise ValueError("choose a day of the month for a monthly one, and only then")
        return self


class AddTask(Input):
    action: Literal["add_task"]
    title: Name
    notes: OptionalText = None
    due_in_days: Annotated[int, Field(ge=0, le=365)] | None = None
    remind: bool = Field(False, description="Email a reminder at 9:00 on the day it is due")


class EmailCustomer(Input):
    action: Literal["email_customer"]
    subject: Name
    body: EmailBody
    mode: Literal["draft", "send"] = Field(
        "draft", description="`send`: goes without anyone checking it, up to an hourly limit"
    )


class DocumentService(Input):
    service_id: UUID
    quantity: Annotated[Decimal, Field(gt=0, le=99999, decimal_places=2)]


class PrepareDocument(Input):
    """Always a draft, at the prices stored when it is made."""

    action: Literal["prepare_document"]
    kind: Literal["quote", "invoice"]
    copy_quote: bool = Field(False, description="An invoice with an accepted quote's lines")
    lines: Annotated[list[DocumentService], Field(max_length=50)] = Field(default_factory=list)
    notes: OptionalText = None


Work = Annotated[AddTask | EmailCustomer | PrepareDocument, Field(discriminator="action")]


class AutomationInput(Input):
    name: Name
    enabled: bool = True
    trigger: Trigger
    wait_hours: Annotated[int, Field(ge=0, le=2160)] = Field(
        0, description="After what happened; after the due date for `invoice_unpaid`"
    )
    schedule: ScheduleTime | None = Field(None, description="Only for the `schedule` trigger")
    customer_id: UUID | None = Field(
        None, description="Who a scheduled email or document is for. Otherwise left out"
    )
    do: Work

    def wanted(self) -> service.Wanted:
        time = self.schedule
        return service.Wanted(
            name=self.name,
            enabled=self.enabled,
            trigger=self.trigger,
            wait_hours=self.wait_hours,
            schedule=service.Schedule(
                time.every,
                time.at,
                time.weekday,
                time.month_day,
            )
            if time
            else None,
            customer_id=self.customer_id,
            action=self.do.action,
            work=service.ACTIONS[self.do.action].model_validate(
                self.do.model_dump(exclude={"action"})
            ),
        )


class AutomationIdea(BaseModel):
    """One the owner may add as it is or change first."""

    name: str
    trigger: Trigger
    wait_hours: int
    schedule: ScheduleTime | None = None
    do: Annotated[AddTask | EmailCustomer, Field(discriminator="action")]


class Automation(BaseModel):
    id: UUID
    name: str
    enabled: bool
    trigger: Trigger
    wait_hours: int
    schedule: ScheduleTime | None
    next_run_at: datetime | None = Field(description="Only for one on a schedule that is on")
    customer_id: UUID | None
    customer_name: str | None
    do: Work
    created_at: datetime


class Automations(BaseModel):
    included: bool = Field(description="Whether the business's plan runs automations now")
    plans: list[str] = Field(description="Names of the plans that include them")
    mentions: dict[Trigger, list[str]] = Field(
        description="What an email or task may hold in braces, for each trigger"
    )
    suggestions: list[AutomationIdea] = Field(
        description="Ideas for the business's industry. None is saved until an owner adds it"
    )
    items: list[Automation]


class Run(BaseModel):
    id: UUID
    automation_id: UUID
    name: str
    action: service.Action
    status: service.RunStatus = Field(
        description="`skipped`: there was no longer a reason. `stopped`: too many automations "
        "in a row had set each other off"
    )
    note: str | None = Field(description="Why nothing was done")
    due_at: datetime
    finished_at: datetime | None
    customer_id: UUID | None
    customer_name: str | None
    made_id: UUID | None = Field(description="The task, email or document. It may be gone since")


def automation(row: service.AutomationRow) -> Automation:
    a = row.automation
    return Automation.model_validate(
        {
            "id": a.id,
            "name": a.name,
            "enabled": a.enabled,
            "trigger": a.trigger,
            "wait_hours": a.wait_hours,
            "schedule": {
                "every": a.every,
                "at": a.at_time,
                "weekday": a.weekday,
                "month_day": a.month_day,
            }
            if a.every
            else None,
            "next_run_at": a.next_run_at,
            "customer_id": a.customer_id,
            "customer_name": row.customer_name,
            "do": {"action": a.action, **row.work.model_dump()},
            "created_at": a.created_at,
        }
    )


def _plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


@router.get("")
async def list_automations(request: Request, current: CurrentBusiness) -> Automations:
    async with current.open("admin") as access:
        has = await service.included(access, plans_on=_plans_on(request))
        return Automations(
            included=has.allowed,
            plans=has.plans,
            mentions={trigger: list(names) for trigger, names in service.MENTIONS.items()},
            suggestions=[
                AutomationIdea.model_validate(s) for s in await service.suggestions(access)
            ],
            items=[automation(r) for r in await service.list_automations(access)],
        )


@router.post("", status_code=201)
async def create_automation(
    body: AutomationInput, request: Request, current: CurrentBusiness
) -> Automation:
    """Owners only. `402 plan_no_automations` on a plan without them; `409 too_many` past 20."""
    async with current.open("owner") as access:
        made = await service.create(access, body.wanted(), plans_on=_plans_on(request))
        return automation(await service.get_automation(access, made))


@router.get("/runs")
async def list_runs(current: CurrentBusiness, automation_id: UUID | None = None) -> list[Run]:
    """The latest 100, newest first, with those still waiting for their time."""
    async with current.open("admin") as access:
        return [
            Run(
                id=r.run.id,
                automation_id=r.run.automation_id,
                name=r.name,
                action=r.action,
                status=r.run.status,
                note=r.run.note,
                due_at=r.run.due_at,
                finished_at=r.run.finished_at,
                customer_id=r.run.customer_id,
                customer_name=r.customer_name,
                made_id=r.run.made_id,
            )
            for r in await service.list_runs(access, automation_id)
        ]


@router.put("/{automation_id}")
async def update_automation(
    automation_id: UUID, body: AutomationInput, request: Request, current: CurrentBusiness
) -> Automation:
    """Replaces it, except its trigger, which can't change (`422 trigger_fixed`)."""
    async with current.open("owner") as access:
        await service.update(access, automation_id, body.wanted(), plans_on=_plans_on(request))
        return automation(await service.get_automation(access, automation_id))


@router.delete("/{automation_id}", status_code=204)
async def delete_automation(automation_id: UUID, current: CurrentBusiness) -> None:
    """With its history. The tasks, emails and documents it made stay."""
    async with current.open("owner") as access:
        await service.delete(access, automation_id)
