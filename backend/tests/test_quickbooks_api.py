"""The requests sent to QuickBooks, against a stand-in that answers as Intuit describes."""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest

from app.config import Settings
from app.dependencies import build_quickbooks
from app.integrations.ports import BooksError, BooksInvoice, BooksLine
from app.integrations.quickbooks import QuickBooks, QuickBooksCompany

COMPANY = "9130347957983546"
KEY = "A" * 43 + "="


@dataclass
class Intuit:
    """Keeps records in memory, by kind."""

    access: str = "access-1"
    refresh: str = "refresh-1"
    renewals: int = 0
    records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)
    refuse: httpx.Response | None = None
    taken: set[str] = field(default_factory=set)  # names of suppliers and employees
    usual_tax_code: str | None = "3"
    keeps_tax: bool = True  # False: always its own, whatever it is given

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "oauth.platform.intuit.com":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            assert (form["client_id"], form["client_secret"]) == ("app", "secret")
            if form["grant_type"] == "authorization_code":
                good = form["code"] == "code" and form["redirect_uri"] == "https://x.example/back"
            else:
                good = form["refresh_token"] == self.refresh
                self.renewals += 1
            if not good:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.access, self.refresh = f"access-{uuid4()}", f"refresh-{uuid4()}"
            return httpx.Response(
                200,
                json={
                    "access_token": self.access,
                    "refresh_token": self.refresh,
                    "expires_in": 3600,
                },
            )
        if url.host == "developer.api.intuit.com":
            assert request.headers["authorization"].startswith("Basic ")
            return httpx.Response(200)
        assert url.host == "sandbox-quickbooks.api.intuit.com"
        assert url.params["minorversion"] == "75"
        if request.headers["authorization"] != f"Bearer {self.access}":
            return httpx.Response(401, json={"fault": {"error": [{"code": "3200"}]}})
        if self.refuse:
            return self.refuse
        path = url.path.removeprefix(f"/v3/company/{COMPANY}/")
        if request.method == "GET":
            return httpx.Response(200, json=self.read(path, url.params))
        return self.write(path, url.params, json.loads(request.content))

    def read(self, path: str, params: httpx.QueryParams) -> dict[str, Any]:
        if path.startswith("companyinfo/"):
            return {"CompanyInfo": {"CompanyName": "Sandbox Company"}}
        if path == "preferences":
            return {
                "Preferences": {
                    "CurrencyPrefs": {"HomeCurrency": {"value": "USD"}},
                    "TaxPrefs": {"UsingSalesTax": True}
                    | (
                        {"TaxGroupCodeRef": {"value": self.usual_tax_code}}
                        if self.usual_tax_code
                        else {}
                    ),
                }
            }
        assert path == "query"
        found = re.fullmatch(r"SELECT \* FROM (\w+) WHERE (.*) MAXRESULTS 1", params["query"])
        assert found
        rows = self.records.get(found[1], [])
        for name, value in re.findall(r"(\w+) = '((?:[^'\\]|\\.)*)'", found[2]):
            wanted = re.sub(r"\\(.)", r"\1", value)
            rows = [r for r in rows if str(r.get(name)) == wanted]
        return {"QueryResponse": {found[1]: rows[:1]} if rows else {}}

    def write(self, path: str, params: httpx.QueryParams, body: dict[str, Any]) -> httpx.Response:
        kind = path.capitalize()
        rows = self.records.setdefault(kind, [])
        if params.get("operation") == "void":
            (row,) = [r for r in rows if r["Id"] == body["Id"]]
            if row["SyncToken"] != body["SyncToken"]:
                return fault("5010")
            row |= {"TotalAmt": 0, "Balance": 0}
            return httpx.Response(200, json={kind: row})
        if body.get("sparse"):
            (row,) = [r for r in rows if r["Id"] == body["Id"]]
            if row["SyncToken"] != body["SyncToken"]:
                return fault("5010")
            row |= {k: v for k, v in body.items() if k != "sparse"} | {"SyncToken": "4"}
            self.total(row)
            return httpx.Response(200, json={kind: row})
        again = params.get("requestid")
        if again and again in self.answers:
            return httpx.Response(200, json=self.answers[again])
        name = body.get("DisplayName")
        if name and (name in self.taken or any(r["DisplayName"] == name for r in rows)):
            return fault("6240")
        row = {"Id": str(len(rows) + 1), "SyncToken": "3", **body}
        if kind == "Invoice":
            self.total(row)
        rows.append(row)
        if again:
            self.answers[again] = {kind: row}
        return httpx.Response(200, json={kind: row})

    def total(self, row: dict[str, Any]) -> None:
        """Keeps a tax given with a code. Otherwise its own 8%, as the real one did."""
        lines = sum(x["Amount"] for x in row["Line"])
        tax = row.get("TxnTaxDetail")
        if tax and not (self.keeps_tax and "TxnTaxCodeRef" in tax):
            tax = {"TotalTax": round(lines * 0.08, 2), "TxnTaxCodeRef": {"value": "2"}}
            row["TxnTaxDetail"] = tax
        row["TotalAmt"] = row["Balance"] = round(lines + (tax["TotalTax"] if tax else 0), 2)


def fault(code: str) -> httpx.Response:
    detail = {"Message": "Private Person already exists", "Detail": "...", "code": code}
    return httpx.Response(400, json={"Fault": {"Error": [detail], "type": "ValidationFault"}})


@pytest.fixture
def intuit() -> Intuit:
    return Intuit()


@pytest.fixture
def client(intuit: Intuit) -> QuickBooksCompany:
    return app(intuit).client(
        COMPANY, {"access_token": "access-1", "refresh_token": "refresh-1", "expires_at": 9e12}
    )


def app(intuit: Intuit) -> QuickBooks:
    return QuickBooks("app", "secret", mode="sandbox", transport=httpx.MockTransport(intuit.handle))


def an_invoice(**changes: Any) -> BooksInvoice:
    return BooksInvoice(
        **{
            "number": "INV-0001",
            "customer_id": "1",
            "item_id": "7",
            "issued_on": date(2026, 12, 26),
            "due_on": date(2027, 1, 9),
            "lines": [BooksLine("Window cleaning", Decimal("1.5"), 3333, 5000)],
            "tax_cents": 413,
            "note": "ref",
            **changes,
        }
    )


async def test_signing_in(intuit: Intuit) -> None:
    site = app(intuit)
    url = site.sign_in_url(redirect_uri="https://x.example/back", state="signed", tenant_id=uuid4())
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://appcenter.intuit.com/connect/oauth2"
    )
    assert {k: v[0] for k, v in parse_qs(parts.query).items()} == {
        "client_id": "app",
        "redirect_uri": "https://x.example/back",
        "response_type": "code",
        "scope": "com.intuit.quickbooks.accounting",
        "state": "signed",
    }
    made = await site.sign_in(
        code="code", redirect_uri="https://x.example/back", company_id=COMPANY
    )
    found = await made.company()
    assert (found.name, found.currency, found.charges_sales_tax) == ("Sandbox Company", "USD", True)
    assert made.credentials()["refresh_token"] == intuit.refresh
    with pytest.raises(BooksError):
        await site.sign_in(code="no", redirect_uri="https://x.example/back", company_id=COMPANY)
    await made.revoke()
    assert json.loads(intuit.requests[-1].content) == {"token": intuit.refresh}
    await made.close()


async def test_an_expired_token_is_renewed_and_the_new_one_kept(
    intuit: Intuit, client: QuickBooksCompany
) -> None:
    intuit.access = "another"
    assert (await client.company()).name == "Sandbox Company"
    assert intuit.renewals == 1 and client.credentials()["refresh_token"] == intuit.refresh
    intuit.access = intuit.refresh = "ended there"
    with pytest.raises(BooksError) as refused:
        await client.company()
    assert refused.value.reason == "signed_out"


async def test_the_invoice_as_sent(intuit: Intuit, client: QuickBooksCompany) -> None:
    made = await client.add_invoice(an_invoice(), again="invoice-1")
    assert (made.total_cents, made.balance_cents, made.note) == (5413, 5413, "ref")
    request = intuit.requests[-1]
    assert request.url.params["requestid"] == "invoice-1"
    assert json.loads(request.content) == {
        "DocNumber": "INV-0001",
        "CustomerRef": {"value": "1"},
        "TxnDate": "2026-12-26",
        "DueDate": "2027-01-09",
        "PrivateNote": "ref",
        "Line": [
            {
                "Amount": 50.0,
                "Description": "Window cleaning",
                "DetailType": "SalesItemLineDetail",
                "SalesItemLineDetail": {
                    "ItemRef": {"value": "7"},
                    "Qty": 1.5,
                    "UnitPrice": 33.33,
                    "TaxCodeRef": {"value": "TAX"},
                },
            }
        ],
        "TxnTaxDetail": {"TotalTax": 4.13, "TxnTaxCodeRef": {"value": "3"}},
    }
    assert (await client.add_invoice(an_invoice(), again="invoice-1")).id == made.id
    assert len(intuit.records["Invoice"]) == 1
    await client.add_invoice(an_invoice(number="INV-0002", tax_cents=0), again="invoice-2")
    plain = json.loads(intuit.requests[-1].content)
    assert "TxnTaxDetail" not in plain
    assert plain["Line"][0]["SalesItemLineDetail"]["TaxCodeRef"] == {"value": "NON"}
    found = await client.find_invoice("INV-0002")
    assert found and found.id == "2" and await client.find_invoice("INV-0003") is None


async def test_without_a_usual_tax_code_the_tax_is_corrected(
    intuit: Intuit, client: QuickBooksCompany
) -> None:
    intuit.usual_tax_code = None
    made = await client.add_invoice(an_invoice(), again="i")
    assert made.total_cents == 5413 and len(intuit.records["Invoice"]) == 1
    first, second = [json.loads(r.content) for r in intuit.requests if r.method == "POST"]
    assert first["TxnTaxDetail"] == {"TotalTax": 4.13}
    assert (second["Id"], second["SyncToken"], second["sparse"]) == (made.id, "3", True)
    assert second["TxnTaxDetail"] == {"TotalTax": 4.13, "TxnTaxCodeRef": {"value": "2"}}
    assert second["Line"] == first["Line"]


async def test_a_tax_quickbooks_insists_on_is_reported(
    intuit: Intuit, client: QuickBooksCompany, monkeypatch: pytest.MonkeyPatch
) -> None:
    intuit.keeps_tax = False
    assert (await client.add_invoice(an_invoice(), again="i")).total_cents == 5400
    assert len([r for r in intuit.requests if r.method == "POST"]) == 2  # it tried once
    # A correction it refuses leaves the invoice as added. Any other failure is worth a retry.
    write = intuit.write
    answer = fault("6000")

    def refusing(path: str, params: httpx.QueryParams, body: dict[str, Any]) -> httpx.Response:
        return answer if body.get("sparse") else write(path, params, body)

    monkeypatch.setattr(intuit, "write", refusing)
    assert (await client.add_invoice(an_invoice(), again="j")).total_cents == 5400
    answer = httpx.Response(503)
    with pytest.raises(BooksError) as failed:
        await client.add_invoice(an_invoice(), again="k")
    assert failed.value.reason == "unavailable"


async def test_the_payment_and_the_void(intuit: Intuit, client: QuickBooksCompany) -> None:
    made = await client.add_invoice(an_invoice(), again="i")
    paid = await client.pay(
        invoice_id=made.id,
        customer_id="1",
        amount_cents=5413,
        day=date(2026, 12, 27),
        again="payment-1",
    )
    assert paid == "1"
    assert json.loads(intuit.requests[-1].content) == {
        "CustomerRef": {"value": "1"},
        "TotalAmt": 54.13,
        "TxnDate": "2026-12-27",
        "Line": [{"Amount": 54.13, "LinkedTxn": [{"TxnId": "1", "TxnType": "Invoice"}]}],
    }
    await client.void(made.id)
    found = await client.invoice(made.id)
    assert found and found.total_cents == 0
    await client.void("404")  # gone there: nothing to do
    assert await client.invoice("404") is None


async def test_customers_are_found_by_name(intuit: Intuit, client: QuickBooksCompany) -> None:
    async def add(name: str, email: str | None = None, again: str = "c") -> str:
        return await client.customer(name=name, email=email, phone=None, again=again)

    first = await add("Dana O'Neil\\", "dana@example.com")
    assert await add("Dana O'Neil\\", "Dana@example.com") == first
    assert await add("Dana O'Neil\\") == first
    # The same name with another address is another person.
    second = await add("Dana O'Neil\\", "other@example.com", "d")
    assert second != first and await add("Dana O'Neil\\", "other@example.com", "e") == second
    names = [c["DisplayName"] for c in intuit.records["Customer"]]
    assert names == ["Dana O'Neil\\", "Dana O'Neil\\ (other@example.com)"]


async def test_a_name_that_is_not_free_or_not_allowed(
    intuit: Intuit, client: QuickBooksCompany
) -> None:
    intuit.taken = {"Harbor Paper"}  # a supplier
    await client.customer(name="Harbor Paper", email=None, phone="+13125550100", again="a")
    assert intuit.records["Customer"][0]["DisplayName"] == "Harbor Paper (customer)"
    assert intuit.records["Customer"][0]["PrimaryPhone"] == {"FreeFormNumber": "+13125550100"}
    await client.customer(name="Acme:\tNorth " + "x" * 200, email=None, phone=None, again="b")
    long = intuit.records["Customer"][1]["DisplayName"]
    assert long.startswith("Acme North xxx") and len(long) == 100
    intuit.taken = {"Two", "Two (customer)"}
    with pytest.raises(BooksError) as refused:
        await client.customer(name="Two", email=None, phone=None, again="c")
    assert refused.value.code == "6240"


async def test_the_item_lines_are_sold_as(intuit: Intuit, client: QuickBooksCompany) -> None:
    with pytest.raises(BooksError) as refused:
        await client.item()
    assert refused.value.code == "no_income_account"
    intuit.records["Account"] = [{"Id": "79", "AccountType": "Income"}]
    made = await client.item()
    assert intuit.records["Item"][0]["IncomeAccountRef"] == {"value": "79"}
    assert await client.item() == made and len(intuit.records["Item"]) == 1


@pytest.mark.parametrize(
    ("answer", "reason", "code"),
    [
        (httpx.Response(429), "unavailable", None),
        (httpx.Response(503), "unavailable", None),
        (httpx.Response(403), "signed_out", None),
        (fault("6140"), "refused", "6140"),
        (httpx.Response(400, text="<html>"), "refused", None),
        (httpx.Response(200, json=json.loads(fault("610").content)), "refused", "610"),
        (httpx.Response(400, json={"Fault": {"Error": [{"code": "Private"}]}}), "refused", None),
    ],
)
async def test_failures_carry_no_records(
    intuit: Intuit, client: QuickBooksCompany, answer: httpx.Response, reason: str, code: str | None
) -> None:
    intuit.refuse = answer
    with pytest.raises(BooksError) as refused:
        await client.add_invoice(an_invoice(), again="i")
    assert (refused.value.reason, refused.value.code) == (reason, code)
    assert "Private" not in repr(refused.value)


async def test_an_unreachable_quickbooks_is_worth_another_try() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    made = QuickBooks("app", "secret", mode="live", transport=httpx.MockTransport(broken)).client(
        COMPANY, {"access_token": "a", "refresh_token": "r", "expires_at": 9e12}
    )
    for attempt in (made.company(), made.revoke()):
        with pytest.raises(BooksError) as refused:
            await attempt
        assert refused.value.reason == "unavailable"


# Settings


def settings(**given: Any) -> Settings:
    return Settings(_env_file=None, app_env="local", **given)


def test_settings_must_be_complete() -> None:
    assert build_quickbooks(settings()) is None
    keys = {"quickbooks_client_id": "app", "quickbooks_client_secret": "secret"}
    for bad in (
        {"quickbooks_mode": "sandbox", "calendar_credentials_key": KEY},
        {"quickbooks_mode": "live", **keys},
        {"zapier_app_url": "https://example.com/invite"},
        {"zapier_app_url": "https://zapier.com.example.com/invite"},
    ):
        with pytest.raises(ValueError, match=r"QUICKBOOKS|ZAPIER"):
            settings(**bad)
    for mode, host in (("sandbox", "sandbox-quickbooks"), ("live", "quickbooks")):
        made = build_quickbooks(
            settings(quickbooks_mode=mode, calendar_credentials_key=KEY, **keys)
        )
        assert made and made.books.mode == mode
        client = made.books.client(COMPANY, {"refresh_token": "r"})
        assert isinstance(client, QuickBooksCompany)
        assert client._base.startswith(f"https://{host}.api.intuit.com/v3/company/{COMPANY}/")


def test_the_pretend_quickbooks_is_refused_in_production() -> None:
    with pytest.raises(ValueError, match="mocks are refused in production"):
        Settings(
            _env_file=None,
            app_env="production",
            quickbooks_mode="mock",
            calendar_credentials_key=KEY,
        )
