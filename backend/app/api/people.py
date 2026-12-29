"""Who can open a business. Owners invite, change roles and remove; anyone can leave."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.api.auth import Password, TermsVersion, set_session_cookie
from app.api.fields import Email, Input, Name
from app.auth import rate_limit
from app.auth.dependencies import (
    SESSION_COOKIE,
    AppDatabase,
    AppSettings,
    Breached,
    CurrentDevice,
    CurrentUser,
    Limiter,
)
from app.auth.service import check_terms
from app.auth.tenancy import CurrentBusiness
from app.services import people as service

router = APIRouter(tags=["people"])

Link = Annotated[str, StringConstraints(min_length=20, max_length=200)]


def plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


PlansOn = Annotated[bool, Depends(plans_on)]


class Colleague(BaseModel):
    user_id: UUID
    full_name: str
    email: str
    role: Literal["owner", "admin", "member"]
    since: datetime
    you: bool


class WaitingInvitation(BaseModel):
    id: UUID
    email: str
    role: Literal["admin", "member"]
    expires_at: datetime
    expired: bool


class Team(BaseModel):
    people: list[Colleague]
    invitations: list[WaitingInvitation]
    can_invite: bool = Field(description="Whether the business's plan includes colleagues")
    plans: list[str] = Field(description="Names of the plans that include colleagues")


class NewInvitation(Input):
    email: Email
    role: Literal["admin", "member"]


class NewRole(Input):
    role: Literal["owner", "admin", "member"]


class InvitationLink(Input):
    token: Link


class NewColleague(InvitationLink):
    full_name: Name
    password: Password
    terms_version: TermsVersion


class Offer(BaseModel):
    business_name: str
    email: str
    role: Literal["admin", "member"]
    has_account: bool = Field(description="Whether that address already signs in here")


class Joined(BaseModel):
    business_id: UUID


@router.get("/team")
async def get_team(current: CurrentBusiness, sells: PlansOn) -> Team:
    async with current.open("admin") as access:
        found = await service.team(access, plans_on=sells)
    now = datetime.now(UTC)
    return Team(
        people=[
            Colleague(
                user_id=p.user_id,
                full_name=p.full_name,
                email=p.email,
                role=p.role,
                since=p.since,
                you=p.user_id == current.user_id,
            )
            for p in found.people
        ],
        invitations=[
            WaitingInvitation(
                id=i.id,
                email=i.email,
                role="admin" if i.role == "admin" else "member",
                expires_at=i.expires_at,
                expired=i.expires_at <= now,
            )
            for i in found.invitations
        ],
        can_invite=found.included.allowed,
        plans=found.included.plans,
    )


@router.post("/team/invitations", status_code=204)
async def invite(
    body: NewInvitation, current: CurrentBusiness, sells: PlansOn, limiter: Limiter
) -> None:
    """Emails a link that works for 7 days. Inviting the same address again replaces it."""
    async with current.open("owner") as access:
        await limiter.hit(rate_limit.INVITE, str(current.tenant_id))
        await service.invite(access, email=body.email, role=body.role, plans_on=sells)


@router.delete("/team/invitations/{invitation_id}", status_code=204)
async def take_back(invitation_id: UUID, current: CurrentBusiness) -> None:
    async with current.open("owner") as access:
        await service.take_back(access, invitation_id)


@router.patch("/team/{user_id}", status_code=204)
async def change_role(
    user_id: UUID, body: NewRole, current: CurrentBusiness, sells: PlansOn
) -> None:
    async with current.open("owner") as access:
        await service.change_role(access, user_id, body.role, plans_on=sells)


@router.delete("/team/{user_id}", status_code=204)
async def remove(user_id: UUID, current: CurrentBusiness) -> None:
    """They can't open the business from their next request on."""
    async with current.open("owner") as access:
        await service.remove(access, user_id)


@router.post("/team/leave", status_code=204)
async def leave(current: CurrentBusiness) -> None:
    async with current.open("member", even_if_paused=True, even_if_closed=True) as access:
        await service.remove(access, current.user_id)


@router.post("/invitations/look")
async def look(
    body: InvitationLink, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> Offer:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    return Offer.model_validate(await service.look(database, body.token), from_attributes=True)


@router.post("/invitations/accept")
async def accept(
    body: InvitationLink,
    request: Request,
    user: CurrentUser,
    database: AppDatabase,
    limiter: Limiter,
    device: CurrentDevice,
    sells: PlansOn,
) -> Joined:
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    return Joined(
        business_id=await service.accept(
            database,
            body.token,
            user_id=user.user_id,
            plans_on=sells,
            request_id=getattr(request.state, "request_id", None),
        )
    )


@router.post("/invitations/accept-as-new")
async def accept_as_new(
    body: NewColleague,
    request: Request,
    response: Response,
    database: AppDatabase,
    breached: Breached,
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
    sells: PlansOn,
) -> Joined:
    """For someone without an account: makes one, joins, and signs in."""
    check_terms(body.terms_version)
    await limiter.hit(rate_limit.TOKEN_IP, device.ip_prefix)
    business_id, cookie = await service.accept_as_new(
        database,
        breached,
        body.token,
        full_name=body.full_name,
        password=body.password,
        device=device,
        replaces=request.cookies.get(SESSION_COOKIE),
        plans_on=sells,
        request_id=getattr(request.state, "request_id", None),
    )
    set_session_cookie(response, cookie, settings)
    return Joined(business_id=business_id)
