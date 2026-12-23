"""Development stand-in for the payment provider. No card, no money: subscribing succeeds at once.

Kept in memory, so it is forgotten on restart. Tests use its extra methods to play the provider.
"""

import json
from calendar import monthrange
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from app.integrations.ports import (
    BillingError,
    BillingNotice,
    InvalidSignature,
    PaidSubscription,
)

SIGNATURE = "mock"


def month_after(at: datetime) -> datetime:
    year, month = at.year + at.month // 12, at.month % 12 + 1
    return at.replace(year=year, month=month, day=min(at.day, monthrange(year, month)[1]))


@dataclass
class MockBilling:
    name: str = "mock"
    mode: Literal["mock"] = "mock"
    subscriptions: dict[str, PaidSubscription] = field(default_factory=dict)  # by customer
    charges: dict[UUID, dict[str, Any]] = field(default_factory=dict)
    paid_now: list[int] = field(default_factory=list)  # what upgrades cost
    declines: bool = False
    down: bool = False

    def _check(self) -> None:
        if self.down:
            raise BillingError("unavailable")

    def _by_id(self, subscription_id: str) -> tuple[str, PaidSubscription]:
        return next((c, s) for c, s in self.subscriptions.items() if s.id == subscription_id)

    def read_notice(self, payload: bytes, signature: str) -> BillingNotice | None:
        if signature != SIGNATURE:
            raise InvalidSignature
        event = json.loads(payload)
        return BillingNotice(event["id"], event["tenant_id"]) if event.get("tenant_id") else None

    async def create_customer(self, *, tenant_id: UUID, name: str, email: str) -> str:
        self._check()
        return f"mock_customer_{uuid4().hex}"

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
        self._check()
        now = datetime.now(UTC).replace(microsecond=0)
        self.subscriptions[customer_id] = PaidSubscription(
            id=f"mock_subscription_{uuid4().hex}",
            tenant_id=str(tenant_id),
            plan_key=plan_key,
            price_cents=price_cents,
            status="active",
            started_at=now,
            period_starts_at=now,
            period_ends_at=month_after(now),
            ends_at=None,
        )
        return paid_url

    async def subscription(self, customer_id: str) -> PaidSubscription | None:
        self._check()
        return self.subscriptions.get(customer_id)

    async def upgrade_cost(
        self, subscription_id: str, *, plan_key: str, plan_name: str, price_cents: int
    ) -> int:
        self._check()
        _, found = self._by_id(subscription_id)
        length = found.period_ends_at - found.period_starts_at
        left = max(0.0, (found.period_ends_at - datetime.now(UTC)) / length)
        return round((price_cents - found.price_cents) * left)

    async def change_plan(
        self,
        subscription_id: str,
        *,
        plan_key: str,
        plan_name: str,
        price_cents: int,
        charge_now: bool,
    ) -> None:
        self._check()
        customer, found = self._by_id(subscription_id)
        if charge_now:
            if self.declines:
                raise BillingError("declined")
            self.paid_now.append(
                await self.upgrade_cost(
                    subscription_id,
                    plan_key=plan_key,
                    plan_name=plan_name,
                    price_cents=price_cents,
                )
            )
        self.subscriptions[customer] = replace(found, plan_key=plan_key, price_cents=price_cents)

    async def set_cancelled(self, subscription_id: str, cancelled: bool) -> None:
        self._check()
        customer, found = self._by_id(subscription_id)
        ends_at = found.period_ends_at if cancelled else None
        self.subscriptions[customer] = replace(found, ends_at=ends_at)

    async def portal(self, customer_id: str, back_url: str) -> str:
        self._check()
        return back_url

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
        self._check()
        self.charges[charge_id] = {
            "subscription_id": subscription_id,
            "minutes": minutes,
            "minute_cents": minute_cents,
            "description": description,
        }
        return f"mock_item_{charge_id.hex}"

    async def close(self) -> None:
        return None
