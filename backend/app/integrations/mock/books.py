"""Development stand-in for QuickBooks: a pretend company for each business, kept in memory and
forgotten on restart. Signing in comes straight back. Nothing leaves this computer.

Tests use its extra fields to play the provider.
"""

from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import UUID

from app.integrations.ports import BooksCompany, BooksError, BooksInvoice, BooksState


@dataclass
class PretendCompany:
    name: str = "Practice company (not real)"
    currency: str | None = "USD"
    charges_sales_tax: bool = True
    customers: dict[str, dict[str, Any]] = field(default_factory=dict)
    invoices: dict[str, BooksState] = field(default_factory=dict)
    sent: dict[str, BooksInvoice] = field(default_factory=dict)
    payments: list[dict[str, Any]] = field(default_factory=list)
    voided: list[str] = field(default_factory=list)
    answers: dict[str, str] = field(default_factory=dict)  # by `again`, to repeat them


@dataclass
class MockBooks:
    mode: Literal["mock"] = "mock"
    companies: dict[str, PretendCompany] = field(default_factory=dict)
    fails: BooksError | None = None  # every request, until cleared
    lost_answer: bool = False  # the next thing added is added, but the answer never arrives
    revoked: list[str] = field(default_factory=list)
    signed_in: int = 0

    def sign_in_url(self, *, redirect_uri: str, state: str, tenant_id: UUID) -> str:
        company = str(tenant_id.int)[-15:].lstrip("0") or "1"
        return f"{redirect_uri}?{urlencode({'code': 'mock', 'state': state, 'realmId': company})}"

    async def sign_in(self, *, code: str, redirect_uri: str, company_id: str) -> "MockCompany":
        if code != "mock":
            raise BooksError("signed_out")
        self.companies.setdefault(company_id, PretendCompany())
        return self.client(company_id, {})

    def client(self, company_id: str, stored: dict[str, Any]) -> "MockCompany":
        return MockCompany(
            self, company_id, self.companies.setdefault(company_id, PretendCompany())
        )


@dataclass
class MockCompany:
    books: MockBooks
    company_id: str
    theirs: PretendCompany

    def _check(self) -> None:
        if self.books.fails:
            raise self.books.fails

    def _answer(self, again: str, made: str) -> str:
        """Keeps what was made, then loses the answer if a test asks for that."""
        self.theirs.answers[again] = made
        if self.books.lost_answer:
            self.books.lost_answer = False
            raise BooksError("unavailable")
        return made

    def credentials(self) -> dict[str, Any]:
        self.books.signed_in += 1  # like the real one, new each time
        return {"refresh_token": f"mock-{self.books.signed_in}"}

    async def company(self) -> BooksCompany:
        self._check()
        c = self.theirs
        return BooksCompany(c.name, c.currency, c.charges_sales_tax)

    async def customer(self, *, name: str, email: str | None, phone: str | None, again: str) -> str:
        self._check()
        if again in self.theirs.answers:
            return self.theirs.answers[again]
        made = str(len(self.theirs.customers) + 1)
        self.theirs.customers[made] = {"name": name, "email": email, "phone": phone}
        return self._answer(again, made)

    async def item(self) -> str:
        self._check()
        return "1"

    async def find_invoice(self, number: str) -> BooksState | None:
        self._check()
        return next(
            (self.theirs.invoices[i] for i, s in self.theirs.sent.items() if s.number == number),
            None,
        )

    async def invoice(self, invoice_id: str) -> BooksState | None:
        self._check()
        return self.theirs.invoices.get(invoice_id)

    async def add_invoice(self, invoice: BooksInvoice, *, again: str) -> BooksState:
        self._check()
        if again not in self.theirs.answers:
            made = str(100 + len(self.theirs.invoices))
            total = sum(line.total_cents for line in invoice.lines) + invoice.tax_cents
            self.theirs.sent[made] = invoice
            self.theirs.invoices[made] = BooksState(made, total, total, invoice.note)
            self._answer(again, made)
        return self.theirs.invoices[self.theirs.answers[again]]

    async def pay(
        self, *, invoice_id: str, customer_id: str, amount_cents: int, day: date, again: str
    ) -> str:
        self._check()
        if again in self.theirs.answers:
            return self.theirs.answers[again]
        found = self.theirs.invoices[invoice_id]
        self.theirs.invoices[invoice_id] = replace(
            found, balance_cents=found.balance_cents - amount_cents
        )
        self.theirs.payments.append(
            {"invoice": invoice_id, "customer": customer_id, "cents": amount_cents, "day": day}
        )
        return self._answer(again, f"payment-{len(self.theirs.payments)}")

    async def void(self, invoice_id: str) -> None:
        self._check()
        self.theirs.voided.append(invoice_id)
        found = self.theirs.invoices[invoice_id]
        self.theirs.invoices[invoice_id] = replace(found, total_cents=0, balance_cents=0)

    async def revoke(self) -> None:
        self._check()
        self.books.revoked.append(self.company_id)

    async def close(self) -> None:
        return None
