"""The guided setup: what counts as done, what can wait, and finishing."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.integrations.mock.billing import MockBilling
from app.models import AuditEntry, Tenant
from app.services import numbers
from tests.browser import Auth
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_payments import provider, subscribe

__all__ = ["provider"]  # a fixture

NEEDED = ["business", "assistant", "voice", "hours", "services", "knowledge", "permissions", "plan"]


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


async def states(shop: Shop) -> dict[str, str]:
    return {s["step"]: s["state"] for s in (await shop.get("setup"))["steps"]}


async def choose(shop: Shop, step: str, choice: str = "done", status: int = 200) -> Any:
    response = await shop.http.put(f"setup/{step}", json={"choice": choice})
    assert response.status_code == status, response.text
    return response.json()


async def do_everything_needed(shop: Shop) -> None:
    hours = [{"weekday": 0, "opens_at": "09:00", "closes_at": "17:00"}]
    saved = await shop.save(description="We clean", phone="+13125550142", hours=hours)
    assert saved.status_code == 200, saved.text
    for path, body in (
        ("services", {"name": "Clean", "price_type": "quote_only", "active": True}),
        ("faqs", {"question": "Do you clean?", "answer": "Yes", "active": True}),
    ):
        response = await shop.http.post(path, json=body)
        assert response.status_code == 201, response.text
    for step in ("assistant", "voice", "permissions"):
        await choose(shop, step)


async def test_a_new_business_has_the_steps_it_has_already_taken(
    shop: Shop, provider: MockBilling
) -> None:
    found = await shop.get("setup")
    assert len(found["steps"]) == found["total"] == 16
    assert [s["step"] for s in found["steps"] if s["state"] == "done"] == [
        "account",
        "email_confirmed",
        "industry",
        "plan",  # made before plans were sold here, so it needs none
    ]
    assert (found["done"], found["finished"]) == (4, False)
    assert [s["step"] for s in found["steps"] if s["can_wait"]] == [
        "number",
        "test_call",
        "customer_emails",
        "calendar",
    ]


async def test_steps_are_done_by_what_is_stored_and_not_by_saying_so(shop: Shop) -> None:
    for step in ("business", "hours", "services", "knowledge", "plan", "number", "calendar"):
        refused(await shop.http.put(f"setup/{step}", json={"choice": "done"}), 409, "step_not_done")
    await shop.save(description="We clean")
    assert (await states(shop))["business"] == "to_do"  # nobody could reach it
    await do_everything_needed(shop)
    now = await states(shop)
    assert {step: now[step] for step in NEEDED} == dict.fromkeys(NEEDED, "done")
    await shop.save(hours=[])
    assert (await states(shop))["hours"] == "to_do"


async def test_optional_steps_can_wait_and_the_others_cannot(shop: Shop) -> None:
    await choose(shop, "calendar", "later")
    assert (await states(shop))["calendar"] == "later"
    await choose(shop, "customer_emails", "later")
    await choose(shop, "customer_emails")
    assert (await states(shop))["customer_emails"] == "done"
    for step in ("hours", "plan", "finish", "voice"):
        refused(await shop.http.put(f"setup/{step}", json={"choice": "later"}), 409, "step_needed")
    assert (await shop.http.put("setup/unknown", json={"choice": "later"})).status_code == 422


async def test_finishing_needs_every_step_that_cannot_wait(shop: Shop, line: Line) -> None:
    refused(await shop.http.put("setup/finish", json={"choice": "done"}), 409, "setup_unfinished")
    await do_everything_needed(shop)
    assert (await choose(shop, "finish"))["finished"] is True
    await choose(shop, "finish")
    async with line.database.tenant_session(UUID(shop.id)) as session:
        assert await session.scalar(select(Tenant.status)) == "active"
        entries = await session.scalars(
            select(AuditEntry).where(AuditEntry.action == "business.finish_setup")
        )
        assert len(entries.all()) == 1


async def test_a_plan_without_minutes_has_no_number_to_set_up(
    auth: Auth, provider: MockBilling, line: Line
) -> None:
    shop = await open_shop(auth)
    now = await states(shop)
    assert (now["plan"], now["number"]) == ("to_do", "to_do")
    await subscribe(shop, "essential")
    found = await shop.get("setup")
    now = {s["step"]: s["state"] for s in found["steps"]}
    assert (now["plan"], now["number"], now["test_call"]) == (
        "done",
        "not_included",
        "not_included",
    )
    assert found["total"] == 14
    await give_number(line.database, shop.id, new_number())
    now = await states(shop)
    assert (now["number"], now["test_call"]) == ("done", "to_do")
    await shop.http.aclose()


async def test_a_real_call_does_the_test_call_step(auth: Auth, line: Line) -> None:
    shop = await open_demo(auth)
    e164 = new_number()
    await give_number(line.database, shop.id, e164)
    assert (await states(shop))["test_call"] == "to_do"
    await line.post(line.params(e164))
    assert (await states(shop))["test_call"] == "done"
    await numbers.release(
        line.database, tenant_id=UUID(shop.id), e164=e164, reason="No longer needed"
    )
    assert (await states(shop))["test_call"] == "to_do"  # there is nothing to ring
    await shop.http.aclose()


async def test_only_the_owner_sets_up_and_businesses_are_apart(
    auth: Auth, shop: Shop, line: Line
) -> None:
    other = await open_shop(auth)
    await choose(shop, "voice")
    assert (await states(other))["voice"] == "to_do"
    await set_membership(line.database, shop, role="admin")
    refused(await shop.http.get("setup"), 403, "not_allowed")
    refused(await shop.http.put("setup/voice", json={"choice": "done"}), 403, "not_allowed")
    await other.http.aclose()
