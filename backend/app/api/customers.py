"""Customer records. Owners and admins only: these are callers' personal details."""

from datetime import datetime
from typing import Annotated, ClassVar, Literal, Self
from uuid import UUID

from fastapi import APIRouter
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from app.api.fields import (
    Changes,
    Email,
    Input,
    LongText,
    Name,
    OptionalEmail,
    OptionalPhone,
    phone,
)
from app.auth.tenancy import CurrentBusiness
from app.services import customers as service

router = APIRouter(tags=["customers"])

Address = Annotated[LongText, StringConstraints(max_length=500)]
OptionalAddress = Annotated[
    Address | None, BeforeValidator(lambda v: None if isinstance(v, str) and not v.strip() else v)
]
NoteText = Annotated[LongText, StringConstraints(min_length=1)]


class Contact(BaseModel):
    id: UUID
    kind: Literal["phone", "email"]
    value: str


class CustomerItem(BaseModel):
    id: UUID
    display_name: str | None
    source: Literal["phone", "manual"]
    address: str | None
    contacts: list[Contact]
    calls: int
    first_seen_at: datetime
    last_call_at: datetime | None
    merged_into_id: UUID | None = Field(description="Set once merged: the customer it became")


class NewCustomer(Input):
    display_name: Name
    address: OptionalAddress = None
    phone: OptionalPhone = None
    email: OptionalEmail = None


class CustomerChanges(Changes):
    not_null: ClassVar[frozenset[str]] = frozenset({"display_name"})
    display_name: Name | None = None
    address: OptionalAddress = None


class NewContact(Input):
    kind: Literal["phone", "email"]
    value: str = Field(description="A phone number, or an email address")

    @model_validator(mode="after")
    def _valid_for_kind(self) -> Self:
        if self.kind == "phone":
            self.value = phone(self.value)
        else:
            self.value = TypeAdapter(Email).validate_python(self.value)
        return self


class NewNote(Input):
    body: NoteText


class Note(BaseModel):
    id: UUID
    body: str
    written_at: datetime
    written_by: str | None


class Merge(Input):
    other_id: UUID = Field(description="The duplicate. Everything of it moves to this customer")


def item(row: service.CustomerRow) -> CustomerItem:
    c = row.customer
    return CustomerItem(
        id=c.id,
        display_name=c.display_name,
        source=c.source,
        address=c.address,
        contacts=[Contact(id=x.id, kind=x.kind, value=x.value) for x in row.contacts],
        calls=row.calls,
        first_seen_at=c.created_at,
        last_call_at=row.last_call_at,
        merged_into_id=c.merged_into_id,
    )


@router.get("/customers")
async def list_customers(current: CurrentBusiness, q: str | None = None) -> list[CustomerItem]:
    """Most recent first, up to 500. `q` matches part of a name, phone number or email."""
    async with current.open("admin") as access:
        return [item(r) for r in await service.list_customers(access, q)]


@router.post("/customers", status_code=201)
async def create_customer(body: NewCustomer, current: CurrentBusiness) -> CustomerItem:
    async with current.open("admin") as access:
        customer_id = await service.create(access, **body.model_dump())
        return item(await service.get_customer(access, customer_id))


@router.get("/customers/{customer_id}")
async def get_customer(current: CurrentBusiness, customer_id: UUID) -> CustomerItem:
    async with current.open("admin") as access:
        return item(await service.get_customer(access, customer_id))


@router.patch("/customers/{customer_id}")
async def update_customer(
    customer_id: UUID, body: CustomerChanges, current: CurrentBusiness
) -> CustomerItem:
    async with current.open("admin") as access:
        await service.update_details(access, customer_id, body.sent())
        return item(await service.get_customer(access, customer_id))


@router.post("/customers/{customer_id}/contacts", status_code=201)
async def add_contact(
    customer_id: UUID, body: NewContact, current: CurrentBusiness
) -> CustomerItem:
    """`409 contact_taken` when another customer has it: merge the two instead."""
    async with current.open("admin") as access:
        await service.add_contact(access, customer_id, body.kind, body.value)
        return item(await service.get_customer(access, customer_id))


@router.delete("/customers/{customer_id}/contacts/{contact_id}")
async def remove_contact(
    customer_id: UUID, contact_id: UUID, current: CurrentBusiness
) -> CustomerItem:
    """A call from a removed number starts a new customer."""
    async with current.open("admin") as access:
        await service.remove_contact(access, customer_id, contact_id)
        return item(await service.get_customer(access, customer_id))


@router.get("/customers/{customer_id}/notes")
async def list_notes(customer_id: UUID, current: CurrentBusiness) -> list[Note]:
    """Newest first. Notes are the owner's own: the assistant never sees them."""
    async with current.open("admin") as access:
        return [
            Note(
                id=r.note.id,
                body=r.note.body,
                written_at=r.note.created_at,
                written_by=r.written_by,
            )
            for r in await service.list_notes(access, customer_id)
        ]


@router.post("/customers/{customer_id}/notes", status_code=201)
async def add_note(customer_id: UUID, body: NewNote, current: CurrentBusiness) -> list[Note]:
    """Returns the customer's notes, newest first."""
    async with current.open("admin") as access:
        await service.add_note(access, customer_id, body.body)
        return [
            Note(
                id=r.note.id,
                body=r.note.body,
                written_at=r.note.created_at,
                written_by=r.written_by,
            )
            for r in await service.list_notes(access, customer_id)
        ]


@router.delete("/customers/{customer_id}/notes/{note_id}", status_code=204)
async def delete_note(customer_id: UUID, note_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await service.delete_note(access, customer_id, note_id)


@router.post("/customers/{customer_id}/merge")
async def merge(customer_id: UUID, body: Merge, current: CurrentBusiness) -> CustomerItem:
    """Moves the other customer's phone numbers, emails, calls, requests and notes here. The
    other record is left empty and points here. It can't be undone automatically."""
    async with current.open("admin") as access:
        await service.merge(access, customer_id, body.other_id)
        return item(await service.get_customer(access, customer_id))
