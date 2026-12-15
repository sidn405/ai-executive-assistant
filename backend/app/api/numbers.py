from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.tenancy import CurrentBusiness
from app.services import numbers as service

router = APIRouter(prefix="/phone-numbers", tags=["calls"])


class PhoneNumber(BaseModel):
    e164: str
    label: str | None
    connected_at: datetime


@router.get("")
async def list_numbers(current: CurrentBusiness) -> list[PhoneNumber]:
    """The numbers that ring this business. The site's operator connects them."""
    async with current.open("admin") as access:
        return [PhoneNumber(**vars(n)) for n in await service.list_numbers(access)]
