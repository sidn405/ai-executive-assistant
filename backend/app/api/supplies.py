"""Suppliers, supplies and orders. Owners and admins keep them; only an owner approves an order."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.fields import (
    Input,
    Name,
    OptionalEmail,
    OptionalName,
    OptionalPhone,
    OptionalText,
    OptionalWebsite,
)
from app.auth.tenancy import CurrentBusiness
from app.services import supplies as service

router = APIRouter(prefix="/supplies", tags=["supplies"])
Quantity = Annotated[Decimal, Field(gt=0, le=99999, max_digits=7, decimal_places=2)]


class SupplierInput(Input):
    name: Name
    order_by: service.Way = Field(
        description="`email`: the app sends an approved order. `phone`, `online`: you place it"
    )
    email: OptionalEmail = None
    phone: OptionalPhone = None
    website: OptionalWebsite = None
    account_number: OptionalName = Field(None, description="Yours with them; it goes on orders")
    notes: OptionalText = Field(None, description="Only for you")

    @model_validator(mode="after")
    def _can_be_reached(self) -> Self:
        if self.order_by == "email" and not self.email:
            raise ValueError("enter the supplier's email address")
        if self.order_by == "phone" and not self.phone:
            raise ValueError("enter the supplier's phone number")
        if self.order_by == "online" and not self.website:
            raise ValueError("enter the shop's web address")
        return self


class SupplyInput(Input):
    supplier_id: UUID
    name: Name
    quantity: Quantity = Decimal(1)
    unit: OptionalName = None
    link: OptionalWebsite = None
    every: service.Every | None = Field(None, description="Null: only ordered when you say so")
    every_count: Annotated[int, Field(ge=1, le=52)] | None = Field(
        None, description="2 with `week` is every two weeks"
    )
    next_on: date | None = Field(
        None, description="The day its next order is prepared, in the business's time zone"
    )

    @model_validator(mode="after")
    def _whole_schedule(self) -> Self:
        if len({v is None for v in (self.every, self.every_count, self.next_on)}) > 1:
            raise ValueError("say how often, and the day of the next order")
        return self


class LineInput(Input):
    supply_id: UUID | None = Field(None, description="What it is on your list, if it is")
    name: Name
    quantity: Quantity
    unit: OptionalName = None
    link: OptionalWebsite = None


class OrderChange(Input):
    lines: Annotated[list[LineInput], Field(min_length=1, max_length=service.MOST_SUPPLIES)]
    note: OptionalText = Field(None, description="To the supplier")

    def wanted(self) -> list[service.Line]:
        return [service.Line(**line.model_dump()) for line in self.lines]


class OrderInput(OrderChange):
    supplier_id: UUID


class OrderApproval(Input):
    seen: str = Field(max_length=64, description="The order's `seen`, from when you looked at it")


class FromService(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Supplier(FromService):
    id: UUID
    name: str
    order_by: service.Way
    email: str | None
    phone: str | None
    website: str | None
    account_number: str | None
    notes: str | None


class Supply(FromService):
    id: UUID
    supplier_id: UUID
    name: str
    quantity: Decimal
    unit: str | None
    link: str | None
    every: service.Every | None
    every_count: int | None
    next_on: date | None


class Supplies(BaseModel):
    included: bool = Field(description="Whether the business's plan has them")
    plans: list[str] = Field(description="Names of the plans that do")
    can_email: bool = Field(description="False until the business has an email address")
    suppliers: list[Supplier]
    supplies: list[Supply]


class OrderLine(FromService):
    supply_id: UUID | None
    name: str
    quantity: Decimal
    unit: str | None
    link: str | None


class Order(BaseModel):
    id: UUID
    supplier_id: UUID | None = Field(description="Null once the supplier is deleted")
    supplier_name: str
    source: Literal["manual", "schedule"]
    status: service.OrderStatus = Field(
        description="`queued`: approved, the email is on its way. `ordered`: sent, or you said "
        "you placed it. `failed`: it couldn't be sent"
    )
    order_by: service.Way | None
    contact: str | None = Field(description="The address, number or site for `order_by`")
    account_number: str | None
    lines: list[OrderLine]
    note: str | None
    email_subject: str | None
    email_text: str | None = Field(description="By email: exactly what is or was sent")
    seen: str | None = Field(description="While it waits: send it back to approve this version")
    created_at: datetime
    ordered_at: datetime | None


def order(found: service.Order) -> Order:
    o = found.order
    return Order.model_validate(
        {
            "id": o.id,
            "supplier_id": o.supplier_id,
            "supplier_name": found.supplier_name,
            "source": o.source,
            "status": o.status,
            "order_by": found.order_by,
            "contact": found.contact,
            "account_number": found.account_number,
            "lines": [OrderLine.model_validate(line) for line in found.lines],
            "note": o.note,
            "email_subject": found.subject,
            "email_text": found.text,
            "seen": found.seen,
            "created_at": o.created_at,
            "ordered_at": o.ordered_at,
        }
    )


def _plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


@router.get("")
async def list_supplies(request: Request, current: CurrentBusiness) -> Supplies:
    async with current.open("admin") as access:
        has = await service.included(access, plans_on=_plans_on(request))
        return Supplies(
            included=has.allowed,
            plans=has.plans,
            can_email=await service.can_email(access),
            suppliers=[Supplier.model_validate(s) for s in await service.suppliers(access)],
            supplies=[Supply.model_validate(s) for s in await service.supplies(access)],
        )


@router.post("/suppliers", status_code=201)
async def add_supplier(body: SupplierInput, request: Request, current: CurrentBusiness) -> Supplier:
    """`402 plan_no_supplies` on a plan without them; `409 too_many` past 50."""
    async with current.open("admin") as access:
        made = await service.add_supplier(access, body.model_dump(), plans_on=_plans_on(request))
        return Supplier.model_validate(made)


@router.put("/suppliers/{supplier_id}")
async def change_supplier(
    supplier_id: UUID, body: SupplierInput, request: Request, current: CurrentBusiness
) -> Supplier:
    async with current.open("admin") as access:
        made = await service.change_supplier(
            access, supplier_id, body.model_dump(), plans_on=_plans_on(request)
        )
        return Supplier.model_validate(made)


@router.delete("/suppliers/{supplier_id}", status_code=204)
async def delete_supplier(supplier_id: UUID, current: CurrentBusiness) -> None:
    """With what is bought from them; past orders stay. `409 order_waiting` while one waits."""
    async with current.open("admin") as access:
        await service.delete_supplier(access, supplier_id)


@router.post("/items", status_code=201)
async def add_supply(body: SupplyInput, request: Request, current: CurrentBusiness) -> Supply:
    """`422 day_passed` unless `next_on` is after today."""
    async with current.open("admin") as access:
        made = await service.add_supply(access, body.model_dump(), plans_on=_plans_on(request))
        return Supply.model_validate(made)


@router.put("/items/{supply_id}")
async def change_supply(
    supply_id: UUID, body: SupplyInput, request: Request, current: CurrentBusiness
) -> Supply:
    async with current.open("admin") as access:
        made = await service.change_supply(
            access, supply_id, body.model_dump(), plans_on=_plans_on(request)
        )
        return Supply.model_validate(made)


@router.delete("/items/{supply_id}", status_code=204)
async def delete_supply(supply_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await service.delete_supply(access, supply_id)


@router.get("/orders")
async def list_orders(current: CurrentBusiness) -> list[Order]:
    """Those waiting for approval first, then the latest 100 others."""
    async with current.open("admin") as access:
        return [order(o) for o in await service.orders(access)]


@router.post("/orders", status_code=201)
async def create_order(body: OrderInput, request: Request, current: CurrentBusiness) -> Order:
    """A draft. Nothing is sent."""
    async with current.open("admin") as access:
        made = await service.create_order(
            access, body.supplier_id, body.wanted(), body.note, plans_on=_plans_on(request)
        )
        return order(await service.get_order(access, made))


@router.put("/orders/{order_id}")
async def change_order(
    order_id: UUID, body: OrderChange, request: Request, current: CurrentBusiness
) -> Order:
    """Only while it waits, else `409 already_decided`."""
    async with current.open("admin") as access:
        await service.change_order(
            access, order_id, body.wanted(), body.note, plans_on=_plans_on(request)
        )
        return order(await service.get_order(access, order_id))


@router.post("/orders/{order_id}/approve")
async def approve_order(
    order_id: UUID, body: OrderApproval, request: Request, current: CurrentBusiness
) -> Order:
    """Owners only. By email it is sent; by phone or online it records that you placed it.
    `409 order_changed` if it isn't what `seen` came from."""
    async with current.open("owner") as access:
        await service.approve(access, order_id, body.seen, plans_on=_plans_on(request))
        return order(await service.get_order(access, order_id))


@router.post("/orders/{order_id}/discard", status_code=204)
async def discard_order(order_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await service.discard(access, order_id)
