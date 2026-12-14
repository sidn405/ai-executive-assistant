"""A signed-in owner with one business, driven through the HTTP API."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from httpx import AsyncClient, Response
from sqlalchemy import update

from app.database import Database
from app.models import Membership
from tests.browser import Auth, new_email


@dataclass
class Shop:
    """A signed-in browser with one business selected."""

    http: AsyncClient
    id: str

    async def get(self, path: str) -> Any:
        response = await self.http.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    async def save(self, **changes: Any) -> Response:
        version = (await self.get("business-profile"))["version"]
        return await self.http.patch("business-profile", json={"version": version, **changes})


async def sign_up(auth: Auth) -> AsyncClient:
    browser = auth.browser()
    await auth.verified(browser, new_email())
    browser.base_url = "http://localhost/api/v1/"
    return browser


async def create(http: AsyncClient, template: str = "cleaning") -> Response:
    return await http.post(
        "tenants",
        json={"name": "Example Co", "industry_key": template, "timezone": "America/Chicago"},
    )


async def open_shop(auth: Auth) -> Shop:
    http = await sign_up(auth)
    response = await create(http)
    assert response.status_code == 201, response.text
    http.headers["X-Tenant-Id"] = response.json()["id"]
    return Shop(http, response.json()["id"])


async def set_membership(database: Database, shop: Shop, **values: str) -> None:
    async with database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(Membership).values(**values))


def refused(response: Response, status: int, code: str) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
