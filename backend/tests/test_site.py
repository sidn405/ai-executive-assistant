"""The public home page's prices, for anyone, signed in or not."""

from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient

from app.integrations.mock.billing import MockBilling
from tests.browser import Auth

SITE = "http://localhost/api/v1/site"


@pytest.fixture
async def visitor(auth: Auth) -> AsyncIterator[AsyncClient]:
    async with auth.browser() as browser:
        yield browser


async def test_a_visitor_sees_every_plan_cheapest_first(visitor: AsyncClient) -> None:
    response = await visitor.get(SITE)
    assert response.status_code == 200
    found = response.json()
    assert set(found) == {"plans", "payments"}  # nothing about any business
    assert [p["name"] for p in found["plans"]] == [
        "Essential",
        "Professional",
        "Executive",
        "Premier",
    ]
    assert found["plans"][0]["extra_minute_cents"] is None
    # What a plan costs the site is nobody else's business.
    assert set(found["plans"][0]) == {
        "key",
        "name",
        "price_cents",
        "call_minutes",
        "chats",
        "extra_minute_cents",
        "more_businesses",
        "automations",
        "supplies",
        "newsletter_emails",
    }
    assert [p["newsletter_emails"] for p in found["plans"]] == [0, 1000, 5000, 10000]
    assert [p["supplies"] for p in found["plans"]] == [False, False, True, True]
    assert [p["more_businesses"] for p in found["plans"]] == [False, False, True, True]


async def test_it_says_whether_real_cards_work(auth: Auth, visitor: AsyncClient) -> None:
    assert (await visitor.get(SITE)).json()["payments"] == "off"
    auth.app.state.resources.billing = MockBilling()
    assert (await visitor.get(SITE)).json()["payments"] == "mock"
