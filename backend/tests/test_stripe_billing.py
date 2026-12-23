"""The Stripe adapter: what it sends and how it reads replies. Nothing reaches Stripe."""

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx2
import pytest

from app.integrations.ports import BillingError, InvalidSignature
from app.integrations.stripe.billing import StripeBilling

SECRET = "whsec_" + "example"
TENANT = uuid4()
START, END = 1_800_000_000, 1_802_678_400


def subscription(**changes: Any) -> dict[str, Any]:
    return {
        "id": "sub_1",
        "object": "subscription",
        "created": START,
        "status": "active",
        "billing_cycle_anchor": START,
        "cancel_at": None,
        "cancel_at_period_end": False,
        "ended_at": None,
        "latest_invoice": None,
        "metadata": {"tenant_id": str(TENANT), "plan_key": "professional"},
        "items": {
            "object": "list",
            "data": [
                {
                    "id": "si_1",
                    "object": "subscription_item",
                    "current_period_start": START,
                    "current_period_end": END,
                    "price": {"id": "price_1", "object": "price", "unit_amount": 5999},
                }
            ],
        },
    } | changes


def listed(*found: dict[str, Any]) -> dict[str, Any]:
    return {"object": "list", "data": list(found), "has_more": False}


class Server:
    """Answers as Stripe would, and keeps what it was asked."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.asked: list[tuple[str, dict[str, str], str | None]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        what = f"{request.method} {request.url.path.removeprefix('/v1/')}"
        sent = parse_qs(request.content.decode() or request.url.query.decode())
        fields = {k: v[0] for k, v in sent.items()}
        self.asked.append((what, fields, request.headers.get("idempotency-key")))
        answer = self.answers.get(what)
        if answer is None and what.startswith("GET products/"):
            answer = {"id": what.removeprefix("GET products/"), "object": "product"}
        assert answer is not None, f"unexpected request: {what}"
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx2.Response(status, json=body)

    def sent(self, what: str) -> dict[str, str]:
        [fields] = [fields for name, fields, _ in self.asked if name == what]
        return fields


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
async def stripe(server: Server) -> AsyncIterator[StripeBilling]:
    billing = StripeBilling("sk_" + "test_example", SECRET)
    await billing._http._client_async.aclose()
    billing._http._client_async = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    yield billing
    await billing.close()


def signed(event: dict[str, Any], secret: str = SECRET, at: float | None = None) -> tuple[Any, str]:
    payload = json.dumps(event).encode()
    stamp = int(at or time.time())
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, f"t={stamp},v1={digest}"


def event(kind: str = "customer.subscription.updated", **changes: Any) -> dict[str, Any]:
    return {
        "id": "evt_1",
        "object": "event",
        "type": kind,
        "data": {"object": subscription(**changes)},
    }


async def test_a_signed_notice_names_the_business(stripe: StripeBilling) -> None:
    assert stripe.mode == "test"
    found = stripe.read_notice(*signed(event()))
    assert found and (found.id, found.tenant_id) == ("evt_1", str(TENANT))
    assert stripe.read_notice(*signed(event("invoice.paid"))) is None
    assert stripe.read_notice(*signed(event(metadata={}))) is None  # not one of ours


async def test_a_forged_altered_or_old_notice_is_refused(stripe: StripeBilling) -> None:
    payload, signature = signed(event())
    for body, header in (
        (payload, ""),
        (payload.replace(b"professional", b"premier"), signature),
        signed(event(), "whsec_" + "other"),
        signed(event(), at=time.time() - 3600),
        (b"not json", signature),
    ):
        with pytest.raises(InvalidSignature):
            stripe.read_notice(body, header)


async def test_checkout_closes_earlier_pages_and_asks_for_the_plans_price(
    stripe: StripeBilling, server: Server
) -> None:
    server.answers = {
        "GET checkout/sessions": listed({"id": "cs_old", "object": "checkout.session"}),
        "POST checkout/sessions/cs_old/expire": {"id": "cs_old", "object": "checkout.session"},
        "GET products/vea-plan-professional": (
            404,
            {"error": {"type": "invalid_request_error", "code": "resource_missing"}},
        ),
        "POST products": {"id": "vea-plan-professional", "object": "product"},
        "POST checkout/sessions": {
            "id": "cs_new",
            "object": "checkout.session",
            "url": "https://checkout.example/pay",
        },
    }
    url = await stripe.checkout(
        customer_id="cus_1",
        tenant_id=TENANT,
        plan_key="professional",
        plan_name="Professional",
        price_cents=5999,
        paid_url="https://app.example.com/billing?paid=1",
        back_url="https://app.example.com/billing",
    )
    assert url == "https://checkout.example/pay"
    assert server.sent("GET checkout/sessions")["status"] == "open"
    sent = server.sent("POST checkout/sessions")
    assert {
        "mode": "subscription",
        "customer": "cus_1",
        "line_items[0][price_data][unit_amount]": "5999",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][recurring][interval]": "month",
        "subscription_data[metadata][tenant_id]": str(TENANT),
        "subscription_data[metadata][plan_key]": "professional",
    }.items() <= sent.items()


async def test_a_subscription_is_read_from_stripe(stripe: StripeBilling, server: Server) -> None:
    server.answers["GET subscriptions"] = listed(
        subscription(id="sub_old", status="canceled", ended_at=START, created=START + 9),
        subscription(id="sub_never", status="incomplete", created=START + 99),
        subscription(cancel_at_period_end=True),
    )
    found = await stripe.subscription("cus_1")
    assert found is not None
    assert (found.id, found.status, found.price_cents) == ("sub_1", "active", 5999)
    assert found.period_ends_at == found.ends_at == datetime.fromtimestamp(END, UTC)
    assert (found.tenant_id, found.plan_key) == (str(TENANT), "professional")
    assert server.sent("GET subscriptions")["status"] == "all"

    server.answers["GET subscriptions"] = listed(subscription(status="incomplete"))
    assert await stripe.subscription("cus_1") is None


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [("past_due", "past_due"), ("unpaid", "past_due"), ("canceled", "ended")],
)
async def test_what_stripes_statuses_mean_here(
    stripe: StripeBilling, server: Server, theirs: str, ours: str
) -> None:
    server.answers["GET subscriptions"] = listed(subscription(status=theirs))
    found = await stripe.subscription("cus_1")
    assert found and found.status == ours


@pytest.mark.parametrize(("now", "proration"), [(True, "always_invoice"), (False, "none")])
async def test_a_change_of_plan_is_all_or_nothing(
    stripe: StripeBilling, server: Server, now: bool, proration: str
) -> None:
    server.answers = {
        "GET subscriptions/sub_1": subscription(),
        "POST subscriptions/sub_1": subscription(),
    }

    async def change() -> None:
        await stripe.change_plan(
            "sub_1", plan_key="executive", plan_name="Executive", price_cents=12999, charge_now=now
        )

    await change()
    sent = server.sent("POST subscriptions/sub_1")
    assert {
        "items[0][id]": "si_1",
        "items[0][price_data][unit_amount]": "12999",
        "metadata[plan_key]": "executive",
        "proration_behavior": proration,
        "payment_behavior": "error_if_incomplete",
    }.items() <= sent.items()
    server.answers["POST subscriptions/sub_1"] = (
        402,
        {"error": {"type": "card_error", "code": "card_declined", "message": "Private"}},
    )
    with pytest.raises(BillingError) as caught:
        await change()
    assert caught.value.failure == "declined"
    server.answers["POST subscriptions/sub_1"] = (401, {"error": {"type": "x", "message": "k"}})
    with pytest.raises(BillingError) as caught:
        await change()
    assert caught.value.failure == "unavailable"


async def test_the_cost_of_an_upgrade_is_stripes_own_sum(
    stripe: StripeBilling, server: Server
) -> None:
    server.answers = {
        "GET subscriptions/sub_1": subscription(),
        "POST invoices/create_preview": {"object": "invoice", "amount_due": 3456},
    }
    cost = await stripe.upgrade_cost(
        "sub_1", plan_key="executive", plan_name="Executive", price_cents=12999
    )
    assert cost == 3456
    sent = server.sent("POST invoices/create_preview")
    assert sent["subscription_details[proration_behavior]"] == "always_invoice"


Charge = Callable[[], Any]


@pytest.fixture
def charge(stripe: StripeBilling) -> Charge:
    return lambda: stripe.charge_extra_minutes(
        charge_id=UUID(int=7),
        customer_id="cus_1",
        subscription_id="sub_1",
        minutes=12,
        minute_cents=35,
        description="Extra call minutes",
    )


def renewal(status: str) -> dict[str, Any]:
    return {"latest_invoice": {"id": "in_1", "object": "invoice", "status": status}}


@pytest.mark.parametrize(
    ("found", "field", "target"),
    [
        (renewal("draft"), "invoice", "in_1"),
        (renewal("paid"), "subscription", "sub_1"),
        ({"status": "canceled"}, "invoice", "in_alone"),
    ],
)
async def test_where_extra_minutes_are_billed(
    server: Server, charge: Charge, found: dict[str, Any], field: str, target: str
) -> None:
    server.answers = {
        "GET invoiceitems": listed(),
        "GET subscriptions/sub_1": subscription(**found),
        "POST invoices": {"id": "in_alone", "object": "invoice"},
        "POST invoiceitems": {"id": "ii_1", "object": "invoiceitem"},
    }
    assert await charge() == "ii_1"
    sent = server.sent("POST invoiceitems")
    assert (sent["quantity"], sent["price_data[unit_amount]"], sent[field]) == ("12", "35", target)
    assert sent["metadata[charge_id]"] == str(UUID(int=7))
    [key] = [k for what, _, k in server.asked if what == "POST invoiceitems"]
    assert key == f"{UUID(int=7)}:{target}"


async def test_extra_minutes_already_on_a_bill_are_not_added_again(
    server: Server, charge: Charge
) -> None:
    server.answers["GET invoiceitems"] = listed(
        {"id": "ii_other", "object": "invoiceitem", "metadata": {}},
        {"id": "ii_1", "object": "invoiceitem", "metadata": {"charge_id": str(UUID(int=7))}},
    )
    assert await charge() == "ii_1"
    assert [what for what, _, _ in server.asked] == ["GET invoiceitems"]


async def test_the_portal_offers_the_card_and_invoices_only(
    stripe: StripeBilling, server: Server
) -> None:
    server.answers = {
        "GET billing_portal/configurations": listed(),
        "POST billing_portal/configurations": {
            "id": "bpc_1",
            "object": "billing_portal.configuration",
        },
        "POST billing_portal/sessions": {
            "id": "bps_1",
            "object": "billing_portal.session",
            "url": "https://billing.example/p",
        },
    }
    assert await stripe.portal("cus_1", "https://app.example.com/billing")
    made = server.sent("POST billing_portal/configurations")
    assert "features[payment_method_update][enabled]" in made
    assert not any("subscription" in field for field in made)
