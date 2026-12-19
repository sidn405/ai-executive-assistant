"""The owner's phone line. Each owner sees and sets only their own; the PIN is never returned."""

from typing import Annotated

from fastapi import APIRouter
from pydantic import AfterValidator, BaseModel, Field, SecretStr

from app.api.fields import Input, phone
from app.auth.tenancy import CurrentBusiness
from app.services import owner_line as service

router = APIRouter(prefix="/owner-line", tags=["calls"])


def _pin(value: SecretStr) -> SecretStr:
    digits = value.get_secret_value()
    shortest, longest = service.PIN_LENGTH
    if not (digits.isascii() and digits.isdigit() and shortest <= len(digits) <= longest):
        raise ValueError(f"use {shortest} to {longest} digits")
    return value


class OwnerLine(BaseModel):
    phone: str | None = Field(description="The phone that opens the line; null while it is off")
    locked: bool = Field(description="After five wrong PINs in a row, until a new PIN is set")
    wrong_tries: int = Field(description="Wrong PINs since the last right one")


class NewOwnerLine(Input):
    phone: Annotated[str, AfterValidator(phone)]
    pin: Annotated[SecretStr, AfterValidator(_pin)] = Field(description="6 to 8 digits")


def present(line: service.Line) -> OwnerLine:
    return OwnerLine(phone=line.phone, locked=line.locked, wrong_tries=line.wrong_tries)


@router.get("")
async def get_line(current: CurrentBusiness) -> OwnerLine:
    async with current.open("owner") as access:
        return present(await service.get(access))


@router.put("")
async def save_line(body: NewOwnerLine, current: CurrentBusiness) -> OwnerLine:
    """Sets the phone and PIN together, and unlocks the line. `422 weak_pin` if it is easy to
    guess."""
    async with current.open("owner") as access:
        return present(
            await service.save(access, phone=body.phone, pin=body.pin.get_secret_value())
        )


@router.delete("", status_code=204)
async def remove_line(current: CurrentBusiness) -> None:
    async with current.open("owner") as access:
        await service.remove(access)
