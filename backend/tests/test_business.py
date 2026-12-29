"""Business profile, services and FAQs, tested through the HTTP API."""

from datetime import time
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.auth import rate_limit
from app.database import Database
from app.models import AuditEntry
from app.services.business import hours_overlap
from tests.browser import Auth
from tests.shop import Shop, create, open_shop, refused, set_membership, sign_up

FIXED = {"name": "Window cleaning", "price_type": "fixed", "price_minor": 9000}
# Every route that needs a business, with a body it would accept.
READS = ["business-profile", "services", "faqs"]
WRITES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("PATCH", "business-profile", {"version": 1, "description": "Changed"}),
    ("POST", "services", FIXED),
    ("PATCH", "services/{service}", {"description": "Changed"}),
    ("DELETE", "services/{service}", None),
    ("POST", "faqs", {"question": "New?", "answer": "Yes."}),
    ("PATCH", "faqs/{faq}", {"answer": "Changed"}),
    ("DELETE", "faqs/{faq}", None),
]


# Creating a business


async def test_creating_a_business_makes_its_creator_the_owner(shop: Shop) -> None:
    me = await shop.get("auth/me")
    assert me["businesses"] == [
        {
            "id": shop.id,
            "name": "Example Co",
            "status": "onboarding",
            "role": "owner",
            "is_demo": False,
            "erase_after": None,
        }
    ]
    profile = await shop.get("business-profile")
    assert profile["display_name"] == "Example Co"
    assert profile["industry_key"] == "cleaning"
    assert profile["timezone"] == "America/Chicago"
    assert profile["hours"] == []


async def test_templates_never_put_words_or_prices_in_the_owners_mouth(shop: Shop) -> None:
    templates = {t["key"]: t for t in await shop.get("industry-templates")}
    assert len(templates) == 17

    services, faqs = await shop.get("services"), await shop.get("faqs")
    assert [s["name"] for s in services] == [s["name"] for s in templates["cleaning"]["services"]]
    assert [f["question"] for f in faqs] == templates["cleaning"]["questions"]
    # Suggestions stay off, with no price and no answer, until the owner reviews them.
    assert {(s["active"], s["price_type"], s["price_minor"]) for s in services} == {
        (False, "quote_only", None)
    }
    assert {(f["active"], f["answer"]) for f in faqs} == {(False, "")}


async def test_creating_needs_a_known_industry_and_time_zone(auth: Auth) -> None:
    http = await sign_up(auth)
    refused(await create(http, "piracy"), 422, "unknown_industry")
    body = {"name": "Example", "industry_key": "general", "timezone": "Mars/Olympus"}
    refused(await http.post("tenants", json=body), 422, "validation_failed")
    assert (await http.get("auth/me")).json()["businesses"] == []


async def test_creating_businesses_is_rate_limited(
    auth: Auth, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rate_limit, "CREATE_BUSINESS", rate_limit.Limit("test-create", 1, 60))
    http = await sign_up(auth)
    assert (await create(http)).status_code == 201
    refused(await create(http), 429, "too_many_attempts")


# Who may do what


async def call(http: AsyncClient, shop: Shop, method: str, path: str, body: Any) -> Response:
    """Calls a route with the IDs of the shop's own records."""
    service, faq = (await shop.get("services"))[0]["id"], (await shop.get("faqs"))[0]["id"]
    return await http.request(method, path.format(service=service, faq=faq), json=body)


@pytest.mark.parametrize(("method", "path", "body"), WRITES)
async def test_owners_and_admins_can_change_everything(
    shop: Shop, database: Database, method: str, path: str, body: Any
) -> None:
    if path == "services" or method == "DELETE":  # cover both roles without doubling the run
        await set_membership(database, shop, role="admin")
    response = await call(shop.http, shop, method, path, body)
    assert response.is_success, response.text


async def test_members_can_read_but_not_change(shop: Shop, database: Database) -> None:
    await set_membership(database, shop, role="member")
    before = [await shop.get(path) for path in READS]
    for method, path, body in WRITES:
        refused(await call(shop.http, shop, method, path, body), 403, "not_allowed")
    assert [await shop.get(path) for path in READS] == before


async def test_another_business_answers_as_if_it_did_not_exist(shop: Shop, auth: Auth) -> None:
    stranger = await open_shop(auth)
    before = [await shop.get(path) for path in READS]
    routes = [("GET", path, None) for path in READS] + WRITES

    # Selecting a business one does not belong to
    for tenant_id in (shop.id, str(uuid4())):
        stranger.http.headers["X-Tenant-Id"] = tenant_id
        for method, path, body in routes:
            refused(await call(stranger.http, shop, method, path, body), 404, "business_not_found")

    # Using another business's record IDs from inside one's own
    stranger.http.headers["X-Tenant-Id"] = stranger.id
    for method, path, body in WRITES:
        if "{" in path:
            refused(await call(stranger.http, shop, method, path, body), 404, "not_found")
    assert [await shop.get(path) for path in READS] == before


async def test_removed_members_lose_access_at_once(shop: Shop, database: Database) -> None:
    await set_membership(database, shop, status="disabled")
    refused(await shop.http.get("services"), 404, "business_not_found")


async def test_every_business_route_needs_sign_in_and_a_selected_business(
    shop: Shop, auth: Auth
) -> None:
    async with auth.browser() as visitor:
        visitor.base_url = "http://localhost/api/v1/"
        visitor.headers["X-Tenant-Id"] = shop.id
        for method, path, body in [("GET", path, None) for path in READS] + WRITES:
            refused(await call(visitor, shop, method, path, body), 401, "not_signed_in")
    del shop.http.headers["X-Tenant-Id"]
    refused(await shop.http.get("services"), 422, "validation_failed")


# Profile


async def test_every_profile_field_can_be_edited(shop: Shop) -> None:
    changes = {
        "display_name": "Bright Harbor Cleaning",
        "legal_name": "Bright Harbor LLC",
        "industry_key": "general",
        "phone": "(202) 555-0123",
        "email": "Hello@Example.com",
        "website": "example.com",
        "address": {"street": "1 Example St", "city": "Springfield", "unit": " "},
        "timezone": "America/New_York",
        "description": "Homes and offices.\nSince 2020.",
        "service_areas": ["Springfield", "Shelbyville"],
        "policies": {"cancellation": "24 hours' notice."},
        "emergency_procedure": "Call 911 first.",
        "call_transcript_days": 30,
        "email_silent_calls": True,
        "briefing_at": "06:30:00",
        "hours": [{"weekday": 0, "opens_at": "09:00", "closes_at": "17:00"}],
        "closures": [{"starts_on": "2027-01-01", "ends_on": "2027-01-02", "reason": "Holiday"}],
    }
    response = await shop.save(**changes)
    assert response.status_code == 200, response.text
    saved = await shop.get("business-profile")
    assert saved == response.json()
    assert saved["version"] == 2
    assert saved["phone"] == "+12025550123"
    assert saved["email"] == "hello@example.com"
    assert saved["website"] == "https://example.com"
    assert saved["address"]["street"] == "1 Example St"
    assert saved["address"]["unit"] is None
    assert saved["policies"]["cancellation"] == "24 hours' notice."
    assert saved["hours"] == [{"weekday": 0, "opens_at": "09:00:00", "closes_at": "17:00:00"}]
    assert saved["closures"] == changes["closures"]
    assert saved["call_transcript_days"] == 30
    assert saved["email_silent_calls"] is True
    assert saved["briefing_at"] == "06:30:00"
    for field in ("display_name", "legal_name", "industry_key", "timezone", "description"):
        assert saved[field] == changes[field]
    assert (await shop.get("auth/me"))["businesses"][0]["name"] == "Bright Harbor Cleaning"

    # Only what was sent changes, and a cleared field becomes empty.
    assert (await shop.save(legal_name="")).status_code == 200
    after = await shop.get("business-profile")
    assert after == saved | {"legal_name": None, "version": 3}


async def test_a_stale_save_does_not_overwrite_a_newer_one(shop: Shop) -> None:
    first = {"version": 1, "description": "First"}
    assert (await shop.http.patch("business-profile", json=first)).status_code == 200
    stale = {"version": 1, "description": "Second", "hours": []}
    refused(await shop.http.patch("business-profile", json=stale), 409, "changed_elsewhere")
    assert (await shop.get("business-profile"))["description"] == "First"


@pytest.mark.parametrize(
    "changes",
    [
        {"display_name": None},
        {"display_name": "  "},
        {"display_name": "two\nlines"},
        {"description": "null \x00 character"},
        {"phone": "12345"},
        {"email": "nope"},
        {"website": "javascript:alert(1)"},
        {"website": "javascript://example.com/%0aalert(1)"},
        {"website": "https://user:secret@example.com"},
        {"timezone": "Central"},
        {"hours": None},
        {"hours": [{"weekday": 7, "opens_at": "09:00", "closes_at": "17:00"}]},
        {"hours": [{"weekday": 1, "opens_at": "09:00:30", "closes_at": "17:00"}]},
        {"closures": [{"starts_on": "2027-01-02", "ends_on": "2027-01-01"}]},
        {"service_areas": ["x"] * 51},
        {"call_transcript_days": 0},
        {"call_transcript_days": 366},
        {"call_transcript_days": None},
        {"email_silent_calls": None},
        {"email_silent_calls": "yes"},
        {"briefing_at": "03:30"},
        {"briefing_at": "12:30"},
        {"briefing_at": "07:15"},
        {"briefing_at": "soon"},
        {"nickname": "unknown field"},
        {"tenant_id": str(uuid4())},
    ],
)
async def test_invalid_profile_values_are_refused(shop: Shop, changes: dict[str, Any]) -> None:
    refused(await shop.save(**changes), 422, "validation_failed")
    assert (await shop.get("business-profile"))["version"] == 1


async def test_overlapping_hours_are_refused(shop: Shop) -> None:
    hours = [
        {"weekday": 0, "opens_at": "09:00", "closes_at": "13:00"},
        {"weekday": 0, "opens_at": "12:00", "closes_at": "17:00"},
    ]
    refused(await shop.save(hours=hours), 422, "hours_overlap")


def test_overlap_covers_overnight_and_the_end_of_the_week() -> None:
    nine, noon, midnight, two = time(9), time(12), time(0), time(2)
    assert not hours_overlap([])
    assert not hours_overlap([(0, nine, noon), (0, noon, time(17))])
    assert not hours_overlap([(day, midnight, midnight) for day in range(7)])  # always open
    assert not hours_overlap([(6, time(18), two), (0, two, noon)])
    assert hours_overlap([(0, time(18), two), (1, time(1), noon)])
    assert hours_overlap([(6, time(18), two), (0, time(1), noon)])  # Sunday night into Monday


# Services and prices


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"price_type": "fixed"}, "price_required"),
        ({"price_type": "hourly", "price_minor": None}, "price_required"),
        ({"price_type": "quote_only", "price_minor": 100}, "price_not_allowed"),
        ({"price_type": "fixed", "price_minor": -1}, "validation_failed"),
        ({"price_type": "fixed", "price_minor": 10.5}, "validation_failed"),
        ({"price_type": "fixed", "price_minor": "100"}, "validation_failed"),
        ({"price_type": "negotiable", "price_minor": 100}, "validation_failed"),
    ],
)
async def test_a_price_is_complete_or_not_saved(
    shop: Shop, values: dict[str, Any], code: str
) -> None:
    before = await shop.get("services")
    refused(await shop.http.post("services", json={"name": "New", **values}), 422, code)
    refused(await shop.http.patch(f"services/{before[0]['id']}", json=values), 422, code)
    assert await shop.get("services") == before


async def test_a_price_cannot_be_cleared_without_choosing_quote_only(shop: Shop) -> None:
    service = (await shop.http.post("services", json=FIXED)).json()
    path = f"services/{service['id']}"
    refused(await shop.http.patch(path, json={"price_minor": None}), 422, "price_required")
    no_price = {"price_type": "quote_only"}
    refused(await shop.http.patch(path, json=no_price), 422, "price_not_allowed")
    changed = await shop.http.patch(path, json={**no_price, "price_minor": None})
    assert (changed.status_code, changed.json()["price_minor"]) == (200, None)


async def test_service_names_are_unique_within_a_business_only(shop: Shop, auth: Auth) -> None:
    assert (await shop.http.post("services", json=FIXED)).status_code == 201
    twin = {**FIXED, "name": "WINDOW cleaning", "price_minor": 1}
    refused(await shop.http.post("services", json=twin), 409, "duplicate_name")
    other = (await shop.get("services"))[0]["id"]
    renamed = await shop.http.patch(f"services/{other}", json={"name": FIXED["name"]})
    refused(renamed, 409, "duplicate_name")
    assert (await (await open_shop(auth)).http.post("services", json=FIXED)).status_code == 201


async def test_deleted_records_are_gone(shop: Shop) -> None:
    for kind in ("services", "faqs"):
        path = f"{kind}/{(await shop.get(kind))[0]['id']}"
        assert (await shop.http.delete(path)).status_code == 204
        refused(await shop.http.delete(path), 404, "not_found")


async def test_lists_have_a_limit(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.catalog.MAX_ITEMS", 4)
    refused(await shop.http.post("services", json=FIXED), 409, "limit_reached")


# FAQs


async def test_a_question_goes_live_only_with_an_answer(shop: Shop) -> None:
    path = f"faqs/{(await shop.get('faqs'))[0]['id']}"
    refused(await shop.http.patch(path, json={"active": True}), 422, "answer_required")
    live = await shop.http.patch(path, json={"active": True, "answer": "Yes, we do."})
    assert live.json()["active"] is True
    refused(await shop.http.patch(path, json={"answer": "  "}), 422, "answer_required")


# Audit trail


async def test_changes_are_recorded_without_free_text(shop: Shop, database: Database) -> None:
    service = (await shop.http.post("services", json=FIXED)).json()
    await shop.http.patch(f"services/{service['id']}", json={"price_minor": 9500})
    await shop.save(emergency_procedure="private words")
    refused(await shop.http.post("services", json=FIXED), 409, "duplicate_name")

    async with database.tenant_session(UUID(shop.id)) as session:
        rows = list(await session.scalars(select(AuditEntry).order_by(AuditEntry.id)))
    assert [r.action for r in rows] == [
        "business.create",
        "service.create",
        "service.update",
        "business.update",
    ]
    me = await shop.get("auth/me")
    assert {str(r.actor_id) for r in rows} == {me["id"]}
    assert all(r.request_id for r in rows)
    assert rows[2].changes
    assert rows[2].changes["price_before"]["price_minor"] == 9000
    assert rows[2].changes["price_after"]["price_minor"] == 9500
    assert rows[3].changes == {"fields": ["emergency_procedure"]}
