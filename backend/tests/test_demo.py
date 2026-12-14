"""The sample business: complete, fictional, and no different from a real one."""

import pytest

from app.api.business import ProfileChanges
from app.errors import AppError
from app.services import assistant, demo
from tests.browser import Auth
from tests.demo import open_demo
from tests.shop import Shop, refused, sign_up


async def test_it_is_filled_in_and_marked(auth: Auth) -> None:
    shop = await open_demo(auth)
    [listed] = (await shop.get("auth/me"))["businesses"]
    assert (listed["name"], listed["role"], listed["is_demo"]) == (demo.NAME, "owner", True)

    services = {s["name"]: s for s in await shop.get("services")}
    assert services.keys() == demo.SERVICES.keys()  # nothing in the template was missed
    assert all(s["active"] for s in services.values())
    assert services["Standard home clean"]["price_minor"] == 12000
    assert services["Deep clean"]["price_minor"] == 22000
    assert services["Office cleaning"]["price_minor"] is None

    faqs = {f["question"]: f for f in await shop.get("faqs")}
    assert faqs.keys() - demo.ANSWERS.keys() == {"Are you insured?"}
    assert {q for q, f in faqs.items() if f["active"]} == demo.ANSWERS.keys()

    knowledge = (await shop.get("dashboard/summary"))["knowledge"]
    assert knowledge["has_hours"] and knowledge["has_contact"]
    assert "Bright Harbor Cleaning" in (await shop.get("assistant"))["opening"]


async def test_its_details_pass_the_checks_that_owners_face() -> None:
    sent = ProfileChanges(version=1, **demo.DETAILS).model_dump(exclude_unset=True, mode="json")
    sent["address"] = {k: v for k, v in sent["address"].items() if v}
    assert sent == {"version": 1, **demo.DETAILS}


async def test_it_can_be_edited_like_any_business(auth: Auth) -> None:
    shop = await open_demo(auth)
    assert (await shop.save(display_name="Renamed")).status_code == 200


async def test_a_failure_leaves_nothing_behind(auth: Auth, monkeypatch: pytest.MonkeyPatch) -> None:
    http = await sign_up(auth)

    async def fail(*_: object, **__: object) -> None:
        raise AppError(409, "stopped", "Stopped.")

    monkeypatch.setattr(assistant, "update_settings", fail)
    refused(await http.post("tenants/demo"), 409, "stopped")
    assert (await http.get("auth/me")).json()["businesses"] == []


async def test_signing_in_is_required(auth: Auth) -> None:
    response = await auth.browser().post("http://localhost/api/v1/tenants/demo")
    assert response.status_code == 401


async def test_an_ordinary_business_is_not_marked(shop: Shop) -> None:
    assert (await shop.get("auth/me"))["businesses"][0]["is_demo"] is False
