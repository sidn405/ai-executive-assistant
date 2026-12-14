"""A signed-in owner with the demonstration business."""

from tests.browser import Auth
from tests.shop import Shop, sign_up


async def open_demo(auth: Auth) -> Shop:
    http = await sign_up(auth)
    response = await http.post("tenants/demo")
    assert response.status_code == 201, response.text
    http.headers["X-Tenant-Id"] = response.json()["id"]
    return Shop(http, response.json()["id"])
