"""Customers paying a business through Stripe Connect.

Each business has its own Stripe account with Stripe's full dashboard. It pays Stripe's fees and
Stripe carries its losses. Payments are made in that account ("direct charges"), so the money never
passes through the site's; the site's share is taken as an application fee.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import stripe
import structlog

from app.integrations.ports import (
    AccountState,
    BillingError,
    CardNotice,
    CardPayment,
    Dispute,
    InvalidSignature,
)
from app.integrations.stripe.billing import _errors

log = structlog.get_logger()

ACCOUNT = {"account.updated", "account.application.deauthorized"}
SESSION = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
}
PAYMENT = {
    "charge.refunded",
    "charge.refund.updated",
    "refund.failed",
    "charge.dispute.created",
    "charge.dispute.updated",
    "charge.dispute.closed",
}
# How far a dispute has got, the most pressing first. One Stripe closed or prevented is left out.
DISPUTES: dict[str, Dispute] = {
    "needs_response": "open",
    "appeal_needs_response": "open",
    "warning_needs_response": "asked",
    "under_review": "waiting",
    "appeal_under_review": "waiting",
    "warning_under_review": "asked",
    "lost": "lost",
    "won": "won",
}
HELD = {"open", "waiting", "lost"}  # the customer's bank has the money
OPEN_FOR = timedelta(hours=1)  # Stripe allows 30 minutes to 24 hours


class StripeConnect:
    name = "stripe"

    def __init__(self, secret_key: str, webhook_secret: str) -> None:
        self.mode: Literal["test", "live"] = "live" if "_live_" in secret_key[:9] else "test"
        self._webhook_secret = webhook_secret
        self._http = stripe.HTTPXClient(timeout=10)
        self._client = stripe.StripeClient(
            secret_key, http_client=self._http, max_network_retries=1
        )

    async def close(self) -> None:
        await self._http.close_async()  # type: ignore[no-untyped-call]

    def read_notice(self, payload: bytes, signature: str) -> CardNotice | None:
        try:
            self._client.construct_event(payload, signature, self._webhook_secret)
        except (stripe.SignatureVerificationError, ValueError) as error:
            raise InvalidSignature from error
        event: dict[str, Any] = json.loads(payload)
        account, kind = event.get("account"), event.get("type")
        # A live address is also told about test payments.
        if not account or event.get("livemode") is not (self.mode == "live"):
            return None
        about = event["data"]["object"]
        if kind in ACCOUNT:
            return CardNotice(event["id"], account)
        if kind in SESSION:
            return CardNotice(event["id"], account, session_id=about["id"])
        if kind in PAYMENT and about.get("payment_intent"):
            return CardNotice(event["id"], account, payment_id=about["payment_intent"])
        return None

    async def create_account(self, *, tenant_id: UUID, name: str, email: str, again: str) -> str:
        async with _errors("create_account"):
            account = await self._client.v2.core.accounts.create_async(
                {
                    "display_name": name,
                    "contact_email": email,
                    "dashboard": "full",
                    "identity": {"country": "us"},
                    "configuration": {
                        "merchant": {"capabilities": {"card_payments": {"requested": True}}}
                    },
                    "defaults": {
                        "currency": "usd",
                        "responsibilities": {
                            "fees_collector": "stripe",
                            "losses_collector": "stripe",
                        },
                    },
                    "metadata": {"tenant_id": str(tenant_id)},
                },
                {"idempotency_key": f"account:{tenant_id}:{again}"},
            )
        return account.id

    async def onboarding(self, account_id: str, *, done_url: str, again_url: str) -> str:
        async with _errors("onboarding"):
            link = await self._client.v2.core.account_links.create_async(
                {
                    "account": account_id,
                    "use_case": {
                        "type": "account_onboarding",
                        "account_onboarding": {
                            "collection_options": {"fields": "eventually_due"},
                            "return_url": done_url,
                            "refresh_url": again_url,
                        },
                    },
                }
            )
        return link.url

    async def account(self, account_id: str) -> AccountState | None:
        async with _errors("account"):
            try:
                # Stripe answers here for accounts made either way, and in one word.
                found = await self._client.v1.accounts.retrieve_async(account_id)
            except stripe.PermissionError:
                return None
        if getattr(found, "deleted", False):
            return None
        return AccountState(bool(found.details_submitted), bool(found.charges_enabled))

    async def start(
        self,
        *,
        account_id: str,
        document_id: UUID,
        amount_cents: int,
        currency: str,
        description: str,
        fee_cents: int,
        paid_url: str,
        back_url: str,
    ) -> CardPayment:
        labels = {"document_id": str(document_id)}
        async with _errors("start_payment"):
            session = await self._client.v1.checkout.sessions.create_async(
                {
                    "mode": "payment",
                    # Cards and their wallets only: paid at once, never days later.
                    "allowed_payment_method_types": ["card"],
                    "line_items": [
                        {
                            "quantity": 1,
                            "price_data": {
                                "currency": currency.lower(),
                                "product_data": {"name": description},
                                "unit_amount": amount_cents,
                            },
                        }
                    ],
                    "payment_intent_data": {
                        "description": description,
                        "metadata": labels,
                        **({"application_fee_amount": fee_cents} if fee_cents else {}),
                    },
                    "metadata": labels,
                    "expires_at": int((datetime.now(UTC) + OPEN_FOR).timestamp()),
                    "success_url": paid_url,
                    "cancel_url": back_url,
                },
                {"stripe_account": account_id},
            )
        found = _read(session)
        if not found.url:
            raise BillingError("unavailable")
        return found

    async def payment(self, account_id: str, session_id: str) -> CardPayment:
        async with _errors("payment"):
            session = await self._client.v1.checkout.sessions.retrieve_async(
                session_id,
                {"expand": ["payment_intent.latest_charge"]},
                {"stripe_account": account_id},
            )
            found = _read(session)
            intent = session.payment_intent
            charge = intent.latest_charge if isinstance(intent, stripe.PaymentIntent) else None
            if found.status != "paid" or not isinstance(charge, stripe.Charge):
                return found
            disputes: list[stripe.Dispute] = []
            if charge.disputed and found.payment_id:
                listed = await self._client.v1.disputes.list_async(
                    {"payment_intent": found.payment_id, "limit": 100},
                    {"stripe_account": account_id},
                )
                order = list(DISPUTES)
                disputes = sorted(
                    (d for d in listed.data if d.status in DISPUTES),
                    key=lambda d: order.index(d.status),
                )
        found = replace(found, refunded_cents=charge.amount_refunded)
        if not disputes:
            return found
        first = disputes[0]
        due = first.evidence_details.due_by if first.status.endswith("needs_response") else None
        return replace(
            found,
            disputed=any(DISPUTES[d.status] in HELD for d in disputes),
            dispute=DISPUTES[first.status],
            answer_by=datetime.fromtimestamp(due, UTC) if due else None,
        )

    async def expire(self, account_id: str, session_id: str) -> None:
        async with _errors("expire_payment"):
            try:
                await self._client.v1.checkout.sessions.expire_async(
                    session_id, {}, {"stripe_account": account_id}
                )
            except stripe.InvalidRequestError:
                log.info("payment_page_already_closed")  # paid or expired: asked for next


def _read(session: stripe.checkout.Session) -> CardPayment:
    status: Literal["open", "processing", "paid", "expired"]
    if session.payment_status == "paid":
        status = "paid"
    elif session.status == "complete":
        status = "processing"
    else:
        status = "open" if session.status == "open" else "expired"
    intent = session.payment_intent
    labels = session.metadata.to_dict() if session.metadata else {}
    return CardPayment(
        session_id=session.id,
        document_id=labels.get("document_id"),
        status=status,
        url=session.url if status == "open" else None,
        amount_cents=session.amount_total or 0,
        currency=(session.currency or "").upper(),
        payment_id=intent.id if isinstance(intent, stripe.PaymentIntent) else intent,
    )
