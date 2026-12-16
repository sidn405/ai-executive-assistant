"""The assistant's one financial tool: drafting a quote from stored prices, on a call.

It only ever makes a draft for the owner to check, issue and send. Every line is a service with a
stored price, at that price; anything else is left for the owner. A price per unit or by size is
worked out from the stored record and the size the caller gave. One draft a call, and none
from a dashboard test conversation. Prices the owner didn't mark as shareable are not told back.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.models import BillingDocument, Call, Service
from app.services import billing, pricing
from app.services.document_pdf import money
from app.services.lookups import CHECK

log = structlog.get_logger()
Facts = dict[str, Any]


async def draft(
    access: Access,
    items: Sequence[tuple[str, int, float | None]],
    notes: str | None,
    *,
    phone: bool,
    conversation_id: UUID | None,
) -> Facts:
    offered = (
        await access.session.scalars(select(Service).where(Service.active).order_by(Service.id))
    ).all()
    by_name = {s.name.casefold(): s for s in offered}
    chosen: list[tuple[Service, billing.LineInput]] = []
    for name, quantity, size in items:
        service = by_name.get(name.strip().casefold())
        if service is None:
            return {
                "drafted": False,
                "note": f"{name}: {CHECK}",
                "services_offered": [s.name for s in offered],
            }
        if service.price_type == "quote_only":
            return {
                "drafted": False,
                "note": f"{service.name} has no stored price, so the owner prices it. Leave it "
                "out, or offer to take a message for the owner.",
            }
        if service.price_type not in pricing.SIZED:
            chosen.append((service, billing.LineInput(Decimal(quantity), service.id)))
            continue
        if size is None:
            return {
                "drafted": False,
                "note": f"{service.name} is priced by size. Ask the caller how many "
                f"{service.unit_name} the job is, then give it as `size`.",
            }
        priced = pricing.price_for(service, pricing.size_of(size))
        if priced is None:
            return {
                "drafted": False,
                "note": f"That size of {service.name} isn't covered by the stored prices, so the "
                "owner prices it. Leave it out, or offer to take a message for the owner.",
            }
        line = billing.LineInput(
            priced.quantity, service.id, priced.description, priced.unit_price_cents
        )
        chosen.append((service, line))
    if not phone:
        return {
            "drafted": False,
            "test_only": "This is a test conversation in the dashboard, so nothing was drafted. "
            "On a phone call a draft quote would now wait for the owner to check and send.",
        }
    call = await access.session.scalar(select(Call).where(Call.conversation_id == conversation_id))
    if call is None or call.customer_id is None:
        return {
            "drafted": False,
            "note": "The caller's number is withheld, so a quote can't be kept for them. "
            "Offer to take a message for the owner.",
        }
    already = await access.session.scalar(
        select(func.count()).where(
            BillingDocument.call_id == call.id, BillingDocument.kind == "quote"
        )
    )
    if already:
        return {"drafted": False, "note": "This call already has a draft quote for the owner."}
    made = await billing.create(
        access,
        kind="quote",
        customer_id=call.customer_id,
        lines=[line for _, line in chosen],
        notes=notes,
        source="assistant",
        call_id=call.id,
    )
    row = await billing.get_document(access, made)
    log.info("quote_drafted")
    facts: Facts = {
        "drafted": True,
        "services": [
            f"{line.description or service.name}: {line.quantity.normalize():,f}"
            for service, line in chosen
        ],
        "status": "A draft for the owner. Nothing is sent and no price is agreed: tell the "
        "caller the owner will check it and send the quote.",
    }
    if all(service.is_quotable for service, _ in chosen):
        facts["draft_total"] = money(row.document.total_cents, row.document.currency)
        kinds = {service.price_type for service, _ in chosen}
        if kinds & {"hourly", "starting_at"}:
            facts["price_note"] = "Some prices are hourly or starting prices, not final."
        if kinds & pricing.SIZED:
            facts["size_note"] = "Worked out from the size the caller gave: the owner confirms it."
    return facts
