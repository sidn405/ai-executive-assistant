"""Tasks and reminders. Owners and admins only: tasks from calls name callers."""

from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import AfterValidator, BaseModel, Field

from app.api.fields import Changes, Input, Name, OptionalText
from app.auth.tenancy import CurrentBusiness
from app.services import tasks as service


def _with_zone(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("include the time zone, as in 2027-01-08T09:00:00-06:00")
    return value


Moment = Annotated[datetime, AfterValidator(_with_zone)]


class Task(BaseModel):
    id: UUID
    title: str
    notes: str | None
    customer_id: UUID | None
    customer_name: str | None
    call_id: UUID | None = Field(description="The call it came from, if any")
    source: Literal["call", "manual"]
    due_at: datetime | None
    remind_at: datetime | None = Field(description="When one reminder email is sent")
    reminded_at: datetime | None = Field(description="When it was sent")
    done_at: datetime | None
    created_at: datetime


class NewTask(Input):
    title: Name
    notes: OptionalText = None
    due_at: Moment | None = None
    remind_at: Moment | None = None
    customer_id: UUID | None = None


class TaskChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"title", "done"})
    title: Name | None = None
    notes: OptionalText = None
    due_at: Moment | None = None
    remind_at: Moment | None = None
    done: bool | None = None


def task(row: service.TaskRow) -> Task:
    t = row.task
    return Task(
        id=t.id,
        title=t.title,
        notes=t.notes,
        customer_id=t.customer_id,
        customer_name=row.customer_name,
        call_id=t.call_id,
        source=t.source,
        due_at=t.due_at,
        remind_at=t.remind_at,
        reminded_at=t.reminded_at,
        done_at=t.done_at,
        created_at=t.created_at,
    )


router = APIRouter(tags=["tasks"])


@router.get("/tasks")
async def list_tasks(
    current: CurrentBusiness, status: service.Status = "open", customer_id: UUID | None = None
) -> list[Task]:
    """Open ones by due time, then those with none; done ones newest first. Up to 500."""
    async with current.open("admin") as access:
        return [task(r) for r in await service.list_tasks(access, status, customer_id)]


@router.post("/tasks", status_code=201)
async def create_task(body: NewTask, current: CurrentBusiness) -> Task:
    """`422 reminder_in_past` for a reminder time that has passed."""
    async with current.open("admin") as access:
        task_id = await service.create(access, **body.model_dump(), now=datetime.now(UTC))
        return task(await service.get_task(access, task_id))


@router.patch("/tasks/{task_id}")
async def update_task(task_id: UUID, body: TaskChanges, current: CurrentBusiness) -> Task:
    """A new reminder time gets its own reminder; `null` stops it. `done` marks it done or
    open again."""
    async with current.open("admin") as access:
        await service.update(access, task_id, body.sent(), datetime.now(UTC))
        return task(await service.get_task(access, task_id))


@router.delete("/tasks/{task_id}", status_code=204)
async def delete_task(task_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await service.delete(access, task_id)
