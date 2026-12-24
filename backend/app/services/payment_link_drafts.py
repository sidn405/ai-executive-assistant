"""When a caller asks to pay an invoice: a draft email with its payment link, for the owner to send.

Anyone can ring and say who they are, or make another number show. So the email is written here, not
by the model, goes only to the address already on the customer's record, and the assistant is never
told the invoice's amount or number.
"""

import re
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.models import BillingDocument, BusinessProfile, Call, EmailMessage
from app.services import audit, billing, card_payments
from app.services.customer_emails import customer_email

log = structlog.get_logger()
MESSAGE = "Offer to take a message for the owner."


def _no(note: str) -> dict[str, Any]:
    return {"drafted": False, "note": note}


async def draft(
    access: Access,
    invoice: str | None,
    links: card_payments.PayLinks | None,
    *,
    phone: bool,
    conversation_id: UUID | None,
) -> dict[str, Any]:
    if links is None or not await card_payments.takes_cards(access, links.mode):
        return _no(f"This business doesn't take card payments online. {MESSAGE}")
    if not phone:
        return {
            "drafted": False,
            "test_only": "This is a test conversation in the dashboard, so nothing was drafted. "
            "On a phone call a payment link would now wait for the owner to check and send.",
        }
    call = await access.session.scalar(select(Call).where(Call.conversation_id == conversation_id))
    if call is None or call.customer_id is None:
        return _no(f"The caller's number is withheld, so their invoice can't be found. {MESSAGE}")
    if await access.session.scalar(
        select(func.count()).where(
            EmailMessage.call_id == call.id, EmailMessage.category == "payment_link"
        )
    ):
        return _no("This call already has a payment link waiting for the owner.")
    query = select(BillingDocument).where(
        BillingDocument.customer_id == call.customer_id,
        BillingDocument.kind == "invoice",
        BillingDocument.status == "issued",
    )
    if digits := re.sub(r"\D", "", invoice or "")[:9]:
        query = query.where(BillingDocument.number == int(digits))
    found = (await access.session.scalars(query.limit(2))).all()
    if not found:
        return _no(f"No unpaid invoice was found for the number they are calling from. {MESSAGE}")
    if len(found) > 1:
        return _no("There is more than one. Ask for the number on the invoice they want to pay.")
    [document] = found
    to = await customer_email(access, call.customer_id)
    if to is None:
        return _no(f"There is no email address on their record to send a link to. {MESSAGE}")
    url = await card_payments.pay_url(access, links, document)
    if url is None:
        return _no(f"That invoice can't be paid online. {MESSAGE}")
    name = await access.session.scalar(select(BusinessProfile.display_name))
    business = " ".join((name or "").split())
    number = billing.number_text(document)
    message = EmailMessage(
        tenant_id=access.tenant_id,
        category="payment_link",
        status="draft",
        to_email=to,
        subject=f"Pay invoice {number} from {business}"[:200],
        body=f"Hello,\n\nYou asked to pay invoice {number} from {business}. You can see the "
        f"amount and pay by card here:\n\n{url}\n\nIf you didn't ask for this, please ignore it.",
        customer_id=call.customer_id,
        call_id=call.id,
    )
    access.session.add(message)
    await access.session.flush()
    audit.record(access, "email.write", target=message.id, actor_type="assistant")
    log.info("payment_link_drafted")
    return {
        "drafted": True,
        "status": "A draft for the owner. Nothing is sent yet: tell the caller the owner will "
        "check it and email the link to the address on their record. If they say that address is "
        "wrong, take a message.",
    }
