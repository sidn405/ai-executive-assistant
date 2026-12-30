"""Customers paying invoices by card, straight into the business's own account.

As with subscriptions, the provider's record is the truth and `invoice_payments` is a copy: every
notice, visit and follow-up ends in `_copy`, which asks what the payment is now. So notices may come
late, twice or out of order, and an invoice is marked paid once.

An invoice's link holds a long random token and works for as long as the invoice is open. It opens
our own page; the provider's page is made when the customer presses pay, at most one open at a time
for each invoice, under a lock on the invoice.

People with a link, notices and jobs open a business's data without a signed-in member: only the
business that the token, the signed notice or the job row belongs to.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.auth.tenancy import Access, OpensBusiness, is_closed
from app.auth.tokens import new_token
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    BillingError,
    CardNotice,
    CardPayment,
    CardPayments,
    TransactionalMailer,
)
from app.models import (
    BillingDocument,
    BusinessProfile,
    InvoicePayment,
    Membership,
    PaymentAccount,
    PaymentLink,
    Tenant,
    User,
)
from app.services import audit, billing, outbox
from app.services.calls import CallerLine
from app.services.document_pdf import money

log = structlog.get_logger()

FEE_BP = 100  # the site's share of each payment: 1%
SMALLEST_CENTS = 50  # the provider takes no smaller payment
CURRENCIES = frozenset({"USD", "CAD", "AUD", "GBP", "EUR"})  # all have cents
SETTINGS_PAGE = "/settings/payments"
# The provider's page closes after an hour. By then a payment is known even if no notice came.
FOLLOW_UP = timedelta(minutes=65)

ConnectionState = Literal["none", "unfinished", "checking", "ready"]
News = Literal["paid", "refund_failed", "asked", "open", "lost", "won"]
BillState = Literal["payable", "processing", "paid", "void", "unavailable"]


@dataclass(frozen=True)
class PayLinks:
    """What it takes to write a payment link: where the site is, and which accounts count."""

    origin: str
    mode: str


@dataclass(frozen=True)
class Connection:
    state: ConnectionState
    enabled: bool


@dataclass(frozen=True)
class Bill:
    """What someone holding an invoice's link may see. Not who it is for."""

    business: str
    number: str
    total_cents: int
    currency: str
    due_on: Any
    state: BillState


def fee(amount_cents: int) -> int:
    return billing.cents(Decimal(amount_cents) * FEE_BP / 10000)


# The business's own account


async def _account(access: Access, mode: str) -> PaymentAccount | None:
    found: PaymentAccount | None = await access.session.scalar(
        select(PaymentAccount).where(PaymentAccount.mode == mode)
    )
    return found


async def connection(access: Access, mode: str) -> Connection:
    row = await _account(access, mode)
    if row is None:
        return Connection("none", True)
    state: ConnectionState = "ready" if row.ready else "checking" if row.submitted else "unfinished"
    return Connection(state, row.enabled)


async def _ask_account(access: Access, provider: CardPayments, row: PaymentAccount) -> bool:
    """Copies the account's state. False when it is closed to us."""
    state = await provider.account(row.account_id)
    row.submitted, row.ready = (state.submitted, state.ready) if state else (False, False)
    return state is not None


async def connect(business: OpensBusiness, provider: CardPayments, origin: str) -> str:
    """The provider's page where the owner opens or finishes their account."""
    async with business.open("owner") as access:
        await _one_at_a_time(access)
        tenant = (await access.session.scalars(select(Tenant))).one()
        if tenant.is_demo and provider.mode == "live":
            raise AppError(409, "demo_business", "A demo business can't take real payments.")
        row = await _account(access, provider.mode)
        if row is None or not await _ask_account(access, provider, row):
            email = await access.session.scalar(select(User.email).where(User.id == access.user_id))
            name = await access.session.scalar(select(BusinessProfile.display_name))
            assert email and name  # noqa: S101 - `open` checked the membership
            made = await provider.create_account(
                tenant_id=access.tenant_id,
                name=name,
                email=email,
                again=row.account_id if row else "first",
            )
            if row is None:
                access.session.add(
                    PaymentAccount(tenant_id=access.tenant_id, mode=provider.mode, account_id=made)
                )
            else:
                row.account_id = made
            audit.record(access, "payments.connect")
            account = made
        else:
            account = row.account_id
    page = origin + SETTINGS_PAGE
    return await provider.onboarding(
        account, done_url=f"{page}?back=1", again_url=f"{page}?again=1"
    )


async def refresh(business: OpensBusiness, provider: CardPayments) -> None:
    async with business.open("admin") as access:
        await _one_at_a_time(access)
        row = await _account(access, provider.mode)
        if row:
            await _ask_account(access, provider, row)


async def set_enabled(access: Access, mode: str, enabled: bool) -> None:
    row = await _account(access, mode)
    if row is None:
        raise AppError(409, "not_connected", "Connect your account first.")
    if row.enabled != enabled:
        row.enabled = enabled
        audit.record(access, "payments.enabled", changes={"to": enabled})


async def _one_at_a_time(access: Access) -> None:
    await access.session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"payment-account:{access.tenant_id}", 0)
            )
        )
    )


# Links


async def takes_cards(access: Access, mode: str) -> bool:
    row = await _account(access, mode)
    return row is not None and row.ready and row.enabled


def _can_be_paid(document: BillingDocument) -> bool:
    return (
        document.kind == "invoice"
        and document.status == "issued"
        and document.currency in CURRENCIES
        and document.total_cents >= SMALLEST_CENTS
    )


async def pay_url(access: Access, links: PayLinks | None, document: BillingDocument) -> str | None:
    """The invoice's link, or None while it can't be paid online. Always the same one."""
    if links is None or not _can_be_paid(document) or not await takes_cards(access, links.mode):
        return None
    await access.session.execute(
        insert(PaymentLink)
        .values(tenant_id=access.tenant_id, document_id=document.id, token=new_token())
        .on_conflict_do_nothing(index_elements=["tenant_id", "document_id"])
    )
    token = await access.session.scalar(
        select(PaymentLink.token).where(PaymentLink.document_id == document.id)
    )
    # After "#" so that browsers never send the token to a server or in a Referer header.
    return f"{links.origin}/pay#{token}"


async def payments_of(access: Access, document_id: UUID) -> list[InvoicePayment]:
    """Those that took money, newest first."""
    return list(
        await access.session.scalars(
            select(InvoicePayment)
            .where(InvoicePayment.document_id == document_id, InvoicePayment.status == "paid")
            .order_by(InvoicePayment.paid_at.desc())
        )
    )


# What someone with a link does


async def _find(database: Database, token: str) -> tuple[CallerLine, UUID]:
    async with database.system_session() as session:
        row = (
            await session.execute(
                text("SELECT tenant_id, document_id FROM invoice_for_payment_link(:token)"),
                {"token": token},
            )
        ).first()
    if row is not None:
        line = CallerLine(database, row.tenant_id)
        async with line.open("member") as access:
            if not await is_closed(access.session):
                return line, row.document_id
    raise AppError(404, "no_such_link", "This payment link isn't valid. Check the address.")


async def _bill(access: Access, document: BillingDocument, mode: str) -> Bill:
    name = await access.session.scalar(select(BusinessProfile.display_name))
    state: BillState = "unavailable"
    if document.status == "paid":
        state = "paid"
    elif document.status == "void":
        state = "void"
    elif await access.session.scalar(
        select(InvoicePayment.id).where(
            InvoicePayment.document_id == document.id, InvoicePayment.status == "processing"
        )
    ):
        state = "processing"
    elif _can_be_paid(document) and await takes_cards(access, mode):
        state = "payable"
    return Bill(
        business=name or "",
        number=billing.number_text(document) or "",
        total_cents=document.total_cents,
        currency=document.currency,
        due_on=document.due_on,
        state=state,
    )


async def view(database: Database, provider: CardPayments, token: str, *, check: bool) -> Bill:
    """`check` asks the provider first, for someone just back from its page."""
    line, document_id = await _find(database, token)
    async with line.open("member") as access:
        document = await _locked(access, document_id)
        if check:
            for row in await _unsettled(access, document_id, provider.mode):
                await _copy(access, document, row, provider)
        return await _bill(access, document, provider.mode)


async def start(database: Database, provider: CardPayments, origin: str, token: str) -> str | None:
    """The provider's page, or None when there is nothing to pay after all."""
    line, document_id = await _find(database, token)
    async with line.open("member") as access:
        document = await _locked(access, document_id)
        account = await _account(access, provider.mode)
        for row in await _unsettled(access, document_id, provider.mode):
            remote = await _copy(access, document, row, provider)
            if remote.status == "processing":
                return None
            if remote.status == "open" and _can_be_paid(document):
                if account and account.account_id == row.account_id and account.enabled:
                    return remote.url  # the page already open, so two can't both be paid
                await provider.expire(row.account_id, row.session_id)
                if (await _copy(access, document, row, provider)).status != "expired":
                    return None
        if not _can_be_paid(document) or not await takes_cards(access, provider.mode):
            return None
        assert account  # noqa: S101 - `takes_cards` found it
        back = f"{origin}/pay"
        share = fee(document.total_cents)
        made = await provider.start(
            account_id=account.account_id,
            document_id=document_id,
            amount_cents=document.total_cents,
            currency=document.currency,
            description=f"Invoice {billing.number_text(document)}",
            fee_cents=share,
            paid_url=f"{back}?done=1#{token}",
            back_url=f"{back}#{token}",
        )
        access.session.add(
            InvoicePayment(
                tenant_id=access.tenant_id,
                document_id=document_id,
                mode=provider.mode,
                account_id=account.account_id,
                session_id=made.session_id,
                currency=document.currency,
                amount_cents=document.total_cents,
                fee_cents=share,
            )
        )
        await access.session.flush()
        await outbox.enqueue_billing(
            access.session,
            access.tenant_id,
            outbox.PAYMENT_SYNC,
            key=f"follow-up:{made.session_id}",
            payload={"session_id": made.session_id},
            delay=FOLLOW_UP,
        )
    log.info("payment_started", tenant_id=str(line.tenant_id))
    return made.url


async def stop(access: Access, provider: CardPayments, document_id: UUID) -> None:
    """Before the owner marks an invoice paid or void: closes the customer's payment page, or
    finds that it was just paid."""
    document = await _locked(access, document_id)
    for row in await _unsettled(access, document_id, provider.mode):
        if (await _copy(access, document, row, provider)).status == "open":
            await provider.expire(row.account_id, row.session_id)
            await _copy(access, document, row, provider)


# What the provider says


async def receive(database: Database, notice: CardNotice) -> None:
    """Queues a check of what a signed notice is about. A repeat queues nothing."""
    async with database.system_session() as session:
        tenant_id = await session.scalar(select(func.tenant_for_payment_account(notice.account_id)))
    if tenant_id is None:
        log.warning("payment_notice_unknown_account")
        return
    async with CallerLine(database, tenant_id).open("member") as access:
        await outbox.enqueue_billing(
            access.session,
            tenant_id,
            outbox.PAYMENT_SYNC,
            key=notice.id,
            payload={"session_id": notice.session_id, "payment_id": notice.payment_id},
        )


async def sync(
    database: Database, provider: CardPayments, tenant_id: UUID, payload: dict[str, Any]
) -> None:
    session_id, payment_id = payload.get("session_id"), payload.get("payment_id")
    if not session_id and not payment_id:
        await _sync_account(database, provider, tenant_id)
        return
    async with CallerLine(database, tenant_id).open("member") as access:
        row = await access.session.scalar(
            select(InvoicePayment).where(
                InvoicePayment.session_id == session_id
                if session_id
                else InvoicePayment.payment_id == payment_id,
                InvoicePayment.mode == provider.mode,
            )
        )
        if row is None:
            return  # a payment the business took some other way
        document = await _locked(access, row.document_id)
        await _copy(access, document, row, provider)


async def _sync_account(database: Database, provider: CardPayments, tenant_id: UUID) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        await _one_at_a_time(access)
        row = await _account(access, provider.mode)
        if row:
            await _ask_account(access, provider, row)


async def _locked(access: Access, document_id: UUID) -> BillingDocument:
    """Always before its payments, so that two changes to one invoice wait for each other."""
    return (
        await access.session.scalars(
            select(BillingDocument)
            .where(BillingDocument.id == document_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()


async def _unsettled(access: Access, document_id: UUID, mode: str) -> list[InvoicePayment]:
    return list(
        await access.session.scalars(
            select(InvoicePayment)
            .where(
                InvoicePayment.document_id == document_id,
                InvoicePayment.mode == mode,
                InvoicePayment.status.in_(("open", "processing")),
            )
            .order_by(InvoicePayment.created_at)
        )
    )


async def _copy(
    access: Access, document: BillingDocument, row: InvoicePayment, provider: CardPayments
) -> CardPayment:
    """Asks what this payment is now and stores it. The invoice is locked by the caller."""
    await access.session.refresh(row)
    try:
        remote = await provider.payment(row.account_id, row.session_id)
    except BillingError:
        if row.status == "paid" or await provider.account(row.account_id) is not None:
            raise
        # The business closed that account to us, so this page can't take a payment we would hear
        # of. Without this the invoice could never be paid another way or closed.
        remote = CardPayment(
            session_id=row.session_id,
            document_id=str(document.id),
            status="expired",
            url=None,
            amount_cents=row.amount_cents,
            currency=row.currency,
        )
    if (remote.document_id, remote.amount_cents, remote.currency) != (
        str(document.id),
        row.amount_cents,
        row.currency,
    ):
        log.error("payment_does_not_match", tenant_id=str(access.tenant_id))
        raise LookupError("the payment isn't the one that was asked for")
    if row.status == "paid" and remote.status != "paid":
        return remote  # money received stays received; refunds are counted apart
    newly_paid = remote.status == "paid" and row.status != "paid"
    if newly_paid:
        row.paid_at = datetime.now(UTC)
        row.unexpected = document.status != "issued"
    returned = row.refunded_cents - remote.refunded_cents
    disputed_anew = remote.dispute if remote.dispute != row.dispute else None
    row.status = remote.status
    row.payment_id = remote.payment_id
    row.refunded_cents = min(remote.refunded_cents, row.amount_cents)
    row.disputed = remote.disputed
    row.dispute = remote.dispute
    row.answer_by = remote.answer_by
    await access.session.flush()
    if newly_paid:
        if document.status == "issued":
            await billing.paid_by_card(access, document)
        await _tell_owners(access, row.id, "paid")
        log.info("invoice_paid", tenant_id=str(access.tenant_id), unexpected=row.unexpected)
    if disputed_anew and disputed_anew != "waiting":  # that one is the owner's own doing
        await _tell_owners(access, row.id, disputed_anew, about=str(remote.answer_by))
    if returned > 0:
        about = f"{returned}:{remote.refunded_cents}"
        await _tell_owners(access, row.id, "refund_failed", about=about, cents=returned)
    return remote


# What owners are told


async def _tell_owners(
    access: Access, payment_id: UUID, news: News, *, about: str = "", cents: int = 0
) -> None:
    """Once for each piece of news. `about` tells one apart from an earlier one of its kind."""
    same = "" if news == "paid" else f":{news}:{about}"
    owners = await access.session.scalars(
        select(User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.role == "owner", Membership.status == "active", User.status == "active")
    )
    for user_id in owners.all():
        await outbox.enqueue_billing(
            access.session,
            access.tenant_id,
            outbox.PAYMENT_EMAIL,
            key=f"{payment_id}:{user_id}{same}",
            payload={
                "payment_id": str(payment_id),
                "user_id": str(user_id),
                "news": news,
                "cents": cents,
            },
        )


async def send_email(
    database: Database,
    mailer: TransactionalMailer,
    origin: str,
    tenant_id: UUID,
    event_id: UUID,
    payload: dict[str, Any],
) -> None:
    async with CallerLine(database, tenant_id).open("member") as access:
        email = await access.session.scalar(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                User.id == UUID(payload["user_id"]),
                User.status == "active",
                Membership.role == "owner",
                Membership.status == "active",
            )
        )
        found = (
            await access.session.execute(
                select(InvoicePayment, BillingDocument)
                .join(BillingDocument, BillingDocument.id == InvoicePayment.document_id)
                .where(InvoicePayment.id == UUID(payload["payment_id"]))
            )
        ).first()
        if email is None or found is None:
            return
        row, document = found
        news: News = payload.get("news", "paid")
        if news in ("asked", "open", "lost", "won") and row.dispute != news:
            return  # it has moved on since, and that is told by itself
        zone = await access.session.scalar(select(BusinessProfile.timezone))
        subject, lines = _words(row, document, news, int(payload.get("cents", 0)), zone or "UTC")
        if row.mode != "live":
            lines.insert(1, "This was a test payment. No real money moved.")
        lines.append(f"See it here:\n\n{origin}/quotes/{document.id}")
    await mailer.send(
        to=email,
        subject=subject,
        text="\n\n".join(lines),
        idempotency_key=f"payment-{tenant_id}-{event_id}",
    )
    log.info("payment_email_sent", news=news)


def _words(
    row: InvoicePayment, document: BillingDocument, news: News, cents: int, zone: str
) -> tuple[str, list[str]]:
    invoice = f"invoice {billing.number_text(document)}"
    amount = money(row.amount_cents, row.currency)
    if news == "paid":
        if row.unexpected:
            closed = "void" if document.status == "void" else "paid"
            then = (
                f"The invoice was already marked {closed}, so check whether to refund this "
                "payment. Refunds are made in your Stripe dashboard."
            )
        else:
            then = "The invoice is now marked paid."
        return f"I{invoice[1:]} was paid", [f"A customer paid {invoice} by card: {amount}.", then]
    if news == "refund_failed":
        return f"A refund for {invoice} failed", [
            f"A refund of {money(cents, row.currency)} for {invoice} didn't reach the customer.",
            "The money is back in your Stripe account, so agree with the customer on another way "
            "to return it.",
        ]
    if news == "won":
        return f"You won the dispute over {invoice}", [
            f"The customer's bank decided in your favor over {invoice} ({amount}).",
            "Stripe returns the money it held.",
        ]
    if news == "lost":
        return f"The dispute over {invoice} was lost", [
            f"The customer's bank decided for the customer over {invoice} ({amount}).",
            "The disputed money stays with the customer. The invoice still says paid here, and "
            "the payment no longer counts as received.",
        ]
    when = f" by {_day(row.answer_by, zone)}" if row.answer_by else " soon"
    if news == "asked":
        return f"A customer's bank is asking about {invoice}", [
            f"A customer's bank is asking about the card payment of {invoice} ({amount}).",
            "No money has been taken back. A good answer now can prevent a dispute.",
            f"Answer{when}, in your Stripe dashboard.",
        ]
    return f"A customer is disputing {invoice}", [
        f"A customer told their bank that the card payment of {invoice} ({amount}) isn't right, "
        "and the bank has taken the money back for now.",
        f"Answer{when}, in your Stripe dashboard, with anything that shows what was agreed and "
        "done. Without an answer the money is lost.",
    ]


def _day(moment: datetime, zone: str) -> str:
    local = moment.astimezone(ZoneInfo(zone))
    return f"{local:%A, %B} {local.day}, {local.year}"
