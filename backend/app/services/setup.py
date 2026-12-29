"""How far the owner is with setting up, on the guided page.

Most steps are judged by what is stored, so they can't say done when they aren't, and one done
elsewhere counts. For the few that start with a usable choice, such as the assistant's voice, the
owner says they have looked. Steps nobody has to do can be left for later.
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access
from app.errors import AppError
from app.models import (
    BusinessHours,
    BusinessProfile,
    CalendarConnection,
    Call,
    Faq,
    PhoneNumber,
    Service,
    SetupStep,
    Tenant,
)
from app.services import audit, plans

Step = Literal[
    "account",
    "email_confirmed",
    "business",
    "industry",
    "assistant",
    "voice",
    "hours",
    "services",
    "knowledge",
    "permissions",
    "plan",
    "number",
    "test_call",
    "customer_emails",
    "calendar",
    "finish",
]
Choice = Literal["done", "later"]
# not_included: the business's plan has no phone answering.
State = Literal["done", "to_do", "later", "not_included"]

# In the order shown. The brief's order, except that the plan comes before the number it pays for,
# and what can wait comes last.
STEPS: tuple[Step, ...] = Step.__args__  # type: ignore[attr-defined]
# The owner says so, having looked: these start with something that works.
LOOKED_AT: frozenset[Step] = frozenset(
    {"assistant", "voice", "permissions", "customer_emails", "finish"}
)
CAN_WAIT: frozenset[Step] = frozenset({"number", "test_call", "customer_emails", "calendar"})


@dataclass(frozen=True)
class Progress:
    step: Step
    state: State
    can_wait: bool


@dataclass(frozen=True)
class Setup:
    steps: list[Progress]

    @property
    def done(self) -> int:
        return sum(s.state == "done" for s in self.steps)

    @property
    def total(self) -> int:
        return sum(s.state != "not_included" for s in self.steps)

    @property
    def finished(self) -> bool:
        return self.steps[-1].state == "done"


async def progress(access: Access) -> Setup:
    session = access.session
    profile = (await session.scalars(select(BusinessProfile))).one()
    counts = (
        await session.execute(
            select(
                select(func.count()).select_from(BusinessHours).scalar_subquery(),
                select(func.count()).where(Service.active).scalar_subquery(),
                select(func.count()).where(Faq.active).scalar_subquery(),
                select(func.count()).where(PhoneNumber.status == "active").scalar_subquery(),
                select(func.count()).select_from(CalendarConnection).scalar_subquery(),
                select(func.count()).where(Call.direction == "inbound").scalar_subquery(),
            )
        )
    ).one()
    hours, services, answers, numbers, calendars, calls = counts
    found = await plans.current(session)
    standing = await plans.standing_of(session, found[1] if found else None)
    recorded: dict[Step, bool] = {
        "account": True,
        "email_confirmed": True,  # nobody gets this far without
        "business": bool(profile.description and (profile.phone or profile.email)),
        "industry": profile.industry_key is not None,
        "hours": hours > 0,
        "services": services > 0,
        "knowledge": answers > 0,
        "plan": standing in plans.WORKING,
        "number": numbers > 0,
        "test_call": numbers > 0 and calls > 0,
        "calendar": calendars > 0,
    }
    said = {
        row.step: row.choice
        for row in await session.execute(select(SetupStep.step, SetupStep.choice))
    }
    no_calls = found is not None and found[0].call_minutes == 0 and not numbers

    def state(step: Step) -> State:
        if recorded.get(step) or (step in LOOKED_AT and said.get(step) == "done"):
            return "done"
        if step in ("number", "test_call") and no_calls:
            return "not_included"
        return "later" if step in CAN_WAIT and said.get(step) == "later" else "to_do"

    return Setup([Progress(step, state(step), step in CAN_WAIT) for step in STEPS])


async def choose(access: Access, step: Step, choice: Choice) -> Setup:
    if step not in (LOOKED_AT if choice == "done" else CAN_WAIT):
        raise AppError(
            409,
            "step_not_done" if choice == "done" else "step_needed",
            "This step is done once its details are saved."
            if choice == "done"
            else "This step can't be left for later.",
        )
    if step == "finish":
        now = await progress(access)
        if any(s.state == "to_do" and not s.can_wait for s in now.steps[:-1]):
            raise AppError(409, "setup_unfinished", "Some steps are still to be done.")
        business = (await access.session.scalars(select(Tenant).with_for_update())).one()
        if business.status == "onboarding":
            business.status = "active"
        if not now.finished:
            audit.record(access, "business.finish_setup", target=access.tenant_id)
    await access.session.execute(
        insert(SetupStep)
        .values(tenant_id=access.tenant_id, step=step, choice=choice)
        .on_conflict_do_update(index_elements=["tenant_id", "step"], set_={"choice": choice})
    )
    return await progress(access)
