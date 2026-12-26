"""Notices from Stripe. No cookie: each is trusted only after its signature checks out."""

from fastapi import APIRouter, Request, Response

from app.api.payments import Provider
from app.api.signed import signed
from app.api.subscription import Billing
from app.auth.dependencies import AppDatabase
from app.services import card_payments, payments

router = APIRouter(prefix="/webhooks/stripe", tags=["webhooks"], include_in_schema=False)


@router.post("", status_code=204)
async def notice(request: Request, database: AppDatabase, provider: Billing) -> Response:
    signature = request.headers.get("stripe-signature", "")
    found = await signed(request, "stripe", lambda body: provider.read_notice(body, signature))
    if found:
        await payments.receive(database, found)
    return Response(status_code=204)


@router.post("/connect", status_code=204)
async def account_notice(request: Request, database: AppDatabase, provider: Provider) -> Response:
    """About businesses' own accounts. Stripe signs these with another secret."""
    signature = request.headers.get("stripe-signature", "")
    found = await signed(request, "stripe", lambda body: provider.read_notice(body, signature))
    if found:
        await card_payments.receive(database, found)
    return Response(status_code=204)
