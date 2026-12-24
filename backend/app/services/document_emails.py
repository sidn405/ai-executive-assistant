"""Emailing a quote or invoice, as a PDF, when the owner asks.

The owner's request is the approval: nothing here is reached by the assistant. Each request is
one `DocumentSend` and one outbox job, and the job sends at most once: it locks the send, sends
only while it is queued, and gives the mail provider a key that makes a repeat do nothing.
It goes from the app's own address under the business's name, with replies to the business.
"""

from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy import func, select

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import Attachment, TransactionalMailer
from app.models import BusinessProfile, CustomerContact, DocumentSend
from app.services import audit, billing, card_payments, document_pdf, outbox
from app.services.billing import DocumentRow
from app.services.calls import CallerLine

log = structlog.get_logger()
SENDABLE = ("issued", "accepted", "paid")
PER_HOUR = 5  # sends of one document; more is a mistake or a loop


async def request(
    access: Access, document_id: UUID, *, to: str | None, message: str | None
) -> DocumentSend:
    row = await billing.get_document(access, document_id, lock=True)
    document = row.document
    if document.status not in SENDABLE:
        raise AppError(
            409, "not_sendable", "Issue it first. Drafts and void invoices can't be sent."
        )
    if to is None:
        to = await access.session.scalar(
            select(CustomerContact.value)
            .where(
                CustomerContact.customer_id == document.customer_id,
                CustomerContact.kind == "email",
            )
            .order_by(CustomerContact.created_at)
            .limit(1)
        )
        if to is None:
            raise AppError(422, "email_needed", "This customer has no email address. Give one.")
    recent = await access.session.scalar(
        select(func.count()).where(
            DocumentSend.document_id == document_id,
            DocumentSend.created_at > func.now() - timedelta(hours=1),
        )
    )
    if (recent or 0) >= PER_HOUR:
        raise AppError(429, "too_many_sends", "This was sent several times in the last hour.")
    send = DocumentSend(
        tenant_id=access.tenant_id,
        document_id=document_id,
        to_email=to,
        message=message,
        requested_by=access.user_id,
    )
    access.session.add(send)
    await access.session.flush()
    await outbox.enqueue_document_email(access.session, access.tenant_id, send.id)
    audit.record(
        access, f"{document.kind}.send", target=document_id, changes={"send_id": str(send.id)}
    )
    return send


async def sends(access: Access, document_id: UUID) -> list[DocumentSend]:
    return list(
        (
            await access.session.scalars(
                select(DocumentSend)
                .where(DocumentSend.document_id == document_id)
                .order_by(DocumentSend.created_at.desc())
            )
        ).all()
    )


async def send(
    database: Database,
    mailer: TransactionalMailer,
    tenant_id: UUID,
    send_id: UUID,
    links: card_payments.PayLinks | None = None,
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        session = access.session
        found = await session.scalar(
            select(DocumentSend).where(DocumentSend.id == send_id).with_for_update()
        )
        if found is None or found.status != "queued":
            return
        row = await billing.get_document(access, found.document_id)
        profile = (await session.scalars(select(BusinessProfile))).one()
        content = await document_pdf.pdf(access, row)
        business = " ".join(profile.display_name.split())
        pay_url = await card_payments.pay_url(access, links, row.document)
        await mailer.send(
            to=found.to_email,
            subject=subject(row, business),
            text=text(
                row, business, found.message, replies=profile.email is not None, pay_url=pay_url
            ),
            idempotency_key=f"document-send-{send_id}",
            sender_name=business,
            reply_to=profile.email,
            attachments=[Attachment(document_pdf.filename(row), content, "application/pdf")],
        )
        found.status = "sent"
        found.sent_at = func.now()
    log.info("document_sent", kind=row.document.kind)


def subject(row: DocumentRow, business: str) -> str:
    title = document_pdf.TITLES[row.document.kind]
    return f"{title} {row.number_text} from {business}"


def text(
    row: DocumentRow,
    business: str,
    message: str | None,
    *,
    replies: bool,
    pay_url: str | None = None,
) -> str:
    d = row.document
    title = document_pdf.TITLES[d.kind].lower()
    lines = [message.strip(), ""] if message and message.strip() else []
    lines.append(f"{business} has sent you {title} {row.number_text}.")
    lines.append(f"Total: {document_pdf.money(d.total_cents, d.currency)}")
    if d.status == "paid" and d.paid_on:
        lines.append(f"Paid on {document_pdf.day(d.paid_on)}. Thank you.")
    elif d.due_on:
        lines.append(f"Due by {document_pdf.day(d.due_on)}.")
    elif d.valid_until and d.status == "issued":
        lines.append(f"Valid until {document_pdf.day(d.valid_until)}.")
    if pay_url:
        lines += ["", "Pay online by card:", pay_url]
    lines += ["", "The PDF is attached."]
    if replies:
        lines.append(f"Reply to this email to reach {business}.")
    return "\n".join(lines)
