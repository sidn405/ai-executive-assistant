"""Copying issued invoices, and their payment, into the business's own QuickBooks company.

One way only: nothing in QuickBooks changes anything here. Invoices issued while it is connected
are added once each; when one is paid here a payment is recorded there, and when it is voided here
it is voided there. An invoice that already has its own payment there is left alone.

Each invoice has a row that says how far its copy has got, saved after every step. Before adding
an invoice the job looks for its number there, and before adding a payment it looks at what is
owed, so a repeated job, or one whose answer was lost, adds nothing twice. QuickBooks is called
with no transaction open, and a lease keeps two jobs of one business apart.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.auth.sealed import Sealer, SealError, SignInState
from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import (
    Books,
    BooksClient,
    BooksError,
    BooksInvoice,
    BooksLine,
)
from app.models import (
    BillingDocument,
    Customer,
    CustomerContact,
    DocumentLine,
    QuickBooksConnection,
    QuickBooksCustomer,
    QuickBooksInvoice,
)
from app.services import audit, outbox, plans
from app.services.billing import number_text
from app.services.calls import CallerLine

log = structlog.get_logger()

LEASE = timedelta(minutes=2)  # longer than a job may take
SHOWN = 20
PROVIDER = "quickbooks"  # in the signed state of a sign-in

Problem = Literal[
    "currency",
    "sales_tax_off",
    "number_taken",
    "name_taken",
    "no_income_account",
    "total_differs",
    "deleted_there",
    "paid_there",
    "unavailable",
    "refused",
]
CODES: dict[str, Problem] = {
    "6240": "name_taken",
    "6140": "number_taken",
    "no_income_account": "no_income_account",
}


@dataclass(frozen=True)
class QuickBooksAccess:
    """What this site needs to use QuickBooks at all."""

    books: Books
    sealer: Sealer


class Busy(Exception):
    """Another job of this business is using QuickBooks. Tried again later."""


class _Failed(Exception):
    def __init__(self, problem: Problem, code: str | None = None) -> None:
        super().__init__(problem)
        self.problem, self.code = problem, code


# ----- Connecting and disconnecting (the owner, in the app) -----


@dataclass(frozen=True)
class FailedInvoice:
    document_id: UUID
    number: str | None
    problem: str
    code: str | None


@dataclass(frozen=True)
class Status:
    connection: QuickBooksConnection | None  # only while connected
    waiting: int
    failed: Sequence[FailedInvoice]
    failures: int


async def status(access: Access, quickbooks: QuickBooksAccess | None) -> Status:
    connection = await _connected(access, quickbooks)
    if connection is None:
        return Status(None, 0, [], 0)
    counts: dict[str, int] = {
        status: count
        for status, count in await access.session.execute(
            select(QuickBooksInvoice.status, func.count()).group_by(QuickBooksInvoice.status)
        )
    }
    rows = await access.session.execute(
        select(QuickBooksInvoice, BillingDocument)
        .join(BillingDocument, BillingDocument.id == QuickBooksInvoice.document_id)
        .where(QuickBooksInvoice.status == "failed")
        .order_by(BillingDocument.number.desc())
        .limit(SHOWN)
    )
    failed = [
        FailedInvoice(d.id, number_text(d), i.problem or "refused", i.problem_code) for i, d in rows
    ]
    return Status(connection, counts.get("waiting", 0), failed, counts.get("failed", 0))


async def start_sign_in(
    access: Access, quickbooks: QuickBooksAccess, redirect_uri: str, *, plans_on: bool
) -> tuple[str, str]:
    """Intuit's sign-in page, and the nonce the browser must bring back in a cookie."""
    await check_plan(access, plans_on=plans_on)
    if await _connected(access, quickbooks, working=True):
        raise AppError(409, "quickbooks_connected", "QuickBooks is already connected.")
    assert access.user_id  # noqa: S101 - an owner
    state = SignInState.new(PROVIDER, access.tenant_id, access.user_id)
    url = quickbooks.books.sign_in_url(
        redirect_uri=redirect_uri,
        state=quickbooks.sealer.sign_state(state),
        tenant_id=access.tenant_id,
    )
    return url, state.nonce


def read_sign_in(quickbooks: QuickBooksAccess, state: str, nonce: str | None) -> SignInState:
    try:
        found = quickbooks.sealer.read_state(state)
    except SealError:
        raise _expired() from None
    if found.provider != PROVIDER or not nonce or nonce != found.nonce:
        raise _expired()
    return found


def _expired() -> AppError:
    return AppError(400, "sign_in_expired", "That sign-in has expired. Start again.")


async def finish_sign_in(
    access: Access,
    quickbooks: QuickBooksAccess,
    *,
    code: str,
    company_id: str,
    redirect_uri: str,
    plans_on: bool,
) -> None:
    await check_plan(access, plans_on=plans_on)
    if not (company_id.isascii() and company_id.isdigit() and len(company_id) <= 30):
        raise _expired()
    try:
        client = await quickbooks.books.sign_in(
            code=code, redirect_uri=redirect_uri, company_id=company_id
        )
        try:
            company = await client.company()
        finally:
            await client.close()
    except BooksError as error:
        raise AppError(
            503, "quickbooks_unavailable", "QuickBooks couldn't be connected. Try again shortly."
        ) from error
    mode = quickbooks.books.mode
    await access.session.execute(
        insert(QuickBooksConnection)
        .values(
            tenant_id=access.tenant_id,
            mode=mode,
            company_id=company_id,
            company_name=company.name,
            connected_at=func.now(),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id"])
    )
    connection = (
        await access.session.scalars(select(QuickBooksConnection).with_for_update())
    ).one()
    if (connection.mode, connection.company_id) != (mode, company_id):
        # Another company: what was sent to the last one says nothing about this one.
        await access.session.execute(delete(QuickBooksInvoice))
        await access.session.execute(delete(QuickBooksCustomer))
        connection.item_id = connection.last_sent_at = None
    connection.mode, connection.company_id = mode, company_id
    connection.company_name = company.name
    connection.credentials = quickbooks.sealer.seal(
        client.credentials(), access.tenant_id, connection.id
    )
    connection.connected_at = func.now()
    connection.connected_by = access.user_id
    connection.lease_until = None  # a job still running for the old sign-in saves nothing more
    connection.problem = connection.problem_at = None
    audit.record(access, "quickbooks.connect", target=connection.id, changes={"mode": mode})
    await _queue(access, ("waiting",))


async def disconnect(access: Access, quickbooks: QuickBooksAccess | None) -> None:
    """Forgets the sign-in, and asks Intuit to end it. What was sent stays in QuickBooks."""
    connection = await access.session.scalar(select(QuickBooksConnection).with_for_update())
    if connection is None or connection.credentials is None:
        raise AppError(404, "not_connected", "QuickBooks isn't connected.")
    if quickbooks and quickbooks.books.mode == connection.mode:
        try:
            stored = quickbooks.sealer.open(connection.credentials, access.tenant_id, connection.id)
            client = quickbooks.books.client(connection.company_id, stored)
            try:
                await client.revoke()
            finally:
                await client.close()
        except (SealError, BooksError, KeyError):
            pass  # forgotten here either way
    connection.credentials = None
    connection.problem = connection.problem_at = None
    audit.record(access, "quickbooks.disconnect", target=connection.id)


async def send_again(
    access: Access, quickbooks: QuickBooksAccess | None, *, plans_on: bool
) -> None:
    await check_plan(access, plans_on=plans_on)
    if await _connected(access, quickbooks, working=True) is None:
        raise AppError(409, "not_connected", "Connect QuickBooks first.")
    await _queue(access, ("waiting", "failed"))


async def check_plan(access: Access, *, plans_on: bool) -> None:
    has = await plans.includes(access.session, "quickbooks", plans_on=plans_on)
    if not has.allowed:
        raise AppError(
            402,
            "plan_no_quickbooks",
            f"QuickBooks comes with these plans: {', '.join(has.plans)}.",
        )


async def _connected(
    access: Access, quickbooks: QuickBooksAccess | None, *, working: bool = False
) -> QuickBooksConnection | None:
    if quickbooks is None:
        return None
    query = select(QuickBooksConnection).where(
        QuickBooksConnection.credentials.is_not(None),
        QuickBooksConnection.mode == quickbooks.books.mode,
    )
    if working:
        query = query.where(QuickBooksConnection.problem.is_(None))
    found: QuickBooksConnection | None = await access.session.scalar(query)
    return found


async def _queue(access: Access, statuses: tuple[str, ...]) -> None:
    queued = await access.session.scalars(
        update(QuickBooksInvoice)
        .where(QuickBooksInvoice.status.in_(statuses))
        .values(status="waiting", problem=None, problem_code=None)
        .returning(QuickBooksInvoice.document_id)
    )
    for document_id in queued.all():
        await outbox.enqueue_quickbooks_invoice(access.session, access.tenant_id, document_id)


# ----- Sending one invoice (a background job) -----


@dataclass
class _Work:
    line: CallerLine
    client: BooksClient
    connection_id: UUID
    lease: datetime
    item_id: str | None
    document: BillingDocument
    lines: Sequence[DocumentLine]
    customer: Customer
    email: str | None
    phone: str | None
    customer_there: str | None
    quickbooks_id: str | None
    payment_id: str | None
    refusals: int

    def again(self, what: str) -> str:
        """The same for the same request, until QuickBooks has refused it. At most 50 characters."""
        return f"{what}-{self.document.id.hex}-{self.refusals}"


async def send_invoice(
    database: Database,
    quickbooks: QuickBooksAccess,
    tenant_id: UUID,
    document_id: UUID,
    *,
    plans_on: bool,
    last_try: bool,
) -> None:
    line = CallerLine(database, tenant_id)
    work = await _begin(line, quickbooks, document_id, plans_on=plans_on)
    if work is None:
        return
    signed_out = False
    try:
        try:
            await _send(work)
        except BooksError as error:
            if error.reason == "signed_out":
                signed_out = True  # the invoice waits until the owner connects again
            elif error.reason == "unavailable" and not last_try:
                raise
            elif error.reason == "unavailable":
                await _fail(work, "unavailable", None)
            else:
                await _fail(work, CODES.get(error.code or "", "refused"), error.code)
        except _Failed as failed:
            await _fail(work, failed.problem, failed.code)
    finally:
        await _finish(work, quickbooks.sealer, signed_out=signed_out)
        await work.client.close()


async def _begin(
    line: CallerLine, quickbooks: QuickBooksAccess, document_id: UUID, *, plans_on: bool
) -> _Work | None:
    now = datetime.now(UTC)
    async with line.open("member") as access:
        session = access.session
        connection = await session.scalar(select(QuickBooksConnection).with_for_update())
        if (
            connection is None
            or connection.credentials is None
            or connection.problem is not None
            or connection.mode != quickbooks.books.mode
        ):
            return None  # it waits
        if not (await plans.includes(session, "quickbooks", plans_on=plans_on)).allowed:
            return None
        link = await session.scalar(
            select(QuickBooksInvoice).where(QuickBooksInvoice.document_id == document_id)
        )
        if link is None or link.status != "waiting":
            return None
        if connection.lease_until and connection.lease_until > now:
            raise Busy
        document = await session.get_one(BillingDocument, document_id)
        customer = await session.get_one(Customer, document.customer_id)
        contacts = await session.execute(
            select(CustomerContact.kind, CustomerContact.value)
            .where(CustomerContact.customer_id == customer.id)
            .order_by(CustomerContact.created_at.desc(), CustomerContact.id.desc())
        )
        first = {kind: value for kind, value in contacts}  # the oldest of each kind
        try:
            stored = quickbooks.sealer.open(connection.credentials, access.tenant_id, connection.id)
        except SealError:  # the site's key was changed
            connection.problem, connection.problem_at = "signed_out", func.now()
            return None
        connection.lease_until = now + LEASE
        return _Work(
            line=line,
            client=quickbooks.books.client(connection.company_id, stored),
            connection_id=connection.id,
            lease=connection.lease_until,
            item_id=connection.item_id,
            document=document,
            lines=(
                await session.scalars(
                    select(DocumentLine)
                    .where(DocumentLine.document_id == document_id)
                    .order_by(DocumentLine.position)
                )
            ).all(),
            customer=customer,
            email=first.get("email"),
            phone=first.get("phone"),
            customer_there=await session.scalar(
                select(QuickBooksCustomer.quickbooks_id).where(
                    QuickBooksCustomer.customer_id == customer.id
                )
            ),
            quickbooks_id=link.quickbooks_id,
            payment_id=link.payment_id,
            refusals=link.refusals,
        )


async def _hold(access: Access, work: _Work) -> QuickBooksConnection:
    """The connection, if this job still has it: not once another company may be connected."""
    found = await access.session.scalar(
        select(QuickBooksConnection)
        .where(QuickBooksConnection.lease_until == work.lease)
        .with_for_update()
    )
    if found is None:
        raise Busy
    return found


async def _finish(work: _Work, sealer: Sealer, *, signed_out: bool) -> None:
    async with work.line.open("member") as access:
        connection = await access.session.get_one(
            QuickBooksConnection, work.connection_id, with_for_update=True
        )
        if connection.lease_until != work.lease:
            return  # it took too long, and another job has it
        connection.lease_until = None
        if connection.credentials is None:
            return  # disconnected meanwhile
        connection.credentials = sealer.seal(
            work.client.credentials(), access.tenant_id, connection.id
        )
        if signed_out:
            connection.problem, connection.problem_at = "signed_out", func.now()


async def _send(work: _Work) -> None:
    document = work.document
    differs = False
    if work.quickbooks_id is None:
        if document.status == "void":  # it never got there, and now needn't
            async with work.line.open("member") as access:
                await access.session.execute(
                    delete(QuickBooksInvoice).where(QuickBooksInvoice.document_id == document.id)
                )
            return
        differs = await _add(work)
    assert work.quickbooks_id  # noqa: S101 - set by _add
    if document.status == "paid":
        await _pay(work)
    elif document.status == "void":
        await _void(work)
    if differs:
        raise _Failed("total_differs")
    await _save(work, status="sent")


async def _add(work: _Work) -> bool:
    """True if QuickBooks came to another total."""
    document, client = work.document, work.client
    company = await client.company()
    if company.currency and company.currency != document.currency:
        raise _Failed("currency")
    if document.tax_cents and not company.charges_sales_tax:
        raise _Failed("sales_tax_off")
    number = number_text(document)
    assert number and document.issued_on  # noqa: S101 - it is issued
    found = await client.find_invoice(number)
    if found and str(document.id) not in found.note:
        raise _Failed("number_taken")
    if found is None:
        customer_there = await _customer(work)
        if work.item_id is None:
            work.item_id = await client.item()
            async with work.line.open("member") as access:
                (await _hold(access, work)).item_id = work.item_id
        found = await client.add_invoice(
            BooksInvoice(
                number=number,
                customer_id=customer_there,
                item_id=work.item_id,
                issued_on=document.issued_on,
                due_on=document.due_on,
                lines=[
                    BooksLine(x.description, x.quantity, x.unit_price_cents, x.line_total_cents)
                    for x in work.lines
                ],
                tax_cents=document.tax_cents,
                note=f"Added by your assistant. Its reference: {document.id}",
            ),
            again=work.again("invoice"),
        )
    work.quickbooks_id = found.id
    await _save(work)
    return found.total_cents != document.total_cents


async def _customer(work: _Work) -> str:
    if work.customer_there is None:
        customer = work.customer
        name = customer.display_name or work.email or work.phone or f"Customer {customer.id}"
        # By customer, not invoice: two invoices must not add them twice.
        work.customer_there = await work.client.customer(
            name=name,
            email=work.email,
            phone=work.phone,
            again=f"c-{customer.id.hex}-{work.refusals}",
        )
        async with work.line.open("member") as access:
            await _hold(access, work)
            await access.session.execute(
                insert(QuickBooksCustomer)
                .values(
                    tenant_id=access.tenant_id,
                    customer_id=customer.id,
                    quickbooks_id=work.customer_there,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "customer_id"])
            )
    return work.customer_there


async def _pay(work: _Work) -> None:
    document = work.document
    assert work.quickbooks_id and document.paid_on  # noqa: S101
    if work.payment_id:
        return
    there = await work.client.invoice(work.quickbooks_id)
    if there is None:
        raise _Failed("deleted_there")
    owed = min(there.balance_cents, document.total_cents)
    if owed <= 0:
        return  # already recorded there, by hand or by a try whose answer was lost
    work.payment_id = await work.client.pay(
        invoice_id=work.quickbooks_id,
        customer_id=await _customer(work),
        amount_cents=owed,
        day=document.paid_on,
        again=work.again("payment"),
    )
    await _save(work)


async def _void(work: _Work) -> None:
    assert work.quickbooks_id  # noqa: S101
    there = await work.client.invoice(work.quickbooks_id)
    if there is None or there.total_cents == 0:
        return  # gone or void there already
    if there.balance_cents < there.total_cents:
        raise _Failed("paid_there")
    await work.client.void(work.quickbooks_id)


async def _save(
    work: _Work,
    *,
    status: Literal["sent", "failed"] | None = None,
    problem: Problem | None = None,
    code: str | None = None,
) -> None:
    async with work.line.open("member") as access:
        session = access.session
        connection = await _hold(access, work)
        link = (
            await session.scalars(
                select(QuickBooksInvoice)
                .where(QuickBooksInvoice.document_id == work.document.id)
                .with_for_update()
            )
        ).one()
        link.quickbooks_id, link.payment_id = work.quickbooks_id, work.payment_id
        if status is None:
            return
        # Paid or voided here while this ran: that has a job of its own, so it still waits.
        now = await session.scalar(
            select(BillingDocument.status).where(BillingDocument.id == work.document.id)
        )
        if now != work.document.status:
            return
        link.status, link.problem, link.problem_code = status, problem, code
        if status == "sent":
            connection.last_sent_at = func.now()
        elif problem != "unavailable":
            link.refusals = min(link.refusals + 1, 9999)


async def _fail(work: _Work, problem: Problem, code: str | None) -> None:
    log.info("quickbooks_invoice_failed", problem=problem, code=code)
    await _save(work, status="failed", problem=problem, code=code)
