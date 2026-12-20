"""The overview only counts what exists, and says what does not."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text, update

from app.auth.tenancy import Access
from app.models import Appointment, Conversation, Task, TenantSpend
from app.services import dashboard
from app.services.spending import Limits
from tests.browser import Auth
from tests.chat import ask, failure, new_chat, says, use_model
from tests.shop import Shop, open_shop, refused, set_membership, sign_up

LIMITS = Limits(business_micros=1_000_000, platform_micros=5_000_000)


async def summary(shop: Shop) -> Any:
    return await shop.get("dashboard/summary")


async def at(auth: Auth, shop: Shop, now: datetime) -> dashboard.Summary:
    user_id = UUID((await shop.get("auth/me"))["id"])
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        access = Access(session, UUID(shop.id), user_id, None, "owner")
        return await dashboard.summary(access, LIMITS, now=now)


async def test_a_new_business_has_nothing_to_show(shop: Shop) -> None:
    found = await summary(shop)
    assert found["opening"] == "not_set"
    assert found["conversations_today"] == 0
    assert found["recent_conversations"] == []
    assert found["spending"] == {"used_micros": 0, "limit_micros": 1_000_000}
    suggestions = found["knowledge"].pop("suggestions")
    assert suggestions == len(await shop.get("services")) + len(await shop.get("faqs")) > 0
    assert found["knowledge"] == {
        "services": 0,
        "prices": 0,
        "answers": 0,
        "has_hours": False,
        "has_contact": False,
    }


async def test_unbuilt_figures_are_named_without_a_number(shop: Shop) -> None:
    missing = (await summary(shop))["not_available"]
    assert all(set(item) == {"metric", "phase"} and item["phase"] > 2 for item in missing)
    # Revenue waits for invoices; the estimate of leads is counted, as its own figure.
    assert "revenue" in {i["metric"] for i in missing}
    assert not {"calls_today", "estimated_lead_value"} & {i["metric"] for i in missing}


async def test_only_what_the_assistant_can_use_is_counted(shop: Shop) -> None:
    priced = {"price_type": "fixed", "price_minor": 12000}
    for service in (
        {"name": "Shared", **priced},
        {"name": "Private", **priced, "is_quotable": False},
        {"name": "Switched off", **priced, "active": False},
        {"name": "By quote", "price_type": "quote_only"},
    ):
        assert (await shop.http.post("services", json=service)).status_code == 201
    faq = {"question": "Do you bring supplies?", "answer": "Yes."}
    assert (await shop.http.post("faqs", json=faq)).status_code == 201
    assert (await shop.save(email="hello@example.com")).status_code == 200
    knowledge = (await summary(shop))["knowledge"]
    assert (knowledge["services"], knowledge["prices"], knowledge["answers"]) == (3, 1, 1)
    assert knowledge["has_contact"] is True


async def test_opening_follows_the_business_clock(auth: Auth, shop: Shop) -> None:
    monday = [{"weekday": 0, "opens_at": "09:00", "closes_at": "17:00"}]
    assert (await shop.save(hours=monday)).status_code == 200
    # 4 January 2027 is a Monday. Chicago is six hours behind UTC.
    nine_in_chicago = datetime(2027, 1, 4, 15, tzinfo=UTC)
    assert (await at(auth, shop, nine_in_chicago)).opening == "open"
    assert (await at(auth, shop, nine_in_chicago - timedelta(minutes=1))).opening == "closed"
    closure = [{"starts_on": "2027-01-04", "ends_on": "2027-01-04"}]
    assert (await shop.save(closures=closure)).status_code == 200
    assert (await at(auth, shop, nine_in_chicago)).opening == "closed"


async def test_conversations_count_from_local_midnight(auth: Auth, shop: Shop) -> None:
    use_model(auth, says("Yes."), says("Yes."), failure("busy"))
    for question in ("Before midnight", "After midnight", "Never answered"):
        await ask(shop, await new_chat(shop), question)
    midnight = datetime(2027, 1, 4, 6, tzinfo=UTC)  # in Chicago
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        for title, created in (
            ("Before midnight", midnight - timedelta(seconds=1)),
            ("After midnight", midnight),
            (None, midnight),  # never answered, so it has no title
        ):
            await session.execute(
                update(Conversation)
                .where(Conversation.title.is_not_distinct_from(title))
                .values(created_at=created)
            )
    found = await at(auth, shop, midnight + timedelta(hours=1))
    assert found.conversations_today == 1
    assert {c.title for c in found.recent_conversations} == {"Before midnight", "After midnight"}


async def test_only_the_latest_conversations_are_listed(auth: Auth, shop: Shop) -> None:
    use_model(auth, *[says("Yes.")] * 6)
    for number in range(6):
        await ask(shop, await new_chat(shop), f"Question {number}")
    titles = [c["title"] for c in (await summary(shop))["recent_conversations"]]
    assert titles == [f"Question {number}" for number in (5, 4, 3, 2, 1)]


async def test_spending_is_todays_and_hidden_from_members(auth: Auth, shop: Shop) -> None:
    use_model(auth, says("Yes.", cost=2500), most=9000)
    await ask(shop, await new_chat(shop))
    assert (await summary(shop))["spending"]["used_micros"] == 2500

    database = auth.app.state.resources.database
    await set_membership(database, shop, role="admin")
    assert (await summary(shop))["spending"]["used_micros"] == 2500
    await set_membership(database, shop, role="member")
    assert (await summary(shop))["spending"] is None

    await set_membership(database, shop, role="owner")
    async with database.tenant_session(UUID(shop.id)) as session:
        await session.execute(update(TenantSpend).values(day=text("day - 1")))
    assert (await summary(shop))["spending"]["used_micros"] == 0


async def test_colleagues_and_other_businesses_stay_out(auth: Auth, shop: Shop) -> None:
    use_model(auth, says("Yes."))
    await ask(shop, await new_chat(shop), "Private question")
    other = await open_shop(auth)
    assert (await summary(other))["recent_conversations"] == []
    refused(
        await other.http.get("dashboard/summary", headers={"X-Tenant-Id": shop.id}),
        404,
        "business_not_found",
    )

    colleague = await sign_up(auth)
    colleague.headers["X-Tenant-Id"] = shop.id
    user_id = (await colleague.get("auth/me")).json()["id"]
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        await session.execute(
            text(
                "INSERT INTO memberships (id, tenant_id, user_id, role) "
                "VALUES (uuidv7(), :tenant, :user, 'member')"
            ),
            {"tenant": shop.id, "user": user_id},
        )
    seen = (await colleague.get("dashboard/summary")).json()
    assert (seen["conversations_today"], seen["recent_conversations"]) == (0, [])
    assert seen["briefing"] is None  # it names customers


async def test_the_briefing_is_there_without_the_email_turned_on(auth: Auth, shop: Shop) -> None:
    assert (await shop.get("business-profile"))["briefing_at"] is None
    nothing = {"entries": [], "total": 0}
    empty = (await summary(shop))["briefing"]
    assert (empty["appointments"], empty["overdue"], empty["due_today"]) == (nothing,) * 3
    assert {empty[n] for n in ("calls", "held", "requests", "quotes")} == {0}

    evening = datetime(2027, 1, 7, 2, tzinfo=UTC)  # 8 PM on the 6th in Chicago
    visits = [evening - timedelta(hours=10), evening + timedelta(hours=5)]  # today, tomorrow
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        session.add(
            Task(tenant_id=UUID(shop.id), title="Pay rent", source="manual", due_at=evening)
        )
        for starts in visits:
            ends = starts + timedelta(hours=1)
            session.add(
                Appointment(
                    tenant_id=UUID(shop.id),
                    title="Clean",
                    starts_at=starts,
                    ends_at=ends,
                    held_until=ends,
                    status="confirmed",
                    source="manual",
                )
            )
    found = (await at(auth, shop, evening)).briefing
    assert found is not None
    assert found.day == date(2027, 1, 6)
    # The whole day, so this morning's visit is still listed in the evening.
    assert [(e.when, e.title, e.customer) for e in found.appointments.entries] == [
        ("10:00 AM", "Clean", None)
    ]
    assert [(e.when, e.title) for e in found.due_today.entries] == [("8:00 PM", "Pay rent")]


async def test_signing_in_is_required(auth: Auth, shop: Shop) -> None:
    visitor = auth.browser()
    response = await visitor.get(
        "http://localhost/api/v1/dashboard/summary", headers={"X-Tenant-Id": shop.id}
    )
    assert response.status_code == 401
