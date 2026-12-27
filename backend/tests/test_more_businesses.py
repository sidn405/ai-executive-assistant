"""Only an owner on a plan that allows it may add another business."""

from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import func, update

from app.integrations.mock.billing import MockBilling
from app.models import Subscription
from tests.browser import Auth
from tests.shop import Shop, create, open_shop, refused, set_membership, sign_up
from tests.test_plans import change, put_on

ALLOWING = ["Executive", "Premier"]


@pytest.fixture(autouse=True)
def payments_on(auth: Auth) -> None:
    auth.app.state.resources.billing = MockBilling()


@pytest.fixture
async def owner(auth: Auth, payments_on: None) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    yield shop
    await shop.http.aclose()


async def allowed(shop: Shop) -> bool:
    """What the page is told, checked against what the server then does."""
    response = await shop.http.get("tenants/may-add")
    assert response.status_code == 200, response.text
    assert response.json()["plans"] == ALLOWING
    added = await create(shop.http)
    if response.json()["allowed"]:
        assert added.status_code == 201, added.text
        return True
    refused(added, 402, "plan_one_business")
    assert "Executive and Premier" in added.json()["detail"]
    return False


async def test_the_first_business_needs_no_plan(auth: Auth) -> None:
    http = await sign_up(auth)
    assert (await http.get("tenants/may-add")).json() == {"allowed": True, "plans": ALLOWING}
    await http.aclose()


@pytest.mark.parametrize(
    ("plan", "may"),
    [
        (None, False),
        ("essential", False),
        ("professional", False),
        ("executive", True),
        ("premier", True),
    ],
)
async def test_only_some_plans_allow_another(
    auth: Auth, owner: Shop, plan: str | None, may: bool
) -> None:
    if plan:
        await put_on(auth, owner, plan)
    assert await allowed(owner) is may


async def test_one_allowing_plan_is_enough_whichever_business_has_it(
    auth: Auth, owner: Shop
) -> None:
    await put_on(auth, owner, "executive")
    second = (await create(owner.http)).json()["id"]
    await put_on(auth, owner, "essential")
    assert not await allowed(owner)
    await put_on(auth, Shop(owner.http, second), "premier")
    assert await allowed(owner)


async def test_an_added_business_needs_its_own_plan(auth: Auth, owner: Shop) -> None:
    await put_on(auth, owner, "premier")
    second = (await create(owner.http)).json()["id"]
    found = await owner.http.get("subscription", headers={"X-Tenant-Id": second})
    assert (found.json()["plan"], found.json()["standing"]) == (None, "plan_needed")


async def test_a_plan_that_stopped_doesnt_count(auth: Auth, owner: Shop) -> None:
    await put_on(auth, owner, "executive")
    late = update(Subscription).values(
        status="past_due", past_due_since=func.now() - timedelta(days=4)
    )
    await change(auth, owner, late)
    assert await allowed(owner)  # still within the days of grace
    await change(auth, owner, late.values(past_due_since=func.now() - timedelta(days=6)))
    assert not await allowed(owner)
    await change(auth, owner, update(Subscription).values(status="ended", past_due_since=None))
    assert not await allowed(owner)


async def test_working_in_someone_elses_business_neither_blocks_nor_helps(
    auth: Auth, owner: Shop
) -> None:
    await put_on(auth, owner, "premier")
    second = (await create(owner.http)).json()["id"]
    database = auth.app.state.resources.database
    await set_membership(database, owner, role="admin")
    assert not await allowed(owner)  # owns only the second, which has no plan
    await set_membership(database, Shop(owner.http, second), role="admin")
    assert await allowed(owner)  # owns none, so this is their first


async def test_the_demo_is_always_allowed_and_doesnt_count(auth: Auth) -> None:
    http = await sign_up(auth)
    assert (await http.post("tenants/demo")).status_code == 201
    assert (await create(http)).status_code == 201
    assert (await create(http)).status_code == 402
    await http.aclose()


async def test_nobody_is_limited_while_plans_cant_be_bought(auth: Auth, owner: Shop) -> None:
    auth.app.state.resources.billing = None
    assert (await owner.http.get("tenants/may-add")).json() == {"allowed": True, "plans": []}
    assert (await create(owner.http)).status_code == 201
