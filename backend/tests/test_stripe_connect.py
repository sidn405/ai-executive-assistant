"""The Stripe Connect adapter: what it sends and how it reads replies. Nothing reaches Stripe."""

import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4

import httpx2
import pytest

from app.integrations.ports import AccountState, BillingError, CardNotice, InvalidSignature
from app.integrations.stripe.connect import StripeConnect
from tests.test_stripe_billing import SECRET, signed

DOCUMENT = uuid4()
SESSIONS = "/v1/checkout/sessions"


class Server:
    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.asked: list[tuple[str, dict[str, Any], httpx2.Headers]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        what = f"{request.method} {request.url.path}"
        body = request.content.decode()
        fields: dict[str, Any] = (
            json.loads(body)
            if body.startswith("{")
            else {k: v[0] for k, v in parse_qs(body or request.url.query.decode()).items()}
        )
        self.asked.append((what, fields, request.headers))
        answer = self.answers[what]
        status, content = answer if isinstance(answer, tuple) else (200, answer)
        return httpx2.Response(status, json=content)


@pytest.fixture
def server() -> Server:
    return Server()


async def adapter(server: Server, key: str) -> StripeConnect:
    connect = StripeConnect(key, SECRET)
    await connect._http._client_async.aclose()
    connect._http._client_async = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    return connect


@pytest.fixture
async def connect(server: Server) -> AsyncIterator[StripeConnect]:
    made = await adapter(server, "sk_" + "test_example")
    yield made
    await made.close()


def session(**changes: Any) -> dict[str, Any]:
    return {
        "id": "cs_1",
        "object": "checkout.session",
        "status": "open",
        "payment_status": "unpaid",
        "url": "https://checkout.example/cs_1",
        "amount_total": 24000,
        "currency": "usd",
        "metadata": {"document_id": str(DOCUMENT)},
        "payment_intent": None,
    } | changes


def paid(**charge: Any) -> dict[str, Any]:
    return session(
        status="complete",
        payment_status="paid",
        url=None,
        payment_intent={
            "id": "pi_1",
            "object": "payment_intent",
            "latest_charge": {
                "id": "ch_1",
                "object": "charge",
                "amount_refunded": 0,
                "disputed": False,
            }
            | charge,
        },
    )


def event(kind: str, about: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "id": "evt_1",
        "object": "event",
        "type": kind,
        "account": "acct_1",
        "livemode": False,
        "data": {"object": about},
    } | changes


async def test_the_page_is_made_in_the_businesses_account_with_the_sites_share(
    connect: StripeConnect, server: Server
) -> None:
    server.answers[f"POST {SESSIONS}"] = session()
    made = await connect.start(
        account_id="acct_1",
        document_id=DOCUMENT,
        amount_cents=24000,
        currency="USD",
        description="Invoice 1001",
        fee_cents=240,
        paid_url="https://app.example/pay?done=1#t",
        back_url="https://app.example/pay#t",
    )
    assert (made.session_id, made.status, made.url) == (
        "cs_1",
        "open",
        "https://checkout.example/cs_1",
    )
    assert (made.document_id, made.amount_cents, made.currency) == (str(DOCUMENT), 24000, "USD")
    [(_, sent, headers)] = server.asked
    assert headers["stripe-account"] == "acct_1"
    assert sent["payment_intent_data[application_fee_amount]"] == "240"
    assert sent["line_items[0][price_data][unit_amount]"] == "24000"
    assert sent["line_items[0][price_data][currency]"] == "usd"
    assert sent["allowed_payment_method_types[0]"] == "card"
    assert sent["metadata[document_id]"] == str(DOCUMENT)
    assert 3500 < int(sent["expires_at"]) - time.time() <= 3600


def dispute(status: str, due_by: int | None) -> dict[str, Any]:
    return {
        "id": "dp_1",
        "object": "dispute",
        "status": status,
        "evidence_details": {"due_by": due_by},
    }


async def test_what_became_of_a_payment(connect: StripeConnect, server: Server) -> None:
    path = f"GET {SESSIONS}/cs_1"
    for answer, status in (
        (session(), "open"),
        (session(status="expired", url=None), "expired"),
        (session(status="complete", url=None, payment_intent="pi_1"), "processing"),
        (paid(), "paid"),
    ):
        server.answers[path] = answer
        assert (await connect.payment("acct_1", "cs_1")).status == status
    assert all(headers["stripe-account"] == "acct_1" for _, _, headers in server.asked)
    server.answers[path] = paid(amount_refunded=500, disputed=True)
    due = datetime(2027, 1, 8, 23, 59, 59, tzinfo=UTC)
    for status, held, far, by in (
        ("needs_response", True, "open", due),
        ("appeal_needs_response", True, "open", due),
        ("under_review", True, "waiting", None),
        ("appeal_under_review", True, "waiting", None),
        ("lost", True, "lost", None),
        ("won", False, "won", None),
        ("warning_needs_response", False, "asked", due),  # an inquiry: the money stays put
        ("warning_under_review", False, "asked", None),
        ("warning_closed", False, None, None),
        ("prevented", False, None, None),
    ):
        server.answers["GET /v1/disputes"] = {
            "object": "list",
            "data": [dispute(status, int(due.timestamp()))],
        }
        found = await connect.payment("acct_1", "cs_1")
        assert (found.payment_id, found.refunded_cents, found.disputed) == ("pi_1", 500, held)
        assert (found.dispute, found.answer_by) == (far, by)
    # Several at once: the one that needs an answer is shown, and money held by any counts.
    server.answers["GET /v1/disputes"] = {
        "object": "list",
        "data": [dispute("won", None), dispute("lost", None), dispute("warning_needs_response", 9)],
    }
    found = await connect.payment("acct_1", "cs_1")
    assert (found.dispute, found.disputed) == ("asked", True)


async def test_closing_a_page(connect: StripeConnect, server: Server) -> None:
    path = f"POST {SESSIONS}/cs_1/expire"
    server.answers[path] = session(status="expired")
    await connect.expire("acct_1", "cs_1")
    refusal = {"error": {"type": "invalid_request_error", "message": "Not open"}}
    server.answers[path] = (400, refusal)
    await connect.expire("acct_1", "cs_1")  # paid or closed meanwhile
    server.answers[path] = (401, {"error": {"type": "invalid_request_error", "message": "Key"}})
    with pytest.raises(BillingError):
        await connect.expire("acct_1", "cs_1")


async def test_an_account_is_the_businesses_own(connect: StripeConnect, server: Server) -> None:
    server.answers["POST /v2/core/accounts"] = {"id": "acct_1", "object": "v2.core.account"}
    tenant = uuid4()
    made = await connect.create_account(
        tenant_id=tenant, name="Example", email="a@example.com", again="first"
    )
    assert made == "acct_1"
    [(_, sent, headers)] = server.asked
    assert sent["dashboard"] == "full"
    assert sent["defaults"]["responsibilities"] == {
        "fees_collector": "stripe",
        "losses_collector": "stripe",
    }
    assert sent["metadata"] == {"tenant_id": str(tenant)}
    assert headers["idempotency-key"] == f"account:{tenant}:first"

    server.answers["POST /v2/core/account_links"] = {
        "object": "v2.core.account_link",
        "url": "https://connect.example/1",
    }
    url = await connect.onboarding(
        "acct_1", done_url="https://app.example/a", again_url="https://app.example/b"
    )
    assert url == "https://connect.example/1"
    asked = server.asked[-1][1]
    assert asked["account"] == "acct_1"
    assert asked["use_case"]["account_onboarding"]["return_url"] == "https://app.example/a"

    path = "GET /v1/accounts/acct_1"
    server.answers[path] = {
        "id": "acct_1",
        "object": "account",
        "details_submitted": True,
        "charges_enabled": False,
    }
    assert await connect.account("acct_1") == AccountState(submitted=True, ready=False)
    server.answers[path] = (403, {"error": {"type": "invalid_request_error", "message": "No"}})
    assert await connect.account("acct_1") is None
    server.answers[path] = (500, {"error": {"type": "api_error", "message": "Down"}})
    with pytest.raises(BillingError):
        await connect.account("acct_1")


async def test_notices_name_the_account(connect: StripeConnect) -> None:
    def read(given: dict[str, Any]) -> CardNotice | None:
        return connect.read_notice(*signed(given))

    assert read(event("account.updated", {"id": "acct_1"})) == CardNotice("evt_1", "acct_1")
    assert read(event("checkout.session.completed", {"id": "cs_1"})) == CardNotice(
        "evt_1", "acct_1", session_id="cs_1"
    )
    assert read(event("charge.refunded", {"id": "ch_1", "payment_intent": "pi_1"})) == CardNotice(
        "evt_1", "acct_1", payment_id="pi_1"
    )
    assert read(event("charge.refunded", {"id": "ch_1", "payment_intent": None})) is None
    assert read(event("customer.created", {"id": "cus_1"})) is None
    assert read(event("account.updated", {}, livemode=True)) is None  # not for test mode
    own = event("account.updated", {})
    del own["account"]
    assert read(own) is None  # about the site's own account
    payload, signature = signed(event("account.updated", {}))
    for body, header in ((payload + b" ", signature), (payload, ""), signed({}, "whsec_" + "no")):
        with pytest.raises(InvalidSignature):
            connect.read_notice(body, header)


async def test_a_live_key_reads_only_live_notices(server: Server) -> None:
    live = await adapter(server, "sk_" + "live_example")
    assert live.mode == "live"
    assert live.read_notice(*signed(event("account.updated", {}))) is None
    assert live.read_notice(*signed(event("account.updated", {}, livemode=True)))
    await live.close()
