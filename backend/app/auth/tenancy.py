"""Access to one business on behalf of a signed-in user.

The only way a route reaches business data. The membership is read in the same transaction
as the work it permits, so a removed member loses access at once.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol
from uuid import UUID

from fastapi import Depends, Header, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import AppDatabase, CurrentUser
from app.database import Database
from app.errors import AppError
from app.models import Membership, Plan, Subscription, Tenant

Role = Literal["owner", "admin", "member"]
RANK: dict[str, int] = {"member": 0, "admin": 1, "owner": 2}
CLOSED = ("suspended", "deleting")  # the business's status: nothing works until it is open again


@dataclass(frozen=True)
class Access:
    """An open transaction limited to one business, and who is acting in it.

    A caller on the phone has no user id and only the "caller" role: enough for the
    assistant's tools, and nothing that needs a member. The business's Zapier account has no user
    either, and the "zapier" role.
    """

    session: AsyncSession
    tenant_id: UUID
    user_id: UUID | None
    request_id: str | None
    role: Role | Literal["caller", "zapier"]


class OpensBusiness(Protocol):
    def open(self, at_least: Role) -> AbstractAsyncContextManager[Access]: ...


@dataclass(frozen=True)
class SelectedBusiness:
    database: Database
    tenant_id: UUID
    user_id: UUID
    request_id: str | None
    plans_on: bool = False  # whether this site sells plans, so that they limit what works

    @asynccontextmanager
    async def open(
        self, at_least: Role, *, even_if_paused: bool = False, even_if_closed: bool = False
    ) -> AsyncIterator[Access]:
        async with self.database.tenant_session(self.tenant_id, user_id=self.user_id) as session:
            found = (
                await session.execute(
                    select(Membership.role, Tenant.status)
                    .join(Tenant, Tenant.id == Membership.tenant_id)
                    .where(Membership.user_id == self.user_id, Membership.status == "active")
                )
            ).first()
            if found is None:  # the same answer whether or not the business exists
                raise AppError(404, "business_not_found", "That business was not found.")
            role: Role = found.role
            if found.status in CLOSED and not even_if_closed:
                raise closed()
            if RANK[role] < RANK[at_least]:
                raise AppError(403, "not_allowed", "Your role doesn't allow this change.")
            if role != "owner" and self.plans_on and not even_if_paused:
                await _refuse_paused(session)
            yield Access(session, self.tenant_id, self.user_id, self.request_id, role)


def closed() -> AppError:
    return AppError(403, "business_closed", "This business is closed at the moment.")


async def is_closed(session: AsyncSession) -> bool:
    """Whether the business this session is open for is suspended or being deleted."""
    status = await session.scalar(select(Tenant.status))
    return status is None or status in CLOSED


async def _refuse_paused(session: AsyncSession) -> None:
    """Colleagues wait while the business is on a plan for one person. Nobody is removed, so they
    are back as soon as the plan has room for them. A payment that is late doesn't stop them."""
    included = await session.scalar(
        select(Plan.colleagues).join(Subscription, Subscription.plan_key == Plan.key)
    )
    if included is False:
        raise AppError(
            402,
            "plan_no_colleagues",
            "This business's plan is for its owner only. Ask the owner to change the plan.",
        )


def _plans_on(request: Request) -> bool:
    return request.app.state.resources.billing is not None


def select_business(
    request: Request,
    user: CurrentUser,
    database: AppDatabase,
    x_tenant_id: Annotated[UUID, Header()],
) -> SelectedBusiness:
    request_id = getattr(request.state, "request_id", None)
    return SelectedBusiness(database, x_tenant_id, user.user_id, request_id, _plans_on(request))


CurrentBusiness = Annotated[SelectedBusiness, Depends(select_business)]


def select_linked_business(
    request: Request,
    user: CurrentUser,
    database: AppDatabase,
    business: Annotated[
        UUID, Query(description="The business, for links that can't send a header")
    ],
) -> SelectedBusiness:
    """For files opened by a plain link, such as a PDF in the browser's own viewer, which can't
    send X-Tenant-Id. Reading only: the same membership check applies when it is opened."""
    request_id = getattr(request.state, "request_id", None)
    return SelectedBusiness(database, business, user.user_id, request_id, _plans_on(request))


LinkedBusiness = Annotated[SelectedBusiness, Depends(select_linked_business)]
