from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.api.fields import Input
from app.auth import rate_limit
from app.auth.dependencies import Limiter
from app.auth.tenancy import CurrentBusiness
from app.services import numbers as service

router = APIRouter(prefix="/phone-numbers", tags=["calls"])


def buying(request: Request) -> service.Buying:
    found: service.Buying = request.app.state.resources.buying
    return found


Buying = Annotated[service.Buying, Depends(buying)]


class PhoneNumber(BaseModel):
    e164: str
    label: str | None
    connected_at: datetime


class NumberOffer(BaseModel):
    standing: service.Standing = Field(
        description="ready: the owner may pick a number. buying: one is being bought. The rest "
        "say why one can't be picked. off: the site's operator connects numbers"
    )
    failed: bool = Field(description="The last one picked couldn't be bought. Nothing was charged")
    pretend: bool = Field(description="Numbers here are pretend, and nothing is bought")


class AvailableNumber(BaseModel):
    e164: str
    place: str | None


class PickedNumber(Input):
    e164: str = Field(max_length=20)


@router.get("")
async def list_numbers(current: CurrentBusiness) -> list[PhoneNumber]:
    """The numbers that ring this business."""
    async with current.open("admin") as access:
        return [PhoneNumber(**vars(n)) for n in await service.list_numbers(access)]


@router.get("/offer")
async def get_offer(current: CurrentBusiness, buying: Buying) -> NumberOffer:
    async with current.open("owner") as access:
        return NumberOffer(**vars(await service.offer(access, buying)))


@router.get("/available")
async def search_numbers(
    current: CurrentBusiness,
    buying: Buying,
    limiter: Limiter,
    area_code: Annotated[str, Query(pattern=r"^[2-9][0-9]{2}$")],
) -> list[AvailableNumber]:
    """A few US local numbers for sale in an area code. Empty: there are none."""
    async with current.open("owner") as access:
        await limiter.hit(rate_limit.NUMBERS, str(current.tenant_id))
        found = await service.search(access, buying, area_code)
    return [AvailableNumber(**vars(n)) for n in found]


@router.post("", status_code=202)
async def pick_number(
    body: PickedNumber, current: CurrentBusiness, buying: Buying, limiter: Limiter
) -> NumberOffer:
    """Has the number bought for this business. It costs the site money every month, so only the
    owner of a paid plan with minutes can, once. Watch the offer until it is no longer `buying`."""
    async with current.open("owner") as access:
        await limiter.hit(rate_limit.NUMBERS, str(current.tenant_id))
        await service.pick(access, buying, body.e164)
        return NumberOffer(**vars(await service.offer(access, buying)))
