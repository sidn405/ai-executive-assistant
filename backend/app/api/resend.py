"""Notices from Resend about emails that didn't arrive or weren't wanted."""

from fastapi import APIRouter, Request, Response

from app.api.signed import signed
from app.auth.dependencies import AppDatabase
from app.errors import AppError
from app.integrations.ports import MailNotices
from app.services import newsletter_delivery

router = APIRouter(prefix="/webhooks/resend", tags=["webhooks"], include_in_schema=False)


@router.post("", status_code=204)
async def notice(request: Request, database: AppDatabase) -> Response:
    provider: MailNotices | None = request.app.state.resources.mail_notices
    if provider is None:
        raise AppError(404, "not_found", "Not found.")
    found = await signed(
        request, "resend", lambda body: provider.read_notice(body, request.headers)
    )
    if found:
        await newsletter_delivery.receive(database, found)
    return Response(status_code=204)
