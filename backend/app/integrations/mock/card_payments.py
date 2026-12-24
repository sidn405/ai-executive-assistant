"""Development stand-in for customers paying a business. No card, no money: an account is ready at
once, and opening a payment page pays the invoice.

Kept in memory, so it is forgotten on restart. Tests use its extra fields to play the provider.
"""

import json
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from uuid import UUID, uuid4

from app.integrations.ports import (
    AccountState,
    BillingError,
    CardNotice,
    CardPayment,
    InvalidSignature,
)

SIGNATURE = "mock"


@dataclass
class MockCardPayments:
    name: str = "mock"
    mode: Literal["mock"] = "mock"
    accounts: dict[str, AccountState | None] = field(default_factory=dict)
    payments: dict[str, CardPayment] = field(default_factory=dict)
    started: list[dict[str, Any]] = field(default_factory=list)
    joins_at_once: bool = True
    pays_at_once: bool = True
    down: bool = False

    def _check(self) -> None:
        if self.down:
            raise BillingError("unavailable")

    def read_notice(self, payload: bytes, signature: str) -> CardNotice | None:
        if signature != SIGNATURE:
            raise InvalidSignature
        return CardNotice(**json.loads(payload))

    async def create_account(self, *, tenant_id: UUID, name: str, email: str, again: str) -> str:
        self._check()
        made = f"mock_account_{uuid4().hex}"
        self.accounts[made] = AccountState(self.joins_at_once, self.joins_at_once)
        return made

    async def onboarding(self, account_id: str, *, done_url: str, again_url: str) -> str:
        self._check()
        return done_url

    async def account(self, account_id: str) -> AccountState | None:
        self._check()
        return self.accounts.get(account_id)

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
        self._check()
        made = CardPayment(
            session_id=f"mock_session_{uuid4().hex}",
            document_id=str(document_id),
            status="open",
            url=paid_url,
            amount_cents=amount_cents,
            currency=currency,
        )
        self.started.append(
            {
                "account": account_id,
                "amount": amount_cents,
                "fee": fee_cents,
                "description": description,
                "paid_url": paid_url,
                "back_url": back_url,
            }
        )
        self.payments[made.session_id] = made
        if self.pays_at_once:
            self.pay(made.session_id)
        return made

    async def payment(self, account_id: str, session_id: str) -> CardPayment:
        self._check()
        if session_id not in self.payments:
            raise BillingError("unavailable")
        return self.payments[session_id]

    async def expire(self, account_id: str, session_id: str) -> None:
        self._check()
        if self.payments[session_id].status == "open":
            self.change(session_id, status="expired", url=None)

    def change(self, session_id: str, **changes: Any) -> None:
        self.payments[session_id] = replace(self.payments[session_id], **changes)

    def pay(self, session_id: str) -> str:
        payment_id = f"mock_payment_{uuid4().hex}"
        self.change(session_id, status="paid", url=None, payment_id=payment_id)
        return payment_id

    async def close(self) -> None:
        return None
