from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.fields import Input
from app.auth.tenancy import CurrentBusiness
from app.services import setup as service

router = APIRouter(prefix="/setup", tags=["setup"])


class SetupProgress(BaseModel):
    step: service.Step
    state: service.State = Field(
        description="not_included: the plan has no phone answering, so it isn't counted"
    )
    can_wait: bool


class Setup(BaseModel):
    steps: list[SetupProgress] = Field(description="In the order to show them")
    done: int
    total: int
    finished: bool = Field(description="The owner has finished. Steps can still be changed")


class SetupChoice(Input):
    choice: service.Choice = Field(
        description="done: the owner has looked at a step that starts with a usable choice. "
        "later: for a step that can wait"
    )


def present(found: service.Setup) -> Setup:
    return Setup(
        steps=[SetupProgress(**vars(s)) for s in found.steps],
        done=found.done,
        total=found.total,
        finished=found.finished,
    )


# The owner's, since the plan, the number and the permissions are.
@router.get("")
async def get_setup(current: CurrentBusiness) -> Setup:
    async with current.open("owner") as access:
        return present(await service.progress(access))


@router.put("/{step}")
async def choose(step: service.Step, body: SetupChoice, current: CurrentBusiness) -> Setup:
    async with current.open("owner") as access:
        return present(await service.choose(access, step, body.choice))
