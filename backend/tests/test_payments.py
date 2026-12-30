"""Paying for a plan, with a pretend payment provider: no card and no money."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.errors import AppError
from app.integrations.mock.billing import SIGNATURE, MockBilling, month_after
from app.models import (
    AuditEntry,
    BillingAccount,
    Call,
    ExtraMinuteCharge,
    OutboxEvent,
    Subscription,
    Tenant,
)
from app.services import calls, payments, plans
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model
from tests.database import TestDatabaseSettings
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, open_shop, refused, set_membership
from tests.test_plans import change, finished_call, put_on, use_chats

NOTICES = "http://localhost/api/v1/webhooks/stripe"
DAY = timedelta(days=1)


@pytest.fixture
def provider(auth: Auth) -> MockBilling:
    provider = MockBilling()
    auth.app.state.resources.billing = auth.worker._billing = provider
    return provider


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def buyer(auth: Auth, provider: MockBilling) -> AsyncIterator[Shop]:
    """A business created after payments were switched on."""
    shop = await open_shop(auth)
    yield shop
    await shop.http.aclose()


async def post(shop: Shop, path: str, status: int = 200, **body: Any) -> Any:
    response = await shop.http.post(f"subscription/{path}", json=body)
    assert response.status_code == status, response.text
    return response.json()


async def subscribe(shop: Shop, plan: str = "professional") -> Any:
    link = await post(shop, "checkout", plan=plan)
    assert link["url"].endswith("/billing?paid=1")
    return await post(shop, "refresh")


def paid(provider: MockBilling, shop: Shop) -> tuple[str, Any]:
    return next((c, s) for c, s in provider.subscriptions.items() if s.tenant_id == shop.id)


def says_now(provider: MockBilling, shop: Shop, **values: Any) -> None:
    """The provider's record changes by itself: a renewal, a declined card, an ending."""
    customer, found = paid(provider, shop)
    provider.subscriptions[customer] = replace(found, **values)


def renew(provider: MockBilling, shop: Shop) -> None:
    _, found = paid(provider, shop)
    end = found.period_ends_at
    says_now(provider, shop, period_starts_at=end, period_ends_at=month_after(end))


async def back_date(auth: Auth, provider: MockBilling, shop: Shop, by: timedelta) -> None:
    """As if it had subscribed that much earlier."""
    _, found = paid(provider, shop)
    start = found.period_starts_at - by
    end = month_after(start)
    says_now(provider, shop, started_at=start, period_starts_at=start, period_ends_at=end)
    values = {"started_at": start, "period_starts_at": start, "period_ends_at": end}
    await change(auth, shop, update(Subscription).values(**values))


async def notify(auth: Auth, shop: Shop, event: str | None = None) -> None:
    body = json.dumps({"id": event or uuid4().hex, "tenant_id": shop.id})
    async with auth.browser() as http:
        response = await http.post(NOTICES, content=body, headers={"Stripe-Signature": SIGNATURE})
    assert response.status_code == 204, response.text


async def work(auth: Auth) -> None:
    while await auth.worker.run_once():
        pass


async def rows(auth: Auth, shop: Shop, query: Any) -> list[Any]:
    async with auth.app.state.resources.database.tenant_session(UUID(shop.id)) as session:
        return list((await session.scalars(query)).all())


async def letters(auth: Auth, shop: Shop) -> list[dict[str, Any]]:
    email = (await shop.get("auth/me"))["email"]
    return [e for e in await auth.emails(email) if "/billing" in e["text"]]


async def due_now(auth: Auth, shop: Shop) -> None:
    """Lets the counting of extra minutes go ahead without its ten-minute wait."""
    # The application role can't change queued work, so the owner does.
    owner = create_async_engine(TestDatabaseSettings().owner_url)
    async with owner.begin() as connection:
        await connection.execute(
            text(
                "UPDATE outbox_events SET available_at = now() "
                "WHERE tenant_id = :id AND kind = 'extra_minutes'"
            ),
            {"id": UUID(shop.id)},
        )
    await owner.dispose()
    await work(auth)


# Who needs a plan


async def test_without_payments_nobody_can_subscribe_and_nobody_has_to(
    auth: Auth, shop: Shop
) -> None:
    found = await shop.get("subscription")
    assert (found["payments"], found["standing"], found["pays"]) == ("off", "ok", False)
    refused(
        await shop.http.post("subscription/checkout", json={"plan": "essential"}),
        409,
        "payments_off",
    )
    async with auth.browser() as http:
        assert (await http.post(NOTICES, content="{}")).status_code == 409


async def test_a_new_business_must_choose_a_plan_and_an_older_one_need_not(
    auth: Auth, shop: Shop, buyer: Shop
) -> None:
    assert (await buyer.get("subscription"))["standing"] == "plan_needed"
    chat = await new_chat(buyer)
    model = use_model(auth, says("Hello"))
    response = await buyer.http.post(f"conversations/{chat}/messages", json={"text": "Hi"})
    refused(response, 402, "plan_needed")
    assert model.requests == []

    assert (await shop.get("subscription"))["standing"] == "ok"  # made before payments
    assert (await ask(shop, await new_chat(shop))).text == "Hello"
    demo = await open_demo(auth)
    assert (await demo.get("subscription"))["standing"] == "ok"
    await demo.http.aclose()


async def test_subscribing_starts_the_plan_once_it_is_paid(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await post(buyer, "checkout", plan="professional")
    before = await buyer.get("subscription")
    assert (before["plan"], before["standing"]) == (None, "plan_needed")
    await notify(auth, buyer)
    await work(auth)
    found = await buyer.get("subscription")
    assert (found["plan"]["name"], found["standing"], found["pays"]) == ("Professional", "ok", True)
    assert (found["price_cents"], found["payments"]) == (5999, "mock")
    use_model(auth, says("Ready"))
    assert (await ask(buyer, await new_chat(buyer))).text == "Ready"
    refused(
        await buyer.http.post("subscription/checkout", json={"plan": "premier"}),
        409,
        "already_subscribed",
    )
    assert len(provider.subscriptions) == 1


async def test_only_the_owner_can_pay_or_change_anything(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    await set_membership(auth.app.state.resources.database, buyer, role="admin")
    assert (await buyer.http.get("subscription")).status_code == 200
    for path in ("checkout", "change", "upgrade-cost"):
        response = await buyer.http.post(f"subscription/{path}", json={"plan": "premier"})
        refused(response, 403, "not_allowed")
    for path in ("cancel", "resume", "portal", "refresh"):
        refused(await buyer.http.post(f"subscription/{path}"), 403, "not_allowed")
    response = await buyer.http.put("subscription/extra-minutes-cap", json={"minutes": 5})
    refused(response, 403, "not_allowed")


async def test_a_second_checkout_uses_the_same_customer(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await post(buyer, "checkout", plan="professional")
    [first] = provider.subscriptions
    del provider.subscriptions[first]  # never paid
    await post(buyer, "checkout", plan="executive")
    assert list(provider.subscriptions) == [first]
    assert await rows(auth, buyer, select(BillingAccount.customer_id)) == [first]
    refused(
        await buyer.http.post("subscription/checkout", json={"plan": "gold"}), 422, "no_such_plan"
    )


async def test_when_the_provider_is_down_nothing_changes(
    provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    provider.down = True
    for path, body in (("change", {"plan": "premier"}), ("cancel", {}), ("portal", {})):
        response = await buyer.http.post(f"subscription/{path}", json=body)
        refused(response, 503, "billing_unavailable")
    found = await buyer.get("subscription")  # the page itself doesn't need the provider
    assert (found["plan"]["name"], found["ends_at"]) == ("Professional", None)


# Changing plan


async def test_an_upgrade_starts_now_and_the_difference_is_paid_now(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    before = await subscribe(buyer)
    cost = (await post(buyer, "upgrade-cost", plan="executive"))["due_now_cents"]
    assert cost == pytest.approx(7000, abs=2)
    found = await post(buyer, "change", plan="executive")
    assert (found["plan"]["name"], found["price_cents"]) == ("Executive", 12999)
    assert found["usage"]["starts_at"] == before["usage"]["starts_at"]
    assert provider.paid_now == [cost]


async def test_a_declined_upgrade_changes_nothing(provider: MockBilling, buyer: Shop) -> None:
    await subscribe(buyer)
    provider.declines = True
    response = await buyer.http.post("subscription/change", json={"plan": "executive"})
    refused(response, 402, "card_declined")
    found = await buyer.get("subscription")
    assert (found["plan"]["name"], found["standing"]) == ("Professional", "ok")


async def test_a_downgrade_waits_for_the_next_period(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer, "executive")
    assert (await post(buyer, "upgrade-cost", plan="professional"))["due_now_cents"] == 0
    found = await post(buyer, "change", plan="professional")
    # Paid until then, so its minutes and price stay.
    assert (found["plan"]["name"], found["price_cents"]) == ("Executive", 12999)
    assert found["next_plan"] == "professional"
    assert provider.paid_now == []
    await notify(auth, buyer)
    await work(auth)
    assert (await buyer.get("subscription"))["plan"]["name"] == "Executive"

    refused(
        await buyer.http.post("subscription/change", json={"plan": "premier"}),
        409,
        "change_waiting",
    )
    renew(provider, buyer)
    await notify(auth, buyer)
    await work(auth)
    found = await buyer.get("subscription")
    assert (found["plan"]["name"], found["price_cents"]) == ("Professional", 5999)
    assert found["next_plan"] is None


async def test_a_waiting_downgrade_can_be_undone_at_the_price_already_paid(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer, "executive")
    # Since then the operator has raised the price for new subscribers.
    says_now(provider, buyer, price_cents=11111)
    await post(buyer, "refresh")
    await post(buyer, "change", plan="essential")
    found = await post(buyer, "change", plan="executive")
    assert (found["next_plan"], found["price_cents"]) == (None, 11111)
    assert paid(provider, buyer)[1].price_cents == 11111
    assert provider.paid_now == []


async def test_a_cancelled_plan_works_to_the_end_of_the_period_and_can_be_kept(
    auth: Auth, line: Line, provider: MockBilling, buyer: Shop
) -> None:
    number = new_number()
    await give_number(line.database, buyer.id, number)
    await subscribe(buyer)
    found = await post(buyer, "cancel")
    assert found["ends_at"] == found["usage"]["ends_at"]
    assert (found["standing"], found["plan"]["name"]) == ("ok", "Professional")
    refused(
        await buyer.http.post("subscription/change", json={"plan": "premier"}), 409, "cancelled"
    )
    assert (await post(buyer, "resume"))["ends_at"] is None

    await post(buyer, "cancel")
    assert "<ConversationRelay" in (await line.post(line.params(number))).text
    says_now(provider, buyer, status="ended")
    await notify(auth, buyer)
    [letter] = await letters(auth, buyer)
    assert letter["subject"] == "[MOCK] Your subscription has ended"
    assert (await buyer.get("subscription"))["standing"] == "ended"
    twiml = (await line.post(line.params(number))).text
    assert calls.LEAVE_MESSAGE["en"] in twiml and "<ConversationRelay" not in twiml
    chat = await new_chat(buyer)
    response = await buyer.http.post(f"conversations/{chat}/messages", json={"text": "Hi"})
    refused(response, 402, "plan_ended")

    found = await subscribe(buyer, "essential")  # and it can come back
    assert (found["plan"]["name"], found["standing"]) == ("Essential", "ok")


# Notices


async def test_a_notice_without_a_valid_signature_is_refused(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await post(buyer, "checkout", plan="professional")
    body = json.dumps({"id": "1", "tenant_id": buyer.id})
    async with auth.browser() as http:
        for headers in ({}, {"Stripe-Signature": "forged"}):
            response = await http.post(NOTICES, content=body, headers=headers)
            assert (response.status_code, response.json()["code"]) == (403, "invalid_signature")
        big = await http.post(NOTICES, content="x" * 300_000)
        assert big.status_code == 413
    await work(auth)
    assert (await buyer.get("subscription"))["plan"] is None


async def test_a_replayed_or_late_notice_changes_nothing(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    says_now(provider, buyer, status="past_due")
    for _ in range(3):
        await notify(auth, buyer, "same")
    query = select(func.count()).select_from(OutboxEvent)
    [queued] = await rows(auth, buyer, query.where(OutboxEvent.kind == "billing_sync"))
    assert queued == 1
    assert len(await letters(auth, buyer)) == 1
    before = await rows(auth, buyer, select(Subscription))
    # Another notice about the same thing, handled again from the start.
    await notify(auth, buyer)
    assert len(await letters(auth, buyer)) == 1
    after = await rows(auth, buyer, select(Subscription))
    assert before[0].past_due_since == after[0].past_due_since


async def test_a_notice_about_nobody_we_know_is_ignored(auth: Auth, provider: MockBilling) -> None:
    async with auth.browser() as http:
        for tenant in (str(uuid4()), "not-an-id", ""):
            body = json.dumps({"id": uuid4().hex, "tenant_id": tenant})
            response = await http.post(
                NOTICES, content=body, headers={"Stripe-Signature": SIGNATURE}
            )
            assert response.status_code == 204


async def test_one_business_never_gets_anothers_subscription(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await post(buyer, "checkout", plan="premier")
    says_now(provider, buyer, tenant_id=str(uuid4()))
    assert (await post(buyer, "refresh"))["plan"] is None


# A declined card


async def test_a_declined_renewal_allows_five_days_then_only_messages(
    auth: Auth, line: Line, provider: MockBilling, buyer: Shop
) -> None:
    number = new_number()
    await give_number(line.database, buyer.id, number)
    await subscribe(buyer)
    says_now(provider, buyer, status="past_due")
    await notify(auth, buyer)
    [letter] = await letters(auth, buyer)
    assert letter["subject"] == "[MOCK] Your payment didn't go through"
    found = await buyer.get("subscription")
    assert found["standing"] == "past_due"
    until = datetime.fromisoformat(found["works_until"])
    assert timedelta(days=4, hours=23) < until - datetime.now(UTC) <= timedelta(days=5)
    assert f"until {until:%B} {until.day}." in letter["text"]
    use_model(auth, says("Still on"), says("Back"))
    chat = await new_chat(buyer)
    assert (await ask(buyer, chat)).text == "Still on"
    refused(
        await buyer.http.post("subscription/change", json={"plan": "premier"}), 409, "payment_due"
    )

    async def declined(ago: timedelta) -> None:
        since = datetime.now(UTC) - ago
        await change(auth, buyer, update(Subscription).values(past_due_since=since))

    await declined(5 * DAY - timedelta(minutes=5))
    assert "<ConversationRelay" in (await line.post(line.params(number))).text
    await declined(5 * DAY)
    assert (await buyer.get("subscription"))["standing"] == "unpaid"
    twiml = (await line.post(line.params(number))).text
    assert calls.LEAVE_MESSAGE["en"] in twiml and "<ConversationRelay" not in twiml
    response = await buyer.http.post(f"conversations/{chat}/messages", json={"text": "Hi"})
    refused(response, 402, "plan_unpaid")

    for _ in range(2):  # checked every hour, told once
        await auth.worker.clean_up()
        await work(auth)
    assert [e["subject"] for e in await letters(auth, buyer)][1:] == [
        "[MOCK] Your assistant is paused"
    ]
    # Much later, when the record of that email has been cleared away.
    await declined(60 * DAY)
    await auth.worker.clean_up()
    await work(auth)
    assert len(await letters(auth, buyer)) == 2

    says_now(provider, buyer, status="active")  # the card was updated
    await notify(auth, buyer)
    await work(auth)
    assert (await buyer.get("subscription"))["standing"] == "ok"
    assert (await ask(buyer, chat)).text == "Back"
    assert "<ConversationRelay" in (await line.post(line.params(number))).text


async def test_no_warning_is_sent_once_the_card_works_again(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    says_now(provider, buyer, status="past_due")
    await post(buyer, "refresh")
    says_now(provider, buyer, status="active")
    await post(buyer, "refresh")
    assert await letters(auth, buyer) == []

    # Nor one that says "works until" a day that has passed, if it is sent late.
    says_now(provider, buyer, status="past_due")
    await post(buyer, "refresh")
    since = datetime.now(UTC) - 6 * DAY
    await change(auth, buyer, update(Subscription).values(past_due_since=since))
    assert await letters(auth, buyer) == []


async def test_the_hourly_check_catches_a_notice_that_never_came(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    says_now(provider, buyer, status="past_due")
    await auth.worker.clean_up()
    await work(auth)
    assert (await buyer.get("subscription"))["standing"] == "past_due"


# Extra minutes


@pytest.fixture
async def busy(auth: Auth, line: Line, provider: MockBilling, buyer: Shop) -> Shop:
    """On Professional since a while ago, with 112 of its 100 minutes used in that period."""
    number = new_number()
    await give_number(line.database, buyer.id, number)
    await subscribe(buyer)
    await finished_call(line, number, 112 * 60)
    await back_date(auth, provider, buyer, timedelta(days=40))
    _, found = paid(provider, buyer)
    middle = found.period_starts_at + DAY
    await change(auth, buyer, update(Call).values(created_at=middle))
    # One in the new period, which must not count towards the old one.
    await finished_call(line, number, 600)
    return buyer


async def test_extra_minutes_are_charged_once_when_the_period_ends(
    auth: Auth, provider: MockBilling, busy: Shop
) -> None:
    _, before = paid(provider, busy)
    renew(provider, busy)
    for _ in range(2):
        await notify(auth, busy)
        await work(auth)
    assert provider.charges == {}  # calls may still be finishing
    await due_now(auth, busy)
    [charge] = provider.charges.values()
    assert (charge["minutes"], charge["minute_cents"]) == (12, 35)
    assert charge["description"].startswith(f"Extra call minutes, {before.period_starts_at:%b} ")
    [row] = await rows(auth, busy, select(ExtraMinuteCharge))
    assert (row.status, row.extra_minutes) == ("charged", 12)
    database = auth.app.state.resources.database
    provider.charges.clear()
    await payments.charge_extra_minutes(database, provider, UUID(busy.id), row.id)
    assert provider.charges == {}


async def test_the_terms_are_those_of_the_plan_that_was_used(
    auth: Auth, provider: MockBilling, busy: Shop
) -> None:
    await post(busy, "change", plan="essential")
    renew(provider, busy)
    await notify(auth, busy)
    await work(auth)
    assert (await busy.get("subscription"))["plan"]["name"] == "Essential"
    await due_now(auth, busy)
    [charge] = provider.charges.values()
    assert charge["minutes"] == 12


async def test_a_cancelled_plan_still_owes_its_last_extra_minutes(
    auth: Auth, provider: MockBilling, busy: Shop
) -> None:
    says_now(provider, busy, status="ended", ends_at=paid(provider, busy)[1].period_ends_at)
    await notify(auth, busy)
    await work(auth)
    await due_now(auth, busy)
    assert [c["minutes"] for c in provider.charges.values()] == [12]


async def test_nothing_is_charged_within_the_allowance_or_without_paying(
    auth: Auth, provider: MockBilling, busy: Shop
) -> None:
    await change(auth, busy, update(Call).values(duration_seconds=100 * 60))
    renew(provider, busy)
    await notify(auth, busy)
    await work(auth)
    await due_now(auth, busy)
    assert provider.charges == {}
    assert [r.status for r in await rows(auth, busy, select(ExtraMinuteCharge))] == ["nothing"]


async def test_the_owners_limit_stops_live_calls_and_the_charge(
    auth: Auth, line: Line, provider: MockBilling, buyer: Shop
) -> None:
    number = new_number()
    await give_number(line.database, buyer.id, number)
    refused(
        await buyer.http.put("subscription/extra-minutes-cap", json={"minutes": 5}),
        409,
        "no_subscription",
    )
    await subscribe(buyer)

    async def limit(minutes: int | None) -> None:
        response = await buyer.http.put("subscription/extra-minutes-cap", json={"minutes": minutes})
        assert response.json()["extra_minutes_cap"] == minutes

    await limit(5)
    await finished_call(line, number, 104 * 60)
    assert "<ConversationRelay" in (await line.post(line.params(number))).text
    await finished_call(line, number, 3 * 60)
    twiml = (await line.post(line.params(number))).text
    assert calls.LEAVE_MESSAGE["en"] in twiml and "<ConversationRelay" not in twiml
    await limit(None)
    assert "<ConversationRelay" in (await line.post(line.params(number))).text
    await limit(5)
    await back_date(auth, provider, buyer, timedelta(days=40))
    middle = paid(provider, buyer)[1].period_starts_at + DAY
    await change(auth, buyer, update(Call).values(created_at=middle))
    renew(provider, buyer)
    await notify(auth, buyer)
    await work(auth)
    await due_now(auth, buyer)
    assert [c["minutes"] for c in provider.charges.values()] == [5]  # not 7


# Usage warnings


async def test_owners_are_warned_at_80_and_100_percent_once_each(
    auth: Auth, provider: MockBilling, buyer: Shop, line: Line
) -> None:
    number = new_number()
    await give_number(line.database, buyer.id, number)
    await subscribe(buyer)

    async def check() -> list[str]:
        for _ in range(2):
            await auth.worker.clean_up()
            await work(auth)
        return [e["subject"].removeprefix("[MOCK] ") for e in await letters(auth, buyer)]

    await finished_call(line, number, 79 * 60)
    await use_chats(auth, buyer, 159)
    assert await check() == []
    await finished_call(line, number, 60)
    assert await check() == ["You've used most of your call minutes"]
    await finished_call(line, number, 20 * 60)
    assert await check() == [
        "You've used most of your call minutes",
        "You've used all your call minutes",
    ]
    first, second = [e["text"] for e in await letters(auth, buyer)]
    assert "80 of the 100 call minutes in its Professional plan" in first
    assert "After that, calls are still answered, at $0.35 for each extra minute." in first
    assert "Calls are still answered, at $0.35 for each extra minute." in second


async def test_a_plan_the_operator_gave_is_warned_about_but_never_charged(
    auth: Auth, provider: MockBilling, shop: Shop
) -> None:
    await put_on(auth, shop, "essential")
    await use_chats(auth, shop, 150)
    await auth.worker.clean_up()
    [letter] = await letters(auth, shop)
    assert letter["subject"] == "[MOCK] You've used all your chats"
    assert "Calls aren't affected" in letter["text"] and "$" not in letter["text"]
    refused(await shop.http.post("subscription/cancel"), 409, "no_subscription")
    refused(await shop.http.post("subscription/portal"), 409, "no_subscription")


# The operator


async def test_the_operator_cannot_change_a_plan_that_is_paid_for(
    auth: Auth, provider: MockBilling, buyer: Shop
) -> None:
    await subscribe(buyer)
    with pytest.raises(AppError) as caught:
        await put_on(auth, buyer, "premier")
    assert caught.value.code == "pays_for_its_plan"
    says_now(provider, buyer, status="ended", ends_at=datetime.now(UTC))
    await post(buyer, "refresh")
    await put_on(auth, buyer, "premier")  # once it has ended, a plan can be given
    found = await buyer.get("subscription")
    assert (found["plan"]["name"], found["standing"], found["pays"]) == ("Premier", "ok", False)
    # The old subscription's record doesn't take it away again.
    assert (await post(buyer, "refresh"))["standing"] == "ok"
    await put_on(auth, buyer, None)
    assert (await buyer.get("subscription"))["standing"] == "plan_needed"


async def test_changes_are_in_the_audit_log(auth: Auth, provider: MockBilling, buyer: Shop) -> None:
    await subscribe(buyer)
    await post(buyer, "change", plan="executive")
    await post(buyer, "cancel")
    query = select(AuditEntry).where(AuditEntry.action.like("subscription.%"))
    found = await rows(auth, buyer, query.order_by(AuditEntry.id))
    assert [(e.actor_type, e.action) for e in found] == [
        ("user", "subscription.checkout"),
        ("user", "subscription.change_plan"),
        ("user", "subscription.cancel"),
    ]
    assert await rows(auth, buyer, select(Tenant.plan_required)) == [True]
    assert plans.GRACE == timedelta(days=5)
