from datetime import date
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.api.conversations import Conversation
from app.api.payments import MaybeProvider
from app.auth.dependencies import AppSettings
from app.auth.tenancy import CurrentBusiness
from app.services import dashboard as service
from app.services.spending import Limits

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


class FromService(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Knowledge(FromService):
    services: int
    prices: int = Field(description="Services whose price the assistant may give")
    answers: int
    suggestions: int = Field(description="Services and questions that are switched off")
    has_hours: bool
    has_contact: bool


class Spending(FromService):
    used_micros: int = Field(description="Millionths of a US dollar, for the current UTC day")
    limit_micros: int


class Tasks(FromService):
    open: int
    overdue: int = Field(description="Open and past their due time")
    due_today: int = Field(description="Open, due later today in the business's time zone")


class Appointments(FromService):
    waiting: int = Field(description="Held by the assistant and not yet decided, still to come")
    today: int = Field(description="Confirmed, later today in the business's time zone")
    next_7_days: int = Field(description="Confirmed, from now to seven days ahead")


class Amount(FromService):
    currency: str
    cents: int


class Invoices(FromService):
    outstanding: int = Field(description="Issued and not yet marked paid or void")
    overdue: int = Field(description="Outstanding and past due, in the business's time zone")
    outstanding_amounts: list[Amount] = Field(description="One per currency, never added up")
    paid_last_30_days: list[Amount] = Field(
        description="Invoices you marked paid yourself. Not counted as revenue"
    )
    received_last_30_days: list[Amount] | None = Field(
        description="Revenue: paid by card, less refunds and disputed payments, before fees. Null "
        "while the site takes no card payments. With test payments, not real money"
    )
    card_payments: Literal["off", "mock", "test", "live"] = "off"
    quotes_to_check: int = Field(description="Drafted by the assistant, still drafts")


class Leads(FromService):
    open: int = Field(description="New, contacted or quoted")
    estimated_value_cents: int = Field(
        description="The owner's own estimates for open leads that have one. Never revenue"
    )
    without_estimate: int
    won_last_30_days: int


class Calls(FromService):
    today: int = Field(description="Calls since midnight, in the business's time zone")
    completed: int
    failed: int = Field(description="Ended by a technical problem")
    spam: int = Field(description="Ended as sales calls or recorded messages")
    minutes: int
    new_customers: int
    awaiting_decision: int = Field(description="Pending approval requests, from any day")


class BriefingEntry(FromService):
    when: str = Field(description="In the business's time zone, ready to show")
    title: str
    customer: str | None


class BriefingItems(FromService):
    entries: list[BriefingEntry] = Field(description="The first 20")
    total: int


class Briefing(FromService):
    """The same as the owners' morning email, as it stands now."""

    day: date = Field(description="Today, in the business's time zone")
    appointments: BriefingItems = Field(description="Confirmed, at any time today")
    overdue: BriefingItems
    due_today: BriefingItems = Field(description="Tasks due later today")
    calls: int = Field(description="In the last 24 hours, like the four figures after it")
    messages: int
    new_customers: int
    silent: int
    spam: int
    held: int = Field(description="Appointment times held for callers, to approve or decline")
    requests: int = Field(description="Requests from calls waiting for a decision")
    quotes: int = Field(description="Drafted by the assistant, still drafts")
    orders: int = Field(description="Orders to suppliers waiting for approval")
    calls_to_approve: int = Field(description="Calls to customers waiting for approval")


class DashboardSummary(FromService):
    opening: service.Opening
    knowledge: Knowledge
    conversations_today: int = Field(description="The reader's own, in the business's time zone")
    recent_conversations: list[Conversation]
    spending: Spending | None = Field(description="Null for members")
    calls: Calls | None = Field(description="Null for members")
    leads: Leads | None = Field(description="Null for members")
    tasks: Tasks | None = Field(description="Null for members")
    appointments: Appointments | None = Field(description="Null for members")
    invoices: Invoices | None = Field(description="Null for members")
    briefing: Briefing | None = Field(description="Null for members")


@router.get("/summary")
async def get_summary(
    current: CurrentBusiness, settings: AppSettings, cards: MaybeProvider
) -> DashboardSummary:
    async with current.open("member") as access:
        mode = cards.mode if cards else None
        found = await service.summary(access, Limits.from_settings(settings), card_mode=mode)
        summary = DashboardSummary.model_validate(found)
        if summary.invoices and mode:
            summary.invoices.card_payments = mode
        return summary
