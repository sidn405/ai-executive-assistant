"""Newsletters and flyers. Owners and admins write them and keep the list; an owner sends."""

import base64
import binascii
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.fields import (
    Email,
    EmailBody,
    Input,
    LongText,
    Name,
    OptionalName,
    OptionalWebsite,
)
from app.auth import rate_limit
from app.auth.dependencies import AppDatabase, AppSettings, CurrentDevice, Limiter
from app.auth.tenancy import Access, CurrentBusiness, LinkedBusiness
from app.dependencies import Resources
from app.errors import AppError
from app.integrations.weasyprint import UnusableImage, clean_photo
from app.services import newsletter_delivery, newsletter_drafts, newsletter_list
from app.services import newsletters as service
from app.services.spending import Limits

router = APIRouter(prefix="/newsletters", tags=["newsletters"])


class NewsletterInput(Input):
    kind: service.Kind
    subject: Name
    heading: Name
    body: EmailBody = Field(
        description='Plain text. A line starting with "## " is a heading and "- " a list item'
    )
    button_label: OptionalName = None
    button_url: OptionalWebsite = None

    @model_validator(mode="after")
    def _whole_button(self) -> Self:
        if (self.button_label is None) != (self.button_url is None):
            raise ValueError("give the button both words and a web address, or neither")
        return self


class Newsletter(BaseModel):
    id: UUID
    kind: service.Kind
    status: Literal["draft", "sending", "sent"]
    subject: str
    heading: str
    body: str
    button_label: str | None
    button_url: str | None
    picture_text: str | None = Field(description="What its picture shows. Null: no picture")
    created_at: datetime
    approved_at: datetime | None
    finished_at: datetime | None
    people: int = Field(description="How many it was approved for")
    sent: int = Field(description="Accepted by the mail provider, which isn't proof of arrival")
    skipped: int = Field(description="Left out: they stopped before it went")
    failed: int = Field(description="The mail provider wouldn't take them")
    stopped: int = Field(description="Not sent: newsletters were paused before it went")
    undelivered: int = Field(description="Of those sent, came back: the address doesn't work")
    complained: int = Field(description="Of those sent, marked as spam. Not every mailbox says so")


class Pause(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    reason: Literal["bounces", "complaints"]
    emails: int = Field(description="How many were sent in the 30 days looked at")
    harmed: int = Field(description="How many of them bounced, or were marked as spam")
    created_at: datetime


class Newsletters(BaseModel):
    included: bool = Field(description="Whether the business's plan sends newsletters now")
    plans: list[str] = Field(description="Names of the plans that include them")
    monthly: int | None = Field(description="Emails a period; null while there is no limit")
    used: int
    renews_at: datetime | None
    audience: int = Field(description="How many people one sent now would go to")
    has_address: bool = Field(description="The full postal address that each email must show")
    paused: Pause | None = Field(description="Nothing is sent until the site's operator lifts it")
    items: list[Newsletter]


class Picture(Input):
    data: Annotated[str, Field(max_length=7_000_000, description="A PNG or JPEG, as base64")]
    shows: Name = Field(description="In words, for people who can't see it")


class Preview(BaseModel):
    html: str = Field(description="The email, with its pictures inside. Show it only in a sandbox")


class HowMany(Input):
    people: Annotated[int, Field(ge=1, strict=True, description="How many it was shown to go to")]


class Wish(Input):
    kind: service.Kind
    about: Annotated[LongText, StringConstraints(min_length=1)]


class Suggestion(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    subject: str
    heading: str
    body: str
    to_check: list[str] = Field(description="What the assistant asks the owner to confirm")


class Person(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    customer_id: UUID
    name: str | None
    email: str
    state: newsletter_list.State = Field(
        description="unsubscribed: by themselves, so only they can undo it. "
        "removed: by the business. undeliverable: emails to it came back"
    )
    how: str | None
    agreed_at: datetime | None
    ended_at: datetime | None


class Agreed(Input):
    emails: Annotated[list[Email], Field(min_length=1, max_length=200)]
    how: Name = Field(description="How they agreed, such as in person or on a form")
    confirmed: Literal[True] = Field(description="That each of them agreed to get newsletters")


class Removal(Input):
    email: Email


def _plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


def newsletter(row: service.Row) -> Newsletter:
    n = row.newsletter
    return Newsletter(
        id=n.id,
        kind=n.kind,
        status=n.status,
        subject=n.subject,
        heading=n.heading,
        body=n.body,
        button_label=n.button_label,
        button_url=n.button_url,
        picture_text=n.picture_text,
        created_at=n.created_at,
        approved_at=n.approved_at,
        finished_at=n.finished_at,
        people=row.people,
        sent=row.sent,
        skipped=row.skipped,
        failed=row.failed,
        stopped=row.stopped,
        undelivered=row.undelivered,
        complained=row.complained,
    )


async def _one(access: Access, newsletter_id: UUID) -> Newsletter:
    return newsletter(await service.get_newsletter(access, newsletter_id))


@router.get("")
async def list_newsletters(request: Request, current: CurrentBusiness) -> Newsletters:
    """Drafts first, then the latest. Up to 100."""
    async with current.open("admin") as access:
        has = await service.allowance(access, plans_on=_plans_on(request))
        pause = await newsletter_delivery.paused(access.session)
        return Newsletters(
            included=has.included,
            plans=has.plans,
            monthly=has.monthly,
            used=has.used,
            renews_at=has.renews_at,
            audience=await newsletter_list.audience_size(access),
            has_address=await service.address_known(access),
            paused=Pause.model_validate(pause) if pause else None,
            items=[newsletter(r) for r in await service.list_newsletters(access)],
        )


@router.post("", status_code=201)
async def create_newsletter(
    body: NewsletterInput, request: Request, current: CurrentBusiness
) -> Newsletter:
    """A draft. `402 plan_no_newsletters` on a plan without them."""
    async with current.open("admin") as access:
        made = await service.create(access, body.model_dump(), plans_on=_plans_on(request))
        return await _one(access, made)


@router.post("/suggest")
async def suggest(
    body: Wish, request: Request, current: CurrentBusiness, limiter: Limiter, settings: AppSettings
) -> Suggestion:
    """The assistant's draft, from the business's records and what was asked. Not saved."""
    await limiter.hit(rate_limit.CHAT, str(current.user_id))
    resources: Resources = request.app.state.resources
    made = await newsletter_drafts.draft(
        current,
        resources.model,
        Limits.from_settings(settings),
        body.kind,
        body.about,
        plans_on=_plans_on(request),
    )
    return Suggestion.model_validate(made)


@router.get("/people")
async def list_people(
    current: CurrentBusiness,
    customer_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> list[Person]:
    """Customers' email addresses, and whether they agreed. The first 1,000, by name: `q` finds
    others by part of a name or address."""
    async with current.open("admin") as access:
        found = await newsletter_list.people(access, customer_id, q)
        return [Person.model_validate(p) for p in found]


@router.post("/people/agreed", status_code=204)
async def record_agreed(body: Agreed, current: CurrentBusiness) -> None:
    """`409 unsubscribed` if one of them unsubscribed, `409 undeliverable` if emails to one came
    back: then none are added."""
    async with current.open("admin") as access:
        await newsletter_list.record_agreed(access, body.emails, body.how)


@router.post("/people/remove", status_code=204)
async def remove_person(body: Removal, current: CurrentBusiness) -> None:
    async with current.open("admin") as access:
        await newsletter_list.remove(access, body.email)


@router.get("/{newsletter_id}")
async def get_newsletter(newsletter_id: UUID, current: CurrentBusiness) -> Newsletter:
    async with current.open("admin") as access:
        return await _one(access, newsletter_id)


@router.put("/{newsletter_id}")
async def save_newsletter(
    newsletter_id: UUID, body: NewsletterInput, current: CurrentBusiness
) -> Newsletter:
    """Drafts only: `409 not_a_draft` otherwise."""
    async with current.open("admin") as access:
        await service.save(access, newsletter_id, body.model_dump())
        return await _one(access, newsletter_id)


@router.delete("/{newsletter_id}", status_code=204)
async def delete_newsletter(newsletter_id: UUID, current: CurrentBusiness) -> None:
    """Drafts only."""
    async with current.open("admin") as access:
        await service.delete(access, newsletter_id)


@router.put("/{newsletter_id}/picture")
async def set_picture(newsletter_id: UUID, body: Picture, current: CurrentBusiness) -> Newsletter:
    """Saved again at most 1200 pixels a side, without what a phone notes about where it was
    taken. `422 unusable_image` for anything but a PNG or JPEG."""
    try:
        photo = clean_photo(base64.b64decode(body.data, validate=True))
    except (binascii.Error, UnusableImage) as error:
        message = str(error) if isinstance(error, UnusableImage) else "This isn't base64."
        raise AppError(422, "unusable_image", message) from error
    async with current.open("admin") as access:
        await service.set_picture(access, newsletter_id, photo, body.shows)
        return await _one(access, newsletter_id)


@router.delete("/{newsletter_id}/picture")
async def remove_picture(newsletter_id: UUID, current: CurrentBusiness) -> Newsletter:
    async with current.open("admin") as access:
        await service.set_picture(access, newsletter_id, None, None)
        return await _one(access, newsletter_id)


@router.get("/{newsletter_id}/preview")
async def preview(newsletter_id: UUID, current: CurrentBusiness) -> Preview:
    async with current.open("admin") as access:
        return Preview(html=await service.preview(access, newsletter_id))


@router.get("/{newsletter_id}/pdf", response_class=Response)
async def flyer_pdf(newsletter_id: UUID, current: LinkedBusiness) -> Response:
    """A flyer to print. Opened as a plain link, so the business is named by `?business=`."""
    async with current.open("admin") as access:
        content = await service.flyer_pdf(access, newsletter_id)
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="Flyer.pdf"'},
    )


@router.post("/{newsletter_id}/test", status_code=204)
async def send_test(newsletter_id: UUID, current: CurrentBusiness, limiter: Limiter) -> None:
    """A copy to the person asking, at the address they sign in with. It doesn't count."""
    await limiter.hit(rate_limit.NEWSLETTER_TEST, str(current.user_id))
    async with current.open("admin") as access:
        await service.ask_for_test(access, newsletter_id)


@router.post("/{newsletter_id}/send")
async def send_newsletter(
    newsletter_id: UUID, body: HowMany, request: Request, current: CurrentBusiness
) -> Newsletter:
    """Owners only: the approval. `409 list_changed` if it would now go to another number of
    people, `409 newsletters_paused`, `409 newsletter_limit` past the plan's, `409 address_needed`
    without an address."""
    async with current.open("owner") as access:
        await service.approve(access, newsletter_id, body.people, plans_on=_plans_on(request))
        return await _one(access, newsletter_id)


# For anyone with a link from an email.

links = APIRouter(tags=["newsletters"])


class Token(Input):
    token: Annotated[str, StringConstraints(min_length=20, max_length=100)]


class Wanted(Token):
    subscribed: bool


class Standing(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    business: str
    subscribed: bool


@links.post("/unsubscribe/view")
async def view_subscription(
    body: Token, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> Standing:
    await limiter.hit(rate_limit.UNSUBSCRIBE, device.ip_prefix)
    return Standing.model_validate(await newsletter_list.by_link(database, body.token))


@links.post("/unsubscribe")
async def change_subscription(
    body: Wanted, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> Standing:
    await limiter.hit(rate_limit.UNSUBSCRIBE, device.ip_prefix)
    return Standing.model_validate(
        await newsletter_list.by_link(database, body.token, subscribed=body.subscribed)
    )


@links.get("/newsletter-files/{token}/{which}", response_class=Response)
async def newsletter_file(
    token: str, which: Literal["picture", "logo"], database: AppDatabase
) -> Response:
    """A picture in an email. Mail programs ask for it without signing in."""
    found = await service.file_for_link(database, token, which)
    if found is None:
        raise AppError(404, "not_found", "There is no such picture.")
    return Response(
        found,
        media_type="image/jpeg" if which == "picture" else "image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# Mail programs press "unsubscribe" for the reader, without our page's header (RFC 8058).

one_click = APIRouter(include_in_schema=False)


@one_click.post("/unsubscribe/one-click", response_class=Response)
async def unsubscribe_at_once(
    t: str, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> Response:
    """The token is in the query, which our log leaves out."""
    await limiter.hit(rate_limit.UNSUBSCRIBE, device.ip_prefix)
    await newsletter_list.by_link(database, t, subscribed=False, clicked=True)
    return Response("Unsubscribed.", media_type="text/plain")


@one_click.get("/unsubscribe/one-click")
async def unsubscribe_page(t: str, settings: AppSettings) -> RedirectResponse:
    """For a mail program that opens the address instead. Opening it changes nothing."""
    return RedirectResponse(f"{settings.origin}/unsubscribe#{t[:100]}", 303)
