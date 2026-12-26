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
from app.models import Membership

Role = Literal["owner", "admin", "member"]
RANK: dict[str, int] = {"member": 0, "admin": 1, "owner": 2}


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

    @asynccontextmanager
    async def open(self, at_least: Role) -> AsyncIterator[Access]:
        async with self.database.tenant_session(self.tenant_id, user_id=self.user_id) as session:
            role: Role | None = await session.scalar(
                select(Membership.role).where(
                    Membership.user_id == self.user_id, Membership.status == "active"
                )
            )
            if role is None:  # the same answer whether or not the business exists
                raise AppError(404, "business_not_found", "That business was not found.")
            if RANK[role] < RANK[at_least]:
                raise AppError(403, "not_allowed", "Your role doesn't allow this change.")
            yield Access(session, self.tenant_id, self.user_id, self.request_id, role)


def select_business(
    request: Request,
    user: CurrentUser,
    database: AppDatabase,
    x_tenant_id: Annotated[UUID, Header()],
) -> SelectedBusiness:
    request_id = getattr(request.state, "request_id", None)
    return SelectedBusiness(database, x_tenant_id, user.user_id, request_id)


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
    return SelectedBusiness(database, business, user.user_id, request_id)


LinkedBusiness = Annotated[SelectedBusiness, Depends(select_linked_business)]
