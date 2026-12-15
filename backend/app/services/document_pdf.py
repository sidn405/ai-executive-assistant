"""The PDF of a quote or invoice, with the business's logo, colour and details.

Every value is escaped. The only embedded resource is the logo, as a `data:` URI; the renderer
refuses everything else.
"""

import asyncio
import base64
from datetime import date
from decimal import Decimal
from html import escape

from sqlalchemy import select

from app.auth.tenancy import Access
from app.integrations.weasyprint import render_pdf
from app.models import BusinessProfile, Customer, CustomerContact, DocumentSettings
from app.services import billing
from app.services.billing import DocumentRow

SYMBOLS = {"USD": "$", "CAD": "CA$", "AUD": "A$", "GBP": "£", "EUR": "€"}
TITLES = {"quote": "Quote", "invoice": "Invoice"}
STAMPS = {"paid": "Paid", "void": "Void", "accepted": "Accepted", "declined": "Declined"}


def money(amount: int, currency: str) -> str:
    sign = "-" if amount < 0 else ""
    value = f"{abs(amount) / 100:,.2f}"
    symbol = SYMBOLS.get(currency)
    return f"{sign}{symbol}{value}" if symbol else f"{sign}{value} {currency}"


def quantity(value: Decimal) -> str:
    return f"{value.normalize():f}"


def percent(basis_points: int) -> str:
    text = f"{Decimal(basis_points) / 100:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def phone(number: str | None) -> str | None:
    """+1 numbers as (312) 555-0142; others as stored."""
    if number and len(number) == 12 and number.startswith("+1") and number[2:].isdigit():
        return f"({number[2:5]}) {number[5:8]}-{number[8:]}"
    return number


def day(value: date | None) -> str:
    return f"{value:%B} {value.day}, {value.year}" if value else ""


def filename(row: DocumentRow) -> str:
    title = TITLES[row.document.kind]
    number = row.number_text
    return f"{title} {number}.pdf" if number else f"Draft {title.lower()}.pdf"


async def pdf(access: Access, row: DocumentRow) -> bytes:
    html = await page(access, row)
    return await asyncio.to_thread(render_pdf, html)


async def page(access: Access, row: DocumentRow) -> str:
    session = access.session
    profile = (await session.scalars(select(BusinessProfile))).one()
    settings = await billing.settings(access)
    logo = await session.scalar(select(DocumentSettings.logo))
    customer = await session.get(Customer, row.document.customer_id)
    email = await session.scalar(
        select(CustomerContact.value)
        .where(
            CustomerContact.customer_id == row.document.customer_id,
            CustomerContact.kind == "email",
        )
        .order_by(CustomerContact.created_at)
        .limit(1)
    )
    d = row.document
    e = escape
    accent = settings.accent_color  # checked by the database: #rrggbb
    title = TITLES[d.kind]
    heading = f"{title} {row.number_text}" if row.number_text else f"Draft {title.lower()}"
    address = ", ".join(str(v) for v in (profile.address or {}).values() if v)
    from_lines = [
        profile.legal_name if profile.legal_name != profile.display_name else None,
        address,
        phone(profile.phone),
        profile.email,
        profile.website,
    ]
    to_lines = [customer.address if customer else None, email]
    dates = []
    if d.issued_on:
        dates.append(("Date", day(d.issued_on)))
    if d.valid_until:
        dates.append(("Valid until", day(d.valid_until)))
    if d.due_on:
        dates.append(("Due", day(d.due_on)))
    if d.paid_on:
        dates.append(("Paid", day(d.paid_on)))
    rows = "".join(
        f"<tr><td>{e(line.description)}</td><td class=n>{quantity(line.quantity)}</td>"
        f"<td class=n>{money(line.unit_price_cents, d.currency)}</td>"
        f"<td class=n>{money(line.line_total_cents, d.currency)}</td></tr>"
        for line in row.lines
    )
    rate = percent(d.tax_rate_bp)
    stamp = STAMPS.get(d.status)
    payment = (profile.policies or {}).get("payment") if d.kind == "invoice" else None
    logo_html = (
        f'<img class=logo alt="" src="data:image/png;base64,{base64.b64encode(logo).decode()}">'
        if logo
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{e(heading)}</title>
<style>
@page {{ size: Letter; margin: 18mm 16mm; }}
body {{ font-family: "DejaVu Sans", "Helvetica", sans-serif; font-size: 10pt; color: #1f2933; }}
.bar {{ height: 6px; background: {accent}; margin-bottom: 14px; }}
header {{ display: flex; justify-content: space-between; gap: 24px; }}
.logo {{ max-height: 60px; max-width: 200px; }}
.business {{ text-align: right; }}
.business strong {{ font-size: 13pt; }}
h1 {{ color: {accent}; font-size: 20pt; margin: 22px 0 4px; }}
.draft {{ color: #9aa5b1; }}
.meta {{ display: flex; justify-content: space-between; margin: 12px 0 18px; }}
.meta table {{ width: auto; }} .meta td {{ border: 0; padding: 1px 0 1px 12px; }}
.meta td:first-child {{ font-weight: bold; }}
.label {{ text-transform: uppercase; font-size: 8pt; color: #616e7c; letter-spacing: .05em; }}
table {{ width: 100%; border-collapse: collapse; }}
th {{ text-align: left; border-bottom: 2px solid {accent}; padding: 6px 4px; font-size: 9pt; }}
td {{ border-bottom: 1px solid #e4e7eb; padding: 6px 4px; vertical-align: top; }}
.n {{ text-align: right; white-space: nowrap; }}
.totals {{ margin-left: auto; width: 45%; margin-top: 10px; }}
.totals td {{ border: 0; padding: 3px 4px; }}
.totals tr.total td {{ font-weight: bold; font-size: 12pt; border-top: 2px solid {accent}; }}
.notes {{ margin-top: 22px; white-space: pre-wrap; }}
.stamp {{ position: fixed; top: 90mm; left: 40mm; transform: rotate(-20deg); font-size: 60pt;
  color: {accent}; opacity: .18; font-weight: bold; text-transform: uppercase; }}
footer {{ margin-top: 30px; font-size: 8.5pt; color: #616e7c; white-space: pre-wrap; }}
</style></head><body>
<div class=bar></div>
<header><div>{logo_html}</div>
<div class=business><strong>{e(profile.display_name)}</strong><br>
{"<br>".join(e(str(x)) for x in from_lines if x)}</div></header>
<h1 class="{"draft" if d.status == "draft" else ""}">{e(heading)}</h1>
<div class=meta><div><div class=label>For</div>
<strong>{e(customer.display_name or "Customer") if customer else "Customer"}</strong><br>
{"<br>".join(e(str(x)) for x in to_lines if x)}</div>
<table>{"".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in dates)}</table></div>
<table><thead><tr><th>Description</th><th class=n>Qty</th><th class=n>Unit price</th>
<th class=n>Amount</th></tr></thead><tbody>{rows}</tbody></table>
<table class=totals>
<tr><td>Subtotal</td><td class=n>{money(d.subtotal_cents, d.currency)}</td></tr>
<tr><td>{e(d.tax_label)} ({rate}%)</td><td class=n>{money(d.tax_cents, d.currency)}</td></tr>
<tr class=total><td>Total</td><td class=n>{money(d.total_cents, d.currency)}</td></tr>
</table>
{f"<div class=notes>{e(d.notes)}</div>" if d.notes else ""}
{f"<footer>Payment: {e(str(payment))}</footer>" if payment else ""}
{f"<footer>{e(settings.footer)}</footer>" if settings.footer else ""}
{f"<div class=stamp>{stamp}</div>" if stamp else ""}
{"<div class=stamp>Draft</div>" if d.status == "draft" else ""}
</body></html>"""
