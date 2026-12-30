"""Customers paying invoices by card: the business's account, and the page a payment link opens."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from app.api.fields import Input
from app.auth import rate_limit
from app.auth.dependencies import AppDatabase, AppSettings, CurrentDevice, Limiter
from app.auth.tenancy import CurrentBusiness
from app.errors import AppError
from app.integrations.ports import BillingError, CardPayments, Dispute
from app.services import billing
from app.services import card_payments as service

router = APIRouter(tags=["payments"])


class OnlinePayments(BaseModel):
    mode: Literal["off", "mock", "test", "live"] = Field(
        description="off: not available on this site yet. Only `live` takes real money"
    )
    state: service.ConnectionState = Field(
        description="unfinished: the owner still has details to give. checking: the provider is "
        "looking at them. ready: it may take cards"
    )
    enabled: bool = Field(description="The owner's own switch")
    fee_bp: int = Field(description="The site's share of each payment, in basis points")


class Switch(Input):
    enabled: StrictBool


class Link(BaseModel):
    url: str


class InvoicePayment(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    mode: Literal["mock", "test", "live"]
    amount_cents: int
    fee_cents: int = Field(description="The site's share. The provider's own fee isn't known here")
    refunded_cents: int
    currency: str
    disputed: bool = Field(description="The customer's bank holds the money or took it back")
    dispute: Dispute | None = Field(
        description="asked: the bank has a question and no money moved. open: it took the money "
        "and wants an answer. waiting: it has the answer. Then lost or won"
    )
    answer_by: datetime | None = Field(description="When the bank wants an answer")
    unexpected: bool = Field(description="The invoice was already marked paid or void")
    paid_at: datetime


class InvoicePayments(BaseModel):
    pay_url: str | None = Field(description="Null while this invoice can't be paid online")
    payments: list[InvoicePayment]


class Token(Input):
    token: Annotated[str, StringConstraints(min_length=20, max_length=100)]


class Look(Token):
    check: StrictBool = Field(default=False, description="Ask the provider first")


class Bill(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    business: str
    number: str
    total_cents: int
    currency: str
    due_on: date | None
    state: service.BillState
    mode: Literal["mock", "test", "live"]


class PayPage(BaseModel):
    url: str | None = Field(description="Null when there is nothing to pay: look at it again")


def optional_provider(request: Request) -> CardPayments | None:
    found: CardPayments | None = request.app.state.resources.card_payments
    return found


def get_provider(request: Request) -> CardPayments:
    found = optional_provider(request)
    if found is None:
        raise AppError(409, "payments_off", "Online payments aren't available yet.")
    return found


def pay_links(request: Request, settings: AppSettings) -> service.PayLinks | None:
    found = optional_provider(request)
    return service.PayLinks(settings.origin, found.mode) if found else None


Provider = Annotated[CardPayments, Depends(get_provider)]
MaybeProvider = Annotated[CardPayments | None, Depends(optional_provider)]
Links = Annotated[service.PayLinks | None, Depends(pay_links)]


def refusal(_: BillingError) -> AppError:
    return AppError(
        503, "payments_unavailable", "The payment service can't be reached. Try again shortly."
    )


async def _limited(current: CurrentBusiness, limiter: Limiter) -> None:
    await limiter.hit(rate_limit.BILLING, str(current.user_id))


LIMITED = [Depends(_limited)]


async def _present(current: CurrentBusiness, provider: CardPayments | None) -> OnlinePayments:
    async with current.open("admin") as access:
        if provider is None:
            return OnlinePayments(mode="off", state="none", enabled=True, fee_bp=service.FEE_BP)
        found = await service.connection(access, provider.mode)
    return OnlinePayments(
        mode=provider.mode, state=found.state, enabled=found.enabled, fee_bp=service.FEE_BP
    )


@router.get("/online-payments")
async def get_online_payments(current: CurrentBusiness, provider: MaybeProvider) -> OnlinePayments:
    return await _present(current, provider)


@router.post("/online-payments/connect", dependencies=LIMITED)
async def connect(current: CurrentBusiness, provider: Provider, settings: AppSettings) -> Link:
    """The provider's page where the owner opens or finishes the business's own account."""
    try:
        return Link(url=await service.connect(current, provider, settings.origin))
    except BillingError as error:
        raise refusal(error) from error


@router.post("/online-payments/refresh", dependencies=LIMITED)
async def refresh(current: CurrentBusiness, provider: Provider) -> OnlinePayments:
    """Asks the provider now, for someone just back from its page."""
    try:
        await service.refresh(current, provider)
    except BillingError as error:
        raise refusal(error) from error
    return await _present(current, provider)


@router.put("/online-payments/enabled")
async def set_enabled(body: Switch, current: CurrentBusiness, provider: Provider) -> OnlinePayments:
    """Off: links stop working. A page a customer already has open can still be paid for up to an
    hour."""
    async with current.open("owner") as access:
        await service.set_enabled(access, provider.mode, body.enabled)
    return await _present(current, provider)


@router.get("/documents/{document_id}/payments")
async def invoice_payments(
    document_id: UUID, current: CurrentBusiness, links: Links
) -> InvoicePayments:
    async with current.open("admin") as access:
        row = await billing.get_document(access, document_id)
        return InvoicePayments(
            pay_url=await service.pay_url(access, links, row.document),
            payments=[
                InvoicePayment.model_validate(p)
                for p in await service.payments_of(access, document_id)
            ],
        )


# For anyone with a link. The token comes in the body, so that no log of addresses holds it.


@router.post("/pay/view")
async def view_bill(
    body: Look, provider: Provider, database: AppDatabase, limiter: Limiter, device: CurrentDevice
) -> Bill:
    await limiter.hit(rate_limit.PAY_PAGE, device.ip_prefix)
    try:
        found = await service.view(database, provider, body.token, check=body.check)
    except BillingError as error:
        raise refusal(error) from error
    return Bill(**vars(found), mode=provider.mode)


@router.post("/pay/start")
async def start_payment(
    body: Token,
    provider: Provider,
    database: AppDatabase,
    limiter: Limiter,
    device: CurrentDevice,
    settings: AppSettings,
) -> PayPage:
    await limiter.hit(rate_limit.PAY_START, device.ip_prefix)
    try:
        url = await service.start(database, provider, settings.origin, body.token)
    except BillingError as error:
        raise refusal(error) from error
    return PayPage(url=url)
