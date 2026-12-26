"""What the Zapier app asks for, with a business's key instead of a signed-in browser. The key
decides the business: nothing in a request can name another."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.fields import (
    Input,
    Moment,
    Name,
    OptionalEmail,
    OptionalPhone,
    OptionalText,
)
from app.auth import rate_limit
from app.auth.dependencies import AppDatabase, Limiter
from app.auth.tenancy import Access
from app.errors import AppError
from app.services import zapier as service
from app.services.integration_events import ZapierEvent


async def _holder(request: Request, database: AppDatabase, limiter: Limiter) -> service.KeyHolder:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or request.app.state.resources.zapier is None:
        key = ""
    holder = await service.key_holder(
        database, key.strip(), getattr(request.state, "request_id", None)
    )
    await limiter.hit(rate_limit.ZAPIER, str(holder.tenant_id))
    return holder


Holder = Annotated[service.KeyHolder, Depends(_holder)]
router = APIRouter(prefix="/zapier", tags=["zapier"])


class Me(BaseModel):
    id: UUID
    name: str


class HookInput(Input):
    event: ZapierEvent
    target_url: Annotated[str, Field(max_length=1000)]


class Hook(BaseModel):
    id: UUID


class CustomerInput(Input):
    name: Name
    phone: OptionalPhone = None
    email: OptionalEmail = None
    address: Annotated[OptionalText, Field(max_length=500)] = None


class LeadInput(CustomerInput):
    title: Name = Field(description="What they want")


class TaskInput(Input):
    title: Name
    notes: OptionalText = None
    due_at: Moment | None = None


async def _check(access: Access, request: Request) -> None:
    await service.check_plan(access, plans_on=request.app.state.resources.billing is not None)


async def _made(access: Access, event: ZapierEvent, made: UUID) -> dict[str, object]:
    found = await service.record(access, event, made)
    if found is None:
        raise AppError(404, "not_found", "It is gone.")
    return found


@router.get("/me")
async def me(holder: Holder, request: Request) -> Me:
    async with holder.open("member") as access:
        await _check(access, request)
        tenant_id, name = await service.greet(access)
        return Me(id=tenant_id, name=name)


@router.post("/hooks", status_code=201)
async def add_hook(body: HookInput, holder: Holder, request: Request) -> Hook:
    """When a Zap is turned on. `422 not_zapier` for an address anywhere else."""
    async with holder.open("member") as access:
        await _check(access, request)
        await service.greet(access)
        return Hook(id=await service.add_hook(access, body.event, body.target_url))


@router.delete("/hooks/{hook_id}", status_code=204)
async def remove_hook(hook_id: UUID, holder: Holder) -> None:
    async with holder.open("member") as access:
        await service.remove_hook(access, hook_id)


@router.get("/samples/{event}")
async def samples(event: ZapierEvent, holder: Holder, request: Request) -> list[dict[str, object]]:
    async with holder.open("member") as access:
        await _check(access, request)
        return await service.samples(access, event)


@router.post("/customers", status_code=201)
async def add_customer(body: CustomerInput, holder: Holder, request: Request) -> dict[str, object]:
    """Whoever has the phone number or email already is returned as they are, with `new` false."""
    async with holder.open("member") as access:
        await _check(access, request)
        await service.greet(access)
        made, new = await service.add_customer(access, **body.model_dump())
        return {**await _made(access, "customer_added", made), "new": new}


@router.post("/leads", status_code=201)
async def add_lead(body: LeadInput, holder: Holder, request: Request) -> dict[str, object]:
    async with holder.open("member") as access:
        await _check(access, request)
        await service.greet(access)
        customer_id, _ = await service.add_customer(access, **body.model_dump(exclude={"title"}))
        made = await service.add_lead(access, customer_id, body.title)
        return await _made(access, "lead_added", made)


@router.post("/tasks", status_code=201)
async def add_task(body: TaskInput, holder: Holder, request: Request) -> dict[str, object]:
    async with holder.open("member") as access:
        await _check(access, request)
        await service.greet(access)
        made = await service.add_task(access, **body.model_dump())
        return await _made(access, "task_added", made)
