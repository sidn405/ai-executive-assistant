"""Prices per unit and by size: what the owner can store, what the assistant is told, and the
quote it drafts from the size a caller gives. The arithmetic is never left to the model."""

from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.errors import AppError
from app.integrations.ports import ModelReply
from app.models import Service
from app.services import outbox, pricing
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused
from tests.test_appointments import told
from tests.test_call_summaries import call, summarised
from tests.test_documents import customer, send, services

PER_FOOT = {
    "price_type": "per_unit",
    "price_minor": 20,
    "unit_name": "sq ft",
    "minimum_minor": 15000,
}
BANDS = {
    "price_type": "tiered",
    "unit_name": "sq ft",
    "price_tiers": [{"up_to": 1000, "price_minor": 22500}, {"up_to": 2000, "price_minor": 35000}],
}


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


async def priced(demo: Shop, name: str, price: dict[str, Any]) -> dict[str, Any]:
    ids = await services(demo)
    return await send(demo, "PATCH", f"services/{ids[name]}", 200, **price)  # type: ignore[no-any-return]


def asking(service: str, size: float | None = None) -> ModelReply:
    given: dict[str, Any] = {"service": service}
    if size is not None:
        given["size"] = size
    return uses("get_service_price", **given)


def quoting(service: str, size: float | None = None) -> ModelReply:
    item: dict[str, Any] = {"service": service}
    if size is not None:
        item["size"] = size
    return uses("draft_quote", items=[item])


async def test_a_rate_or_sizes_need_a_unit_and_sizes_must_rise(demo: Shop) -> None:
    ids = await services(demo)
    office = f"services/{ids['Office cleaning']}"
    refused(
        await demo.http.patch(office, json={"price_type": "per_unit", "price_minor": 20}),
        422,
        "unit_required",
    )
    refused(
        await demo.http.patch(office, json={"price_type": "per_unit", "unit_name": "sq ft"}),
        422,
        "price_required",
    )
    refused(
        await demo.http.patch(office, json={"price_type": "tiered", "unit_name": "sq ft"}),
        422,
        "tiers_required",
    )
    falling = BANDS | {"price_tiers": list(reversed(BANDS["price_tiers"]))}
    refused(await demo.http.patch(office, json=falling), 422, "tiers_out_of_order")
    same = BANDS | {"price_tiers": [{"up_to": 500, "price_minor": 1}] * 2}
    refused(await demo.http.patch(office, json=same), 422, "tiers_out_of_order")
    stored = await priced(demo, "Office cleaning", PER_FOOT)
    assert (stored["price_minor"], stored["unit_name"], stored["minimum_minor"]) == (
        20,
        "sq ft",
        15000,
    )
    # Changing the type clears what the new type doesn't use.
    stored = await priced(demo, "Office cleaning", BANDS)
    assert stored["price_minor"] is None and stored["minimum_minor"] is None
    assert stored["price_tiers"] == BANDS["price_tiers"]
    stored = await priced(demo, "Office cleaning", {"price_type": "fixed", "price_minor": 9000})
    assert (stored["unit_name"], stored["price_tiers"]) == (None, None)


async def test_the_assistant_is_given_the_price_for_the_callers_size(
    auth: Auth, demo: Shop
) -> None:
    await priced(demo, "Office cleaning", PER_FOOT)
    await priced(demo, "Deep clean", BANDS)
    model = use_model(
        auth,
        asking("Office cleaning"),
        asking("Office cleaning", 1000),
        asking("Office cleaning", 300),  # under the minimum
        says("That would be about $200, and the owner will confirm."),
    )
    await ask(demo, await new_chat(demo), "How much to clean a 1,000 sq ft office?")
    rate, office, small = (told(model, step) for step in range(3))
    assert rate["price"] == "0.20 USD per sq ft" and rate["minimum_charge"] == "150.00 USD"
    assert "price_for_job" not in rate and "Ask the caller" in rate["meaning"]
    assert office["price_for_job"] == "200.00 USD" and office["size"] == "1,000 sq ft"
    assert small["price_for_job"] == "150.00 USD" and "minimum" in small["how"]
    model = use_model(
        auth,
        asking("Deep clean", 1000),
        asking("Deep clean", 1000.5),
        asking("Deep clean", 5000),  # bigger than any band
        says("Up to 1,000 square feet is $225."),
    )
    await ask(demo, await new_chat(demo), "And a deep clean?")
    band, over_band, huge = (told(model, step) for step in range(3))
    assert band["prices_by_size"] == [
        "up to 1,000 sq ft: 225.00 USD",
        "up to 2,000 sq ft: 350.00 USD",
    ]
    assert band["price_for_job"] == "225.00 USD"
    assert over_band["price_for_job"] == "350.00 USD"
    assert huge["price_for_job"] is None and "owner prices it" in huge["note"]


async def test_a_size_price_kept_private_is_not_told(auth: Auth, demo: Shop) -> None:
    await priced(demo, "Office cleaning", PER_FOOT | {"is_quotable": False})
    model = use_model(auth, asking("Office cleaning", 1000), says("I'll check."))
    await ask(demo, await new_chat(demo), "How much for my office?")
    result = told(model, 0)
    assert result["price"] is None and "price_for_job" not in result and "0.20" not in str(result)


async def test_a_quote_is_drafted_from_the_size_the_caller_gave(
    auth: Auth, line: Line, demo: Shop
) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    await priced(demo, "Office cleaning", PER_FOOT)
    model = use_model(
        auth,
        quoting("Office cleaning"),  # no size yet
        quoting("Office cleaning", 99_999),  # fine: the rate covers any size
        says("The owner will check it and send it."),
        summarised(),
    )
    await call(line, number, "Can I get a quote to clean my office? It's 1,000 square feet.")
    missing, made = told(model, 0), told(model, 1)
    assert missing["drafted"] is False and "how many sq ft" in missing["note"]
    assert made["drafted"] is True and made["draft_total"] == "$19,999.80"
    assert "the owner confirms" in made["size_note"]
    [quote] = await demo.get("documents")
    full = await demo.get(f"documents/{quote['id']}")
    [only] = full["lines"]
    assert (only["description"], only["quantity"], only["unit_price_cents"]) == (
        "Office cleaning (per sq ft)",
        "99999.00",
        20,
    )
    assert only["price_exception"] is False  # the stored rate: nothing to confirm


async def test_a_band_quote_and_a_job_too_big_for_the_bands(
    auth: Auth, line: Line, demo: Shop
) -> None:
    number = new_number()
    await give_number(line.database, demo.id, number)
    await priced(demo, "Deep clean", BANDS)
    model = use_model(
        auth,
        quoting("Deep clean", 3000),
        quoting("Deep clean", 1000),
        says("The owner will check it."),
        summarised(),
    )
    await call(line, number, "A deep clean of a 1,000 square foot office, please.")
    assert told(model, 0)["drafted"] is False and "owner prices it" in told(model, 0)["note"]
    assert told(model, 1)["draft_total"] == "$225.00"
    [quote] = await demo.get("documents")
    [only] = (await demo.get(f"documents/{quote['id']}"))["lines"]
    assert (only["description"], only["unit_price_cents"], only["price_exception"]) == (
        "Deep clean, up to 1,000 sq ft",
        22500,
        False,
    )


async def test_an_owner_line_at_a_stored_band_or_minimum_needs_no_confirming(demo: Shop) -> None:
    await priced(demo, "Deep clean", BANDS)
    await priced(demo, "Office cleaning", PER_FOOT)
    ids = await services(demo)
    lines = [
        {"service_id": ids["Deep clean"], "quantity": "1", "unit_price_cents": 35000},
        {"service_id": ids["Office cleaning"], "quantity": "1", "unit_price_cents": 15000},
        {"service_id": ids["Office cleaning"], "quantity": "800", "unit_price_cents": 20},
        {"service_id": ids["Deep clean"], "quantity": "1", "unit_price_cents": 30000},
    ]
    made = await send(
        demo, "POST", "documents", 201, kind="quote", customer_id=await customer(demo), lines=lines
    )
    assert [x["price_exception"] for x in made["lines"]] == [False, False, False, True]
    # A band has no single price to fill in: the owner gives one.
    refused(
        await demo.http.post(
            "documents",
            json={
                "kind": "quote",
                "customer_id": await customer(demo, "Robin Example"),
                "lines": [{"service_id": ids["Deep clean"], "quantity": "1"}],
            },
        ),
        422,
        "price_needed",
    )


def test_the_pricing_rules_hold_without_the_api_in_front() -> None:
    """The API refuses these first; the pricing rules refuse them too, for any other caller."""
    rate = Service(name="Office cleaning", price_type="per_unit", price_minor=20, unit_name="sq ft")
    assert pricing.price_for(rate, Decimal(99_999)) is not None
    assert pricing.price_for(rate, Decimal(100_000)) is None
    assert pricing.price_for(rate, Decimal(0)) is None
    eleven = [{"up_to": n * 100, "price_minor": n * 1000} for n in range(1, 12)]
    bands = Service(name="Deep clean", price_type="tiered", unit_name="sq ft", price_tiers=eleven)
    with pytest.raises(AppError) as error:
        pricing.check(bands)
    assert error.value.code == "tiers_required"
