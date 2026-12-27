"""Each industry's starting point makes a working business, and never speaks for its owner."""

import re
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.agents.instructions import opening
from app.database import Database
from app.models import Assistant, BusinessProfile, IndustryTemplate
from app.services import automations
from tests.browser import Auth
from tests.shop import Shop, create, sign_up

KEYS = [
    "auto_repair",
    "beauty",
    "cleaning",
    "consulting",
    "courier",
    "electrical",
    "freelance",
    "general",
    "hvac",
    "landscaping",
    "notary",
    "personal_training",
    "photography",
    "plumbing",
    "process_serving",
    "professional_services",
    "real_estate",
]
NO_ADVICE = {
    "notary",
    "personal_training",
    "process_serving",
    "professional_services",
    "real_estate",
}
EMERGENCIES = {"electrical", "hvac", "plumbing"}
# A figure, or a promise only an owner could make.
CLAIM = re.compile(
    r"\d|[$%]|\b(free|cheap\w*|discount\w*|guarantee\w*|warrant\w*|licensed|insured|certified|"
    r"best|always|24/7|lowest|within)\b",
    re.I,
)


def texts(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [t for v in value.values() for t in texts(v)]
    if isinstance(value, list):
        return [t for v in value for t in texts(v)]
    return [value] if isinstance(value, str) else []


async def start(auth: Auth, template: str) -> Shop:
    http = await sign_up(auth)
    response = await create(http, template)
    assert response.status_code == 201, response.text
    http.headers["X-Tenant-Id"] = response.json()["id"]
    return Shop(http, response.json()["id"])


async def test_every_industry_is_offered(auth: Auth) -> None:
    http = await sign_up(auth)
    found = (await http.get("industry-templates")).json()
    assert sorted(t["key"] for t in found) == KEYS
    assert len({t["name"] for t in found}) == len(KEYS)


@pytest.mark.parametrize("key", KEYS)
async def test_a_template_makes_a_working_business(
    auth: Auth, database: Database, key: str
) -> None:
    async with database.system_session() as session:
        found = await session.scalar(select(IndustryTemplate).where(IndustryTemplate.key == key))
        assert found
        content = found.content
    shop = await start(auth, key)

    # Suggestions, all off, with no price, no length and no answer.
    services, faqs = await shop.get("services"), await shop.get("faqs")
    assert [(s["name"], s["description"]) for s in services] == [
        (s["name"], s["description"]) for s in content["services"]
    ]
    assert len(services) >= 4 or key == "general"
    assert [f["question"] for f in faqs] == content["faqs"]
    assert len(faqs) >= 5
    for s in services:
        assert (s["active"], s["price_type"]) == (False, "quote_only")
        assert (s["price_minor"], s["duration_minutes"], s["price_tiers"]) == (None, None, None)
    assert {(f["active"], f["answer"]) for f in faqs} == {(False, "")}

    # In use from the start, and the owner's to change.
    assistant = await shop.get("assistant")
    assert assistant["intake_questions"] == content["intake"] != []
    assert "Example Co" in assistant["opening"] and "an AI assistant" in assistant["opening"]
    assert not re.search(r"[{}]", assistant["opening"])
    assert (assistant["communication_style"] is not None) == (key in NO_ADVICE)
    profile = await shop.get("business-profile")
    assert (profile["emergency_procedure"] is not None) == (key in EMERGENCIES)
    assert profile["hours"] == [] and profile["policies"] == {
        name: None for name in profile["policies"]
    }

    # Every setting saves again as it is, so none is one its own page would refuse.
    saved = await shop.http.patch(
        "assistant",
        json={
            name: assistant[name]
            for name in ("version", "greeting", "intake_questions", "communication_style")
        },
    )
    assert saved.status_code == 200, saved.text
    kept = await shop.save(emergency_procedure=profile["emergency_procedure"], industry_key=key)
    assert kept.status_code == 200, kept.text
    async with database.tenant_session(UUID(shop.id)) as session:
        row = (await session.scalars(select(BusinessProfile))).one()
        assert row.buffer_minutes == content.get("buffer_minutes", 0)
        assert row.booking_days_ahead == content.get("booking_days_ahead", 30)
        one = (await session.scalars(select(Assistant))).one()
        assert opening(one, row) == assistant["opening"]

    # Automations are only ideas, and each one can be added as it is.
    page = await shop.get("automations")
    assert page["items"] == []
    assert len(page["suggestions"]) == len(content["automations"]) >= 1
    for idea in page["suggestions"]:
        assert idea["do"].get("mode", "draft") == "draft"
        made = await shop.http.post("automations", json=idea)
        assert made.status_code == 201, made.text


@pytest.mark.parametrize("key", KEYS)
async def test_a_template_claims_nothing(database: Database, key: str) -> None:
    async with database.system_session() as session:
        found = await session.scalar(select(IndustryTemplate).where(IndustryTemplate.key == key))
        assert found
    content = found.content
    said = [content["summary"], content["greeting"], content.get("emergency"), content.get("style")]
    said += [t for s in content["services"] for t in s.values()]
    said += [
        t
        for a in content["automations"]
        for name, value in a["do"].items()
        if name in ("title", "notes", "subject", "body")
        for t in texts(value)
    ]
    assert [t for t in said if t and CLAIM.search(t)] == []
    # Whatever an owner might promise is a question, for the owner to answer.
    for question in [*content["faqs"], *content["intake"]]:
        assert question.endswith("?") and not re.search(r"[\d$%]", question)
    assert content["greeting"].endswith("?")
    allowed = {n for names in automations.MENTIONS.values() for n in names}
    everything = " ".join(texts(content["automations"]))
    assert set(re.findall(r"\{(\w+)\}", everything)) <= allowed


async def test_ideas_follow_the_industry_and_nothing_else(auth: Auth) -> None:
    shop = await start(auth, "plumbing")
    names = [s["name"] for s in (await shop.get("automations"))["suggestions"]]
    assert "Order parts for an accepted quote" in names
    # Changing the industry changes the ideas, and nothing the owner already has.
    before = (await shop.get("assistant"), await shop.get("services"), await shop.get("faqs"))
    assert (await shop.save(industry_key="photography")).status_code == 200
    names = [s["name"] for s in (await shop.get("automations"))["suggestions"]]
    assert "Edit after a session" in names and "Order parts for an accepted quote" not in names
    after = (await shop.get("assistant"), await shop.get("services"), await shop.get("faqs"))
    assert after == before
    assert (await shop.save(industry_key=None)).status_code == 200
    assert (await shop.get("automations"))["suggestions"] == []
