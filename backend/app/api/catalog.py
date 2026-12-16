from typing import Annotated, ClassVar, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.fields import Changes, Input, LongText, Name, OptionalText, Question
from app.auth.tenancy import CurrentBusiness
from app.services import catalog

router = APIRouter(tags=["catalog"])

PriceType = Literal["fixed", "starting_at", "hourly", "per_unit", "tiered", "quote_only"]
# Strict: a price sent as text or with a decimal point is refused, not rounded.
Price = Annotated[int, Field(strict=True, ge=0, le=100_000_000, description="In cents")]
Minutes = Annotated[int, Field(strict=True, ge=1, le=7 * 24 * 60)]
Unit = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\x00-\x1f]*$"
    ),
    Field(description="What a rate or size counts, as in per sq ft"),
]


class PriceTier(BaseModel):
    up_to: Annotated[int, Field(strict=True, ge=1, le=99_999, description="Largest size")]
    price_minor: Price


class Service(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    price_type: PriceType
    price_minor: int | None = Field(description="For per_unit, the rate per unit")
    unit_name: str | None
    minimum_minor: int | None
    price_tiers: list[PriceTier] | None = Field(description="For tiered: sizes rising")
    currency: str
    duration_minutes: int | None
    is_quotable: bool
    active: bool


class NewService(Input):
    name: Name
    description: OptionalText = None
    price_type: PriceType
    price_minor: Price | None = None
    unit_name: Unit | None = None
    minimum_minor: Price | None = None
    price_tiers: Annotated[list[PriceTier], Field(max_length=10)] | None = None
    duration_minutes: Minutes | None = None
    is_quotable: bool = True
    active: bool = True


class ServiceChanges(Changes):
    not_null: ClassVar = frozenset({"name", "price_type", "is_quotable", "active"})

    name: Name | None = None
    description: OptionalText = None
    price_type: PriceType | None = None
    price_minor: Price | None = None
    unit_name: Unit | None = None
    minimum_minor: Price | None = None
    price_tiers: Annotated[list[PriceTier], Field(max_length=10)] | None = None
    duration_minutes: Minutes | None = None
    is_quotable: bool | None = None
    active: bool | None = None


class Faq(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    question: str
    answer: str
    active: bool


class NewFaq(Input):
    question: Question
    answer: LongText
    active: bool = True


class FaqChanges(Changes):
    not_null: ClassVar = frozenset({"question", "answer", "active"})

    question: Question | None = None
    answer: LongText | None = None
    active: bool | None = None


@router.get("/services")
async def list_services(current: CurrentBusiness) -> list[Service]:
    async with current.open("member") as access:
        return [Service.model_validate(s) for s in await catalog.list_services(access)]


@router.post("/services", status_code=201)
async def create_service(body: NewService, current: CurrentBusiness) -> Service:
    async with current.open("admin") as access:
        return Service.model_validate(await catalog.create_service(access, body.model_dump()))


@router.patch("/services/{service_id}")
async def update_service(
    service_id: UUID, body: ServiceChanges, current: CurrentBusiness
) -> Service:
    async with current.open("admin") as access:
        return Service.model_validate(await catalog.update_service(access, service_id, body.sent()))


@router.delete("/services/{service_id}", status_code=204)
async def delete_service(service_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await catalog.delete_service(access, service_id)


@router.get("/faqs")
async def list_faqs(current: CurrentBusiness) -> list[Faq]:
    async with current.open("member") as access:
        return [Faq.model_validate(f) for f in await catalog.list_faqs(access)]


@router.post("/faqs", status_code=201)
async def create_faq(body: NewFaq, current: CurrentBusiness) -> Faq:
    async with current.open("admin") as access:
        return Faq.model_validate(await catalog.create_faq(access, body.model_dump()))


@router.patch("/faqs/{faq_id}")
async def update_faq(faq_id: UUID, body: FaqChanges, current: CurrentBusiness) -> Faq:
    async with current.open("admin") as access:
        return Faq.model_validate(await catalog.update_faq(access, faq_id, body.sent()))


@router.delete("/faqs/{faq_id}", status_code=204)
async def delete_faq(faq_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await catalog.delete_faq(access, faq_id)
