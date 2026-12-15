"""Leads: made from callers' booking and quote requests, or by hand, and kept apart from revenue."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models import AuditEntry
from app.services import outbox
from tests.browser import Auth
from tests.chat import says, use_model
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_call_summaries import call, summarised


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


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


@pytest.fixture
async def number(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


async def send(shop: Shop, method: str, path: str, status: int, **body: Any) -> Any:
    response = await shop.http.request(method, path, json=body or None)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


async def a_call(auth: Auth, line: Line, number: str, *decisions: dict[str, str]) -> None:
    use_model(auth, says("A deep clean is $220."), summarised(owner_decisions=list(decisions)))
    await call(line, number, "How much is a deep clean?")
    await auth.emails("nobody@example.com")  # runs the summary job


async def customer(shop: Shop, name: str = "Sam Okafor") -> str:
    return (await send(shop, "POST", "customers", 201, display_name=name))["id"]  # type: ignore[no-any-return]


async def test_a_callers_booking_request_becomes_a_lead_without_a_value(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    await a_call(
        auth,
        line,
        number,
        {"kind": "callback", "details": "Call me back."},
        {"kind": "booking", "details": "Deep clean,\n next Friday morning."},
        {"kind": "quote", "details": "And a quote for windows."},
    )
    [lead] = await demo.get("leads")
    [dana] = await demo.get("customers")
    [made] = await demo.get("calls")
    assert (lead["title"], lead["stage"], lead["source"]) == (
        "Deep clean, next Friday morning.",
        "new",
        "call",
    )
    assert lead["estimated_value_cents"] is None  # the assistant never guesses a value
    assert (lead["customer_id"], lead["customer_name"], lead["call_id"]) == (
        dana["id"],
        "Dana Reyes",
        made["id"],
    )
    # Another call that only asks for a callback makes no lead; another booking makes one.
    await a_call(auth, line, number, {"kind": "callback", "details": "Ring me."})
    assert len(await demo.get("leads")) == 1
    await a_call(auth, line, number, {"kind": "quote", "details": "Office clean."})
    assert len(await demo.get("leads")) == 2


async def test_an_owner_tracks_a_lead_through_its_stages(line: Line, demo: Shop) -> None:
    sam = await customer(demo)
    lead = await send(
        demo,
        "POST",
        "leads",
        201,
        customer_id=sam,
        title="Move-out clean",
        estimated_value_cents=30000,
    )
    assert (lead["stage"], lead["source"], lead["closed_at"]) == ("new", "manual", None)
    path = f"leads/{lead['id']}"
    quoted = await send(demo, "PATCH", path, 200, stage="quoted", estimated_value_cents=32500)
    assert (quoted["stage"], quoted["estimated_value_cents"]) == ("quoted", 32500)
    won = await send(demo, "PATCH", path, 200, stage="won")
    assert won["closed_at"]
    assert (await send(demo, "PATCH", path, 200, stage="lost"))["closed_at"] == won["closed_at"]
    assert (await send(demo, "PATCH", path, 200, stage="contacted"))["closed_at"] is None
    await send(demo, "PATCH", path, 200, stage="contacted")  # no change, nothing logged
    cleared = await send(demo, "PATCH", path, 200, estimated_value_cents=None)
    assert cleared["estimated_value_cents"] is None

    async with line.database.tenant_session(UUID(demo.id)) as session:
        logged = (
            await session.scalars(
                select(AuditEntry.changes)
                .where(AuditEntry.action.in_(["lead.create", "lead.update"]))
                .order_by(AuditEntry.id)
            )
        ).all()
    assert [c.get("stage") for c in logged] == ["new", "quoted", "won", "lost", "contacted", None]
    assert logged[1]["estimated_value_cents"] == 32500

    assert [x["id"] for x in await demo.get(f"leads?customer_id={sam}")] == [lead["id"]]
    assert [x["id"] for x in await demo.get("leads?stage=open")] == [lead["id"]]
    assert await demo.get("leads?stage=won") == []


async def test_bad_leads_are_refused(demo: Shop) -> None:
    sam = await customer(demo)
    for body in (
        {"customer_id": sam, "title": ""},
        {"customer_id": sam, "title": "x" * 201},
        {"customer_id": sam, "title": "Clean", "estimated_value_cents": "120.00"},
        {"customer_id": sam, "title": "Clean", "estimated_value_cents": 120.5},
        {"customer_id": sam, "title": "Clean", "estimated_value_cents": -1},
        {"customer_id": sam, "title": "Clean", "stage": "maybe"},
        {"customer_id": sam, "title": "Clean", "source": "call"},
    ):
        refused(await demo.http.post("leads", json=body), 422, "validation_failed")
    lead = await send(demo, "POST", "leads", 201, customer_id=sam, title="Clean")
    refused(
        await demo.http.patch(f"leads/{lead['id']}", json={"stage": None}), 422, "validation_failed"
    )


async def test_estimates_are_counted_apart_from_revenue(line: Line, demo: Shop) -> None:
    sam = await customer(demo)
    for title, value, stage in (
        ("Deep clean", 22000, "new"),
        ("Windows", 8000, "quoted"),
        ("Office", None, "contacted"),
        ("Carpets", 50000, "lost"),
        ("Move-out", 30000, "won"),
        ("Gutters", None, "lost"),
    ):
        await send(
            demo,
            "POST",
            "leads",
            201,
            customer_id=sam,
            title=title,
            stage=stage,
            estimated_value_cents=value,
        )
    summary = await demo.get("dashboard/summary")
    assert summary["leads"] == {
        "open": 3,
        "estimated_value_cents": 30000,
        "without_estimate": 1,
        "won_last_30_days": 1,
    }
    assert "revenue" in {i["metric"] for i in summary["not_available"]}

    await set_membership(line.database, demo, role="member")
    assert (await demo.get("dashboard/summary"))["leads"] is None


async def test_leads_stay_with_owners_admins_and_their_business(
    auth: Auth, line: Line, demo: Shop
) -> None:
    sam = await customer(demo)
    lead = await send(demo, "POST", "leads", 201, customer_id=sam, title="Clean")
    other = await open_demo(auth)
    try:
        assert await other.get("leads") == []
        refused(await other.http.get(f"leads/{lead['id']}"), 404, "not_found")
        refused(
            await other.http.patch(f"leads/{lead['id']}", json={"stage": "lost"}), 404, "not_found"
        )
        refused(
            await other.http.post("leads", json={"customer_id": sam, "title": "Mine"}),
            404,
            "not_found",
        )
    finally:
        await other.http.aclose()
    # A customer merged away can't be given new leads.
    kept = await customer(demo, "Sam O.")
    await send(demo, "POST", f"customers/{kept}/merge", 200, other_id=sam)
    refused(
        await demo.http.post("leads", json={"customer_id": sam, "title": "Late"}),
        409,
        "already_merged",
    )
    assert (await demo.get(f"leads/{lead['id']}"))["customer_id"] == kept

    await set_membership(line.database, demo, role="member")
    for method, path, body in (
        ("GET", "leads", None),
        ("POST", "leads", {"customer_id": kept, "title": "Clean"}),
        ("PATCH", f"leads/{lead['id']}", {"stage": "won"}),
    ):
        refused(await demo.http.request(method, path, json=body), 403, "not_allowed")
