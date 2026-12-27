"""QuickBooks Online, through its web API (no SDK).

Reference: https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/invoice

Asks for the accounting scope, the only one that can add an invoice; it also allows reading, and
only what is needed is read. Answers are never logged: they hold the business's records.
"""

import base64
import time
from datetime import date
from typing import Any, Literal

import httpx

from app.integrations.oauth import Tokens, authorize_url, post_form
from app.integrations.ports import (
    BooksCompany,
    BooksError,
    BooksInvoice,
    BooksState,
    CalendarError,
)

AUTHORIZE = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"  # noqa: S105 - an address
REVOKE = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
SCOPE = "com.intuit.quickbooks.accounting"
API = {
    "live": "https://quickbooks.api.intuit.com",
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
}
MINOR_VERSION = "75"
NAME_TAKEN = "6240"
ITEM = "Services"
MOST_NAME = 100


class QuickBooks:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        mode: Literal["sandbox", "live"],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.mode = mode
        self._id, self._secret, self._transport = client_id, client_secret, transport

    def sign_in_url(self, *, redirect_uri: str, state: str, tenant_id: object) -> str:
        return authorize_url(
            AUTHORIZE,
            {
                "client_id": self._id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": SCOPE,
                "state": state,
            },
        )

    async def sign_in(
        self, *, code: str, redirect_uri: str, company_id: str
    ) -> "QuickBooksCompany":
        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            try:
                answer = await post_form(
                    client,
                    TOKEN_URL,
                    {
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "client_id": self._id,
                        "client_secret": self._secret,
                    },
                )
            except CalendarError as error:
                raise _translated(error) from None
        if not answer.get("refresh_token"):
            raise BooksError("unavailable")
        return self.client(
            company_id,
            {
                "refresh_token": answer["refresh_token"],
                "access_token": answer["access_token"],
                "expires_at": time.time() + float(answer.get("expires_in", 0)),
            },
        )

    def client(self, company_id: str, stored: dict[str, Any]) -> "QuickBooksCompany":
        return QuickBooksCompany(
            f"{API[self.mode]}/v3/company/{company_id}/",
            company_id,
            self._id,
            self._secret,
            stored,
            self._transport,
        )


class QuickBooksCompany:
    def __init__(
        self,
        base: str,
        company_id: str,
        client_id: str,
        client_secret: str,
        stored: dict[str, Any],
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self._base, self._company, self._app = base, company_id, (client_id, client_secret)
        self._client = httpx.AsyncClient(timeout=15.0, transport=transport, follow_redirects=False)
        self._tokens = Tokens(
            token_url=TOKEN_URL,
            client_id=client_id,
            client_secret=client_secret,
            stored=stored,
            client=self._client,
        )

    def credentials(self) -> dict[str, Any]:
        return self._tokens.stored()

    async def company(self) -> BooksCompany:
        info = (await self._call("GET", f"companyinfo/{self._company}"))["CompanyInfo"]
        found = (await self._call("GET", "preferences"))["Preferences"]
        currency = found.get("CurrencyPrefs", {}).get("HomeCurrency", {}).get("value")
        return BooksCompany(
            name=str(info.get("CompanyName") or "Your company")[:200],
            currency=str(currency) if currency else None,
            charges_sales_tax=bool(found.get("TaxPrefs", {}).get("UsingSalesTax")),
        )

    async def customer(self, *, name: str, email: str | None, phone: str | None, again: str) -> str:
        name = _name(name)
        found = await self._query("Customer", f"DisplayName = {_quoted(name)}")
        if found:
            theirs = str(found[0].get("PrimaryEmailAddr", {}).get("Address") or "").casefold()
            if not (theirs and email and theirs != email.casefold()):
                return str(found[0]["Id"])
            # Somebody else of the same name. Names there must differ.
            name = _name(f"{name[:40]} ({email})")
            found = await self._query("Customer", f"DisplayName = {_quoted(name)}")
            if found:
                return str(found[0]["Id"])
        for attempt, called in enumerate((name, _name(f"{name[:85]} (customer)"))):
            body: dict[str, Any] = {"DisplayName": called}
            if email:
                body["PrimaryEmailAddr"] = {"Address": email}
            if phone:
                body["PrimaryPhone"] = {"FreeFormNumber": phone}
            try:
                made = await self._add("customer", body, f"{again}-{attempt}")
                return str(made["Customer"]["Id"])
            except BooksError as error:
                # A supplier or employee has the name, or a customer made inactive.
                if error.code != NAME_TAKEN or attempt:
                    raise
        raise AssertionError  # the second try returns or raises

    async def item(self) -> str:
        found = await self._query("Item", f"Name = {_quoted(ITEM)} AND Type = 'Service'")
        if found:
            return str(found[0]["Id"])
        accounts = await self._query("Account", "AccountType = 'Income'")
        if not accounts:
            raise BooksError("refused", "no_income_account")
        made = await self._add(
            "item",
            {
                "Name": ITEM,
                "Type": "Service",
                "IncomeAccountRef": {"value": str(accounts[0]["Id"])},
            },
            None,
        )
        return str(made["Item"]["Id"])

    async def find_invoice(self, number: str) -> BooksState | None:
        found = await self._query("Invoice", f"DocNumber = {_quoted(number)}")
        return _state(found[0]) if found else None

    async def invoice(self, invoice_id: str) -> BooksState | None:
        found = await self._read_invoice(invoice_id)
        return _state(found) if found else None

    async def add_invoice(self, invoice: BooksInvoice, *, again: str) -> BooksState:
        body: dict[str, Any] = {
            "DocNumber": invoice.number,
            "CustomerRef": {"value": invoice.customer_id},
            "TxnDate": invoice.issued_on.isoformat(),
            "PrivateNote": invoice.note,
            "Line": [
                {
                    "Amount": line.total_cents / 100,
                    "Description": line.description,
                    "DetailType": "SalesItemLineDetail",
                    "SalesItemLineDetail": {
                        "ItemRef": {"value": invoice.item_id},
                        "Qty": float(line.quantity),
                        "UnitPrice": line.unit_price_cents / 100,
                        "TaxCodeRef": {"value": "TAX" if invoice.tax_cents else "NON"},
                    },
                }
                for line in invoice.lines
            ],
        }
        if invoice.due_on:
            body["DueDate"] = invoice.due_on.isoformat()
        if not invoice.tax_cents:
            return _state((await self._add("invoice", body, again))["Invoice"])
        # QuickBooks keeps the tax it is given only with a tax code. Otherwise it works out its own.
        code = await self._usual_tax_code()
        body["TxnTaxDetail"] = _tax(invoice.tax_cents, code)
        made = (await self._add("invoice", body, again))["Invoice"]
        if _tax_cents(made) != invoice.tax_cents:
            made = await self._correct_tax(made, invoice.tax_cents)
        return _state(made)

    async def _usual_tax_code(self) -> str | None:
        """The company's own default. Not every company has one."""
        found = (await self._call("GET", "preferences"))["Preferences"]
        code = found.get("TaxPrefs", {}).get("TaxGroupCodeRef", {}).get("value")
        return str(code) if code else None

    async def _correct_tax(self, made: dict[str, Any], tax_cents: int) -> dict[str, Any]:
        """Our tax, under the tax code QuickBooks chose itself. If it won't have that, the invoice
        stays as it is, and the caller sees its total."""
        code = made.get("TxnTaxDetail", {}).get("TxnTaxCodeRef", {}).get("value")
        if not code:
            return made
        body = {
            "Id": made["Id"],
            "SyncToken": made["SyncToken"],
            "sparse": True,
            "CustomerRef": made["CustomerRef"],
            "Line": made["Line"],
            "TxnTaxDetail": _tax(tax_cents, str(code)),
        }
        try:
            corrected: dict[str, Any] = (await self._add("invoice", body, None))["Invoice"]
        except BooksError as error:
            if error.reason != "refused":
                raise
            return made
        return corrected

    async def pay(
        self, *, invoice_id: str, customer_id: str, amount_cents: int, day: date, again: str
    ) -> str:
        made = await self._add(
            "payment",
            {
                "CustomerRef": {"value": customer_id},
                "TotalAmt": amount_cents / 100,
                "TxnDate": day.isoformat(),
                "Line": [
                    {
                        "Amount": amount_cents / 100,
                        "LinkedTxn": [{"TxnId": invoice_id, "TxnType": "Invoice"}],
                    }
                ],
            },
            again,
        )
        return str(made["Payment"]["Id"])

    async def void(self, invoice_id: str) -> None:
        found = await self._read_invoice(invoice_id)
        if found is None:
            return
        await self._call(
            "POST",
            "invoice",
            params={"operation": "void"},
            json={"Id": invoice_id, "SyncToken": str(found["SyncToken"])},
        )

    async def revoke(self) -> None:
        basic = base64.b64encode(":".join(self._app).encode()).decode()
        try:
            await self._client.post(
                REVOKE,
                json={"token": self._tokens.stored()["refresh_token"]},
                headers={"Authorization": f"Basic {basic}", "Accept": "application/json"},
            )
        except httpx.HTTPError as error:
            raise BooksError("unavailable") from error

    async def close(self) -> None:
        await self._client.aclose()

    async def _read_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        # A search, not a read by id: for one deleted there, a read is refused or, worse, answers.
        found = await self._query("Invoice", f"Id = {_quoted(invoice_id)}")
        return found[0] if found else None

    async def _query(self, entity: str, where: str) -> list[dict[str, Any]]:
        # QuickBooks' own search language, on its side. Values in `where` come through `_quoted`.
        query = f"SELECT * FROM {entity} WHERE {where} MAXRESULTS 1"  # noqa: S608
        answer = await self._call("GET", "query", params={"query": query})
        found: list[dict[str, Any]] = answer.get("QueryResponse", {}).get(entity, [])
        return found

    async def _add(self, entity: str, body: dict[str, Any], again: str | None) -> dict[str, Any]:
        params = {"requestid": again} if again else {}
        return await self._call("POST", entity, params=params, json=body)

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
    ) -> dict[str, Any]:
        """One request, signing in again once if the short-lived token was refused."""
        for renew in (False, True):
            try:
                headers = await self._tokens.header(renew=renew)
                response = await self._client.request(
                    method,
                    self._base + path,
                    params={**(params or {}), "minorversion": MINOR_VERSION},
                    json=json,
                    headers=headers | {"Accept": "application/json"},
                )
            except CalendarError as error:
                raise _translated(error) from None
            except httpx.HTTPError as error:
                raise BooksError("unavailable") from error
            if response.status_code != 401:
                break
        if response.status_code in (401, 403):
            raise BooksError("signed_out")
        if response.status_code == 429 or response.status_code >= 500:
            raise BooksError("unavailable")
        try:
            answer: dict[str, Any] = response.json()
        except ValueError:
            answer = {}
        fault = answer.get("Fault")
        if response.status_code != 200 or fault or not answer:
            raise BooksError("refused", _code(fault))
        return answer


def _code(fault: Any) -> str | None:
    """Its number alone: the rest of an error quotes the record."""
    try:
        code = str(fault["Error"][0]["code"])
    except (KeyError, IndexError, TypeError):
        return None
    return code if code.isdigit() and len(code) <= 10 else None


def _translated(error: CalendarError) -> BooksError:
    return BooksError("signed_out" if error.failure == "signed_out" else "unavailable")


def _state(found: dict[str, Any]) -> BooksState:
    return BooksState(
        id=str(found["Id"]),
        total_cents=round(float(found.get("TotalAmt") or 0) * 100),
        balance_cents=round(float(found.get("Balance") or 0) * 100),
        note=str(found.get("PrivateNote") or ""),
    )


def _tax(cents: int, code: str | None) -> dict[str, Any]:
    return {"TotalTax": cents / 100} | ({"TxnTaxCodeRef": {"value": code}} if code else {})


def _tax_cents(found: dict[str, Any]) -> int:
    return round(float(found.get("TxnTaxDetail", {}).get("TotalTax") or 0) * 100)


def _quoted(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _name(value: str) -> str:
    """QuickBooks refuses colons, tabs and line breaks in names."""
    return " ".join(value.replace(":", " ").split())[:MOST_NAME].strip()
