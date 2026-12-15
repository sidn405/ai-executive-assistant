"""Quotes and invoices: stored prices, price exceptions, numbering, PDFs, isolation."""

import asyncio
import base64
import io
import json
from collections.abc import AsyncIterator
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.integrations.ports import ModelReply
from app.models import AuditEntry, BillingDocument, DocumentSend
from app.services import billing, document_emails, document_pdf, outbox
from app.services.calls import CallerLine
from tests.browser import Auth
from tests.chat import ask, new_chat, says, use_model, uses
from tests.demo import open_demo
from tests.phone import Line, give_number, new_number
from tests.shop import Shop, refused, set_membership
from tests.test_appointments import told
from tests.test_call_summaries import Counting, call, call_emails, summarised


@pytest.fixture
async def line(auth: Auth) -> AsyncIterator[Line]:
    line = Line(auth)
    yield line
    await line.http.aclose()


@pytest.fixture
async def demo(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_demo(auth)
    yield shop
    await shop.http.aclose()


async def send(shop: Shop, method: str, path: str, status: int, **body: Any) -> Any:
    response = await shop.http.request(method, path, json=body or None)
    assert response.status_code == status, response.text
    return response.json() if response.content else None


async def services(shop: Shop) -> dict[str, str]:
    return {s["name"]: s["id"] for s in await shop.get("services")}


async def customer(shop: Shop, name: str = "Avery Example") -> str:
    made = await send(
        shop, "POST", "customers", 201, display_name=name, email=f"{uuid4().hex[:10]}@example.com"
    )
    return str(made["id"])


async def draft(shop: Shop, kind: str = "quote", **extra: Any) -> dict[str, Any]:
    ids = await services(shop)
    body = {
        "kind": kind,
        "customer_id": await customer(shop),
        "lines": [{"service_id": ids["Standard home clean"], "quantity": "2"}],
        **extra,
    }
    return await send(shop, "POST", "documents", 201, **body)  # type: ignore[no-any-return]


async def test_lines_take_stored_prices_and_totals_round_half_up(demo: Shop) -> None:
    ids = await services(demo)
    await send(demo, "PATCH", "documents/settings", 200, tax_rate_bp=825, tax_label="IL tax")
    made = await send(
        demo,
        "POST",
        "documents",
        201,
        kind="quote",
        customer_id=await customer(demo),
        lines=[
            {"service_id": ids["Standard home clean"], "quantity": "1.5"},
            {"service_id": ids["Deep clean"]},
        ],
    )
    assert [
        (x["description"], x["unit_price_cents"], x["line_total_cents"]) for x in made["lines"]
    ] == [
        ("Standard home clean", 12000, 18000),
        ("Deep clean", 22000, 22000),
    ]
    assert not any(x["price_exception"] for x in made["lines"])
    # 40000 at 8.25% is 3300 exactly; 1 cent at 50 basis points rounds up from half a cent.
    assert (made["subtotal_cents"], made["tax_cents"], made["total_cents"]) == (40000, 3300, 43300)
    assert (made["status"], made["number"], made["tax_label"]) == ("draft", None, "IL tax")
    changed = await send(
        demo,
        "PATCH",
        f"documents/{made['id']}",
        200,
        tax_rate_bp=50,
        lines=[{"description": "Key cut", "unit_price_cents": 101, "quantity": "1"}],
    )
    assert (changed["subtotal_cents"], changed["tax_cents"], changed["total_cents"]) == (
        101,
        1,
        102,
    )


async def test_prices_not_from_stored_records_need_confirming_to_issue(demo: Shop) -> None:
    ids = await services(demo)
    office = {"service_id": ids["Office cleaning"]}  # quote only: no stored price
    body = {"kind": "quote", "customer_id": await customer(demo)}
    refused(
        await demo.http.post("documents", json={**body, "lines": [office]}), 422, "price_needed"
    )
    made = await send(
        demo,
        "POST",
        "documents",
        201,
        **body,
        lines=[
            {**office, "unit_price_cents": 45000},
            {"service_id": ids["Deep clean"], "unit_price_cents": 20000},  # a discount
            {"service_id": ids["Standard home clean"]},
        ],
    )
    assert [x["price_exception"] for x in made["lines"]] == [True, True, False]
    refused(
        await demo.http.post(f"documents/{made['id']}/issue", json={}),
        422,
        "exceptions_unconfirmed",
    )
    issued = await send(demo, "POST", f"documents/{made['id']}/issue", 200, confirm_exceptions=True)
    assert issued["status"] == "issued"


async def test_numbers_have_no_gaps_and_issued_documents_do_not_change(
    line: Line, demo: Shop
) -> None:
    quotes = [await draft(demo) for _ in range(4)]
    invoice = await draft(demo, "invoice")
    await send(demo, "DELETE", f"documents/{quotes[3]['id']}", 204)
    results = await asyncio.gather(
        *(demo.http.post(f"documents/{q['id']}/issue", json={}) for q in quotes[:3])
    )
    assert sorted(r.json()["number"] for r in results) == ["Q-0001", "Q-0002", "Q-0003"]
    issued = await send(demo, "POST", f"documents/{invoice['id']}/issue", 200)
    assert issued["number"] == "INV-0001"
    assert issued["due_on"] and issued["issued_on"] and issued["valid_until"] is None
    first = quotes[0]["id"]
    for method, path, body in (
        ("PATCH", f"documents/{first}", {"notes": "Changed"}),
        ("DELETE", f"documents/{first}", None),
        ("POST", f"documents/{first}/issue", {}),
    ):
        refused(await demo.http.request(method, path, json=body), 409, "not_draft")
    settings = await demo.get("documents/settings")
    assert (settings["next_quote_number"], settings["next_invoice_number"]) == (4, 2)
    async with line.database.tenant_session(UUID(demo.id)) as session:
        actions = (await session.scalars(select(AuditEntry.action))).all()
    assert actions.count("quote.issue") == 3 and "quote.delete" in actions


async def test_outcomes_and_an_invoice_from_a_quote(demo: Shop) -> None:
    quote = await draft(demo, notes="Back door code on file.")
    refused(
        await demo.http.post(f"documents/{quote['id']}/close", json={"outcome": "accepted"}),
        409,
        "not_issued",
    )
    await send(demo, "POST", f"documents/{quote['id']}/issue", 200)
    refused(
        await demo.http.post(f"documents/{quote['id']}/close", json={"outcome": "paid"}),
        422,
        "wrong_outcome",
    )
    accepted = await send(demo, "POST", f"documents/{quote['id']}/close", 200, outcome="accepted")
    assert accepted["status"] == "accepted"
    invoice = await send(demo, "POST", f"documents/{quote['id']}/invoice", 201)
    assert (invoice["kind"], invoice["status"], invoice["quote_id"]) == (
        "invoice",
        "draft",
        quote["id"],
    )
    assert invoice["lines"] == accepted["lines"] and invoice["notes"] == "Back door code on file."
    await send(demo, "POST", f"documents/{invoice['id']}/issue", 200)
    paid = await send(demo, "POST", f"documents/{invoice['id']}/close", 200, outcome="paid")
    assert paid["status"] == "paid" and paid["paid_on"]
    refused(
        await demo.http.post(f"documents/{invoice['id']}/close", json={"outcome": "void"}),
        409,
        "not_issued",
    )
    listed = await demo.get("documents?kind=invoice&status=paid")
    assert [d["id"] for d in listed] == [invoice["id"]] and listed[0]["lines"] is None


async def test_pdfs_carry_the_branding_and_escape_what_was_typed(demo: Shop) -> None:
    pytest.importorskip("PIL")
    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (1200, 300), "teal").save(picture, format="JPEG")
    await send(
        demo,
        "PUT",
        "documents/settings/logo",
        204,
        data=base64.b64encode(picture.getvalue()).decode(),
    )
    logo = await demo.http.get(f"documents/settings/logo?business={demo.id}")
    with Image.open(io.BytesIO(logo.content)) as stored:
        assert (stored.format, stored.size) == ("PNG", (400, 100))
    refused(
        await demo.http.put(
            "documents/settings/logo", json={"data": base64.b64encode(b"<svg/>").decode()}
        ),
        422,
        "unusable_image",
    )
    await send(demo, "PATCH", "documents/settings", 200, accent_color="#AA3300", footer="Thanks!")
    made = await draft(demo, notes='<img src="https://example.com/x.png"> & <b>bold</b>')
    response = await demo.http.get(f"documents/{made['id']}/pdf?download=true&business={demo.id}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'attachment; filename="Draft quote.pdf"'
    assert response.content.startswith(b"%PDF-")
    await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    response = await demo.http.get(f"documents/{made['id']}/pdf?business={demo.id}")
    assert response.headers["content-disposition"] == 'inline; filename="Quote Q-0001.pdf"'


async def test_documents_stay_with_owners_admins_and_their_business(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await draft(demo)
    other = await open_demo(auth)
    try:
        assert await other.get("documents") == []
        theirs = await customer(other)
        for method, path, body in (
            ("GET", f"documents/{made['id']}", None),
            ("GET", f"documents/{made['id']}/pdf?business={other.id}", None),
            ("PATCH", f"documents/{made['id']}", {"notes": "x"}),
            ("POST", f"documents/{made['id']}/issue", {}),
            ("DELETE", f"documents/{made['id']}", None),
        ):
            refused(await other.http.request(method, path, json=body), 404, "not_found")
        refused(
            await demo.http.patch(f"documents/{made['id']}", json={"customer_id": theirs}),
            404,
            "not_found",
        )
        assert (await other.get("documents/settings"))["next_quote_number"] == 1
        # Naming this business in a link doesn't get past the membership check.
        for path in (f"documents/{made['id']}/pdf", "documents/settings/logo"):
            refused(await other.http.get(f"{path}?business={demo.id}"), 404, "business_not_found")
    finally:
        await other.http.aclose()
    await set_membership(line.database, demo, role="member")
    for method, path in (
        ("GET", "documents"),
        ("GET", f"documents/{made['id']}/pdf?business={demo.id}"),
        ("GET", "documents/settings"),
    ):
        refused(await demo.http.request(method, path), 403, "not_allowed")


async def test_an_approved_document_is_emailed_once_with_its_pdf(
    auth: Auth, line: Line, demo: Shop
) -> None:
    made = await draft(demo)
    refused(await demo.http.post(f"documents/{made['id']}/send", json={}), 409, "not_sendable")
    issued = await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    [to] = [
        c["value"]
        for c in (await demo.get(f"customers/{made['customer_id']}"))["contacts"]
        if c["kind"] == "email"
    ]
    queued = await send(
        demo, "POST", f"documents/{made['id']}/send", 202, message="Thanks for calling, Avery."
    )
    assert [(s["to_email"], s["status"]) for s in queued["sends"]] == [(to, "queued")]
    [email] = await auth.emails(to)
    assert email["subject"] == f"[MOCK] Quote {issued['number']} from Bright Harbor Cleaning"
    assert (email["sender_name"], email["reply_to"]) == (
        "Bright Harbor Cleaning",
        "hello@example.com",
    )
    assert email["text"].startswith("Thanks for calling, Avery.\n\n")
    assert "Total: $240.00" in email["text"] and "Valid until " in email["text"]
    [pdf] = email["attachments"]
    assert (pdf["filename"], pdf["content_type"]) == ("Quote Q-0001.pdf", "application/pdf")
    assert pdf["size"] > 1000
    assert [s["status"] for s in (await demo.get(f"documents/{made['id']}"))["sends"]] == ["sent"]
    send_id = UUID(queued["sends"][0]["id"])
    mailer = auth.worker._mailer
    reached: list[str] = []
    await document_emails.send(line.database, Counting(reached), UUID(demo.id), send_id)
    assert reached == []  # a second run finds it sent and doesn't reach the mail provider
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(update(DocumentSend).values(status="queued", sent_at=None))
    await document_emails.send(line.database, mailer, UUID(demo.id), send_id)  # mark lost
    assert len(await auth.emails(to)) == 1
    other = "someone.else@example.com"
    await send(demo, "POST", f"documents/{made['id']}/send", 202, to=other)
    assert len(await auth.emails(other)) == 1
    for _ in range(3):
        await send(demo, "POST", f"documents/{made['id']}/send", 202)
    refused(await demo.http.post(f"documents/{made['id']}/send", json={}), 429, "too_many_sends")


async def test_a_customer_without_email_needs_an_address(demo: Shop) -> None:
    ids = await services(demo)
    nobody = await send(demo, "POST", "customers", 201, display_name="No Email")
    made = await send(
        demo,
        "POST",
        "documents",
        201,
        kind="invoice",
        customer_id=nobody["id"],
        lines=[{"service_id": ids["Deep clean"]}],
    )
    await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    refused(await demo.http.post(f"documents/{made['id']}/send", json={}), 422, "email_needed")
    await send(demo, "POST", f"documents/{made['id']}/close", 200, outcome="void")
    refused(
        await demo.http.post(f"documents/{made['id']}/send", json={"to": "a@example.com"}),
        409,
        "not_sendable",
    )


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "SUMMARY_DELAY", timedelta(0))


@pytest.fixture
async def number(line: Line, demo: Shop) -> str:
    number = new_number()
    await give_number(line.database, demo.id, number)
    return number


def quoting(*items: tuple[str, int]) -> ModelReply:
    return uses("draft_quote", items=[{"service": s, "quantity": q} for s, q in items])


async def test_the_assistant_drafts_one_quote_a_call_from_stored_prices(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(
        auth,
        quoting(("Office cleaning", 1)),  # quote only: no stored price
        quoting(("Window washing", 1)),  # not a service
        quoting(("Deep clean", 1), ("standard home clean", 2)),
        quoting(("Deep clean", 1)),  # a second draft
        says("The owner will check it and send you the quote."),
        summarised(owner_decisions=[{"kind": "quote", "details": "A deep clean and two more."}]),
    )
    await call(line, number, "How much for a deep clean and two standard cleans?")
    results = [told(model, step) for step in range(4)]
    assert [r["drafted"] for r in results] == [False, False, True, False]
    assert (
        "owner prices it" in results[0]["note"] and "Deep clean" in results[1]["services_offered"]
    )
    assert results[2]["draft_total"] == "$460.00" and "Nothing is sent" in results[2]["status"]
    assert "already has a draft" in results[3]["note"]
    [quote] = await demo.get("documents")
    assert (quote["kind"], quote["status"], quote["source"], quote["total_cents"]) == (
        "quote",
        "draft",
        "assistant",
        46000,
    )
    full = await demo.get(f"documents/{quote['id']}")
    assert [(x["description"], x["price_exception"]) for x in full["lines"]] == [
        ("Deep clean", False),
        ("Standard home clean", False),
    ]
    assert full["sends"] == []  # drafted, never sent
    assert (await demo.get("dashboard/summary"))["invoices"]["quotes_to_check"] == 1
    [email] = await call_emails(auth, line, demo)
    assert "drafted a quote for the caller from your stored prices ($460.00)" in email["text"]
    assert f"/quotes/{quote['id']}" in email["text"]
    # The draft is the decision: no second "quote" request for the same thing.
    assert await demo.get("approvals?status=pending") == []
    async with line.database.tenant_session(UUID(demo.id)) as session:
        actor = await session.scalar(
            select(AuditEntry.actor_type).where(AuditEntry.action == "quote.create")
        )
    assert actor == "assistant"


async def test_a_test_conversation_drafts_nothing_and_drafting_can_be_switched_off(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    model = use_model(auth, quoting(("Deep clean", 1)), says("I'd draft one."))
    await ask(demo, await new_chat(demo), "Quote me a deep clean")
    assert (
        told(model, 0)["drafted"] is False and "nothing was drafted" in told(model, 0)["test_only"]
    )
    body = {"permissions": {"draft_quote": "deny"}}
    assert (await demo.http.put("assistant/permissions", json=body)).status_code == 200
    model = use_model(auth, quoting(("Deep clean", 1)), says("I'll ask."), summarised())
    await call(line, number, "Quote me a deep clean.")
    assert "draft_quote" not in [t.name for t in model.requests[0].tools]
    assert "not allowed" in model.requests[1].messages[-1]["content"][-1]["content"]
    assert await demo.get("documents") == []


async def test_the_dashboard_counts_invoices_apart_from_revenue(line: Line, demo: Shop) -> None:
    owed = await draft(demo, "invoice")
    late = await draft(demo, "invoice")
    paid = await draft(demo, "invoice")
    for made in (owed, late, paid):
        await send(demo, "POST", f"documents/{made['id']}/issue", 200)
    await send(demo, "POST", f"documents/{paid['id']}/close", 200, outcome="paid")
    await draft(demo)  # a quote: not an invoice
    async with line.database.tenant_session(UUID(demo.id)) as session:
        await session.execute(
            update(BillingDocument)
            .where(BillingDocument.id == UUID(late["id"]))
            .values(due_on=date(2026, 1, 1))
        )
    summary = await demo.get("dashboard/summary")
    assert summary["invoices"] == {
        "outstanding": 2,
        "overdue": 1,
        "outstanding_amounts": [{"currency": "USD", "cents": 48000}],
        "paid_last_30_days": [{"currency": "USD", "cents": 24000}],
        "quotes_to_check": 0,
    }
    missing = {m["metric"]: m["phase"] for m in summary["not_available"]}
    assert "outstanding_invoices" not in missing and missing["revenue"] == 4


async def test_a_merge_moves_quotes_and_invoices(demo: Shop) -> None:
    made = await draft(demo)
    issued = await draft(demo, "invoice")
    await send(demo, "POST", f"documents/{issued['id']}/issue", 200)
    keep = await customer(demo, "Avery E.")
    for other in {made["customer_id"], issued["customer_id"]}:
        await send(demo, "POST", f"customers/{keep}/merge", 200, other_id=other)
    moved = await demo.get(f"documents?customer_id={keep}")
    assert {d["id"] for d in moved} == {made["id"], issued["id"]}
    assert {d["customer_name"] for d in moved} == {"Avery E."}


async def test_a_price_not_marked_shareable_is_not_told_to_the_assistant(
    auth: Auth, line: Line, demo: Shop, number: str
) -> None:
    ids = await services(demo)
    await send(demo, "PATCH", f"services/{ids['Deep clean']}", 200, is_quotable=False)
    model = use_model(
        auth, quoting(("Deep clean", 1)), says("The owner will send it."), summarised()
    )
    await call(line, number, "Quote me a deep clean.")
    result = told(model, 0)
    assert result["drafted"] is True and "draft_total" not in result
    assert "22000" not in json.dumps(result) and "220" not in json.dumps(result)
    [quote] = await demo.get("documents")
    assert quote["total_cents"] == 22000  # the owner's draft still has the stored price


async def test_the_page_escapes_what_was_typed(line: Line, demo: Shop) -> None:
    made = await draft(demo, notes='<img src="https://example.com/x.png"> & <b>bold</b>')
    async with CallerLine(line.database, UUID(demo.id)).open("member") as access:
        html = await document_pdf.page(access, await billing.get_document(access, UUID(made["id"])))
    assert "&lt;img src=&quot;https://example.com/x.png&quot;&gt; &amp; &lt;b&gt;bold" in html
    assert "<b>bold" not in html and '<img src="https' not in html
