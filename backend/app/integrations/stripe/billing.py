"""Stripe. Cards are entered on Stripe's own pages, so card details never reach this application."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

import stripe
import structlog
from stripe.params import InvoiceItemCreateParams

from app.integrations.ports import (
    BillingError,
    BillingNotice,
    InvalidSignature,
    PaidSubscription,
)

log = structlog.get_logger()

NOTICES = {
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
}
STATUSES: dict[str, Literal["active", "past_due", "ended"]] = {
    "active": "active",
    "trialing": "active",
    "past_due": "past_due",
    "unpaid": "past_due",
    "paused": "past_due",
    "canceled": "ended",
}  # "incomplete" and "incomplete_expired" are left out: the first payment never went through
EXTRA_MINUTES = "vea-extra-minutes"


class StripeBilling:
    name = "stripe"

    def __init__(self, secret_key: str, webhook_secret: str) -> None:
        self.mode: Literal["test", "live"] = "live" if "_live_" in secret_key[:9] else "test"
        self._webhook_secret = webhook_secret
        self._http = stripe.HTTPXClient(timeout=10)
        self._client = stripe.StripeClient(
            secret_key, http_client=self._http, max_network_retries=1
        )
        self._stripe = self._client.v1

    async def close(self) -> None:
        await self._http.close_async()  # type: ignore[no-untyped-call]

    def read_notice(self, payload: bytes, signature: str) -> BillingNotice | None:
        try:
            self._client.construct_event(payload, signature, self._webhook_secret)
        except (stripe.SignatureVerificationError, ValueError) as error:
            raise InvalidSignature from error
        event: dict[str, Any] = json.loads(payload)
        if event.get("type") not in NOTICES:
            return None
        tenant_id = (event["data"]["object"].get("metadata") or {}).get("tenant_id")
        return BillingNotice(event["id"], tenant_id) if tenant_id else None

    async def create_customer(self, *, tenant_id: UUID, name: str, email: str) -> str:
        async with _errors("create_customer"):
            customer = await self._stripe.customers.create_async(
                {"name": name, "email": email, "metadata": {"tenant_id": str(tenant_id)}}
            )
        return customer.id

    async def checkout(
        self,
        *,
        customer_id: str,
        tenant_id: UUID,
        plan_key: str,
        plan_name: str,
        price_cents: int,
        paid_url: str,
        back_url: str,
    ) -> str:
        async with _errors("checkout"):
            sessions = self._stripe.checkout.sessions
            earlier = await sessions.list_async({"customer": customer_id, "status": "open"})
            for session in earlier.data:
                await sessions.expire_async(session.id)
            product = await self._product(f"vea-plan-{plan_key}", f"{plan_name} plan")
            created = await sessions.create_async(
                {
                    "mode": "subscription",
                    "customer": customer_id,
                    # Cards only: a bank payment can take days to go through or fail.
                    "allowed_payment_method_types": ["card"],
                    "line_items": [
                        {
                            "quantity": 1,
                            "price_data": {
                                "currency": "usd",
                                "product": product,
                                "unit_amount": price_cents,
                                "recurring": {"interval": "month"},
                            },
                        }
                    ],
                    "subscription_data": {
                        "metadata": {"tenant_id": str(tenant_id), "plan_key": plan_key}
                    },
                    "success_url": paid_url,
                    "cancel_url": back_url,
                }
            )
        if not created.url:
            raise BillingError("unavailable")
        return created.url

    async def subscription(self, customer_id: str) -> PaidSubscription | None:
        async with _errors("subscription"):
            listed = await self._stripe.subscriptions.list_async(
                {"customer": customer_id, "status": "all", "limit": 100}
            )
        started = [s for s in listed.data if s.status in STATUSES]
        live = [s for s in started if STATUSES[s.status] != "ended"]
        if len(live) > 1:
            log.error("billing_two_subscriptions", count=len(live))
        found = max(live or started, key=lambda s: s.created, default=None)
        if found is None:
            return None
        item, labels = found.items.data[0], found.metadata.to_dict()
        ends = found.ended_at or found.cancel_at
        if ends is None and found.cancel_at_period_end:
            ends = item.current_period_end
        return PaidSubscription(
            id=found.id,
            tenant_id=labels.get("tenant_id"),
            plan_key=labels.get("plan_key"),
            price_cents=item.price.unit_amount or 0,
            status=STATUSES[found.status],
            started_at=_time(found.billing_cycle_anchor),
            period_starts_at=_time(item.current_period_start),
            period_ends_at=_time(item.current_period_end),
            ends_at=_time(ends) if ends else None,
        )

    async def upgrade_cost(
        self, subscription_id: str, *, plan_key: str, plan_name: str, price_cents: int
    ) -> int:
        async with _errors("upgrade_cost"):
            found = await self._stripe.subscriptions.retrieve_async(subscription_id)
            product = await self._product(f"vea-plan-{plan_key}", f"{plan_name} plan")
            preview = await self._stripe.invoices.create_preview_async(
                {
                    "subscription": subscription_id,
                    "subscription_details": {
                        "proration_behavior": "always_invoice",
                        "items": [
                            {
                                "id": found.items.data[0].id,
                                "price_data": {
                                    "currency": "usd",
                                    "product": product,
                                    "unit_amount": price_cents,
                                    "recurring": {"interval": "month"},
                                },
                            }
                        ],
                    },
                }
            )
        return preview.amount_due

    async def change_plan(
        self,
        subscription_id: str,
        *,
        plan_key: str,
        plan_name: str,
        price_cents: int,
        charge_now: bool,
    ) -> None:
        async with _errors("change_plan"):
            found = await self._stripe.subscriptions.retrieve_async(subscription_id)
            product = await self._product(f"vea-plan-{plan_key}", f"{plan_name} plan")
            await self._stripe.subscriptions.update_async(
                subscription_id,
                {
                    "items": [
                        {
                            "id": found.items.data[0].id,
                            "price_data": {
                                "currency": "usd",
                                "product": product,
                                "unit_amount": price_cents,
                                "recurring": {"interval": "month"},
                            },
                        }
                    ],
                    "metadata": {"plan_key": plan_key},  # other labels are kept
                    "proration_behavior": "always_invoice" if charge_now else "none",
                    # A declined card refuses the change instead of leaving it half made.
                    "payment_behavior": "error_if_incomplete",
                },
            )

    async def set_cancelled(self, subscription_id: str, cancelled: bool) -> None:
        async with _errors("set_cancelled"):
            await self._stripe.subscriptions.update_async(
                subscription_id, {"cancel_at_period_end": cancelled}
            )

    async def portal(self, customer_id: str, back_url: str) -> str:
        """Plans are changed and cancelled in the app only, so Stripe's page offers neither."""
        async with _errors("portal"):
            configurations = self._stripe.billing_portal.configurations
            listed = await configurations.list_async({"active": True, "limit": 100})
            ours = next(
                (c.id for c in listed.data if (c.metadata and c.metadata.to_dict().get("vea"))),
                None,
            )
            if ours is None:
                created = await configurations.create_async(
                    {
                        "metadata": {"vea": "1"},
                        "features": {
                            "payment_method_update": {"enabled": True},
                            "invoice_history": {"enabled": True},
                        },
                    }
                )
                ours = created.id
            session = await self._stripe.billing_portal.sessions.create_async(
                {"customer": customer_id, "configuration": ours, "return_url": back_url}
            )
        return session.url

    async def charge_extra_minutes(
        self,
        *,
        charge_id: UUID,
        customer_id: str,
        subscription_id: str,
        minutes: int,
        minute_cents: int,
        description: str,
    ) -> str:
        key = str(charge_id)
        async with _errors("charge_extra_minutes"):
            # Looked for first: a repeat may come after Stripe has forgotten the request's key.
            items = await self._stripe.invoice_items.list_async(
                {"customer": customer_id, "limit": 100}
            )
            for item in items.data:
                if item.metadata and item.metadata.to_dict().get("charge_id") == key:
                    return item.id
            found = await self._stripe.subscriptions.retrieve_async(
                subscription_id, {"expand": ["latest_invoice"]}
            )
            where: Literal["invoice", "subscription"] = "invoice"
            latest = found.latest_invoice
            if STATUSES.get(found.status) == "ended":
                invoice = await self._stripe.invoices.create_async(
                    {
                        "customer": customer_id,
                        "auto_advance": True,
                        "pending_invoice_items_behavior": "exclude",
                        "metadata": {"charge_id": key},
                    },
                    {"idempotency_key": f"{key}:invoice"},
                )
                target = invoice.id
            elif isinstance(latest, stripe.Invoice) and latest.status == "draft":
                target = latest.id  # the renewal's, open for about an hour
            else:
                where, target = "subscription", subscription_id  # goes on the next one
            details: InvoiceItemCreateParams = {
                "customer": customer_id,
                "quantity": minutes,
                "price_data": {
                    "currency": "usd",
                    "product": await self._product(EXTRA_MINUTES, "Extra call minutes"),
                    "unit_amount": minute_cents,
                },
                "description": description,
                "metadata": {"charge_id": key},
            }
            details[where] = target
            created = await self._stripe.invoice_items.create_async(
                details, {"idempotency_key": f"{key}:{target}"}
            )
        return created.id

    async def _product(self, product_id: str, name: str) -> str:
        """Made on first use, so nothing has to be set up in Stripe's dashboard."""
        try:
            await self._stripe.products.retrieve_async(product_id)
        except stripe.InvalidRequestError as error:
            if error.code != "resource_missing":
                raise
            try:
                await self._stripe.products.create_async({"id": product_id, "name": name})
            except stripe.InvalidRequestError as again:
                if again.code != "resource_already_exists":  # someone else just made it
                    raise
        return product_id


def _time(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


@asynccontextmanager
async def _errors(action: str) -> AsyncIterator[None]:
    try:
        yield
    except stripe.StripeError as error:
        declined = isinstance(error, stripe.CardError)
        # Never the message: it can name the customer.
        log.warning(
            "billing_failed", action=action, error_type=type(error).__name__, code=error.code
        )
        raise BillingError("declined" if declined else "unavailable") from error
