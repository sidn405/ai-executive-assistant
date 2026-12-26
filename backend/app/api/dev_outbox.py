"""Local development only: shows emails that the mock mailer did not send."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.dependencies import AppSettings
from app.integrations.mock.mailer import read_messages

router = APIRouter(prefix="/dev", tags=["development"])


class DevAttachment(BaseModel):
    filename: str
    size: int


class DevMessage(BaseModel):
    id: str
    sent_at: str
    to: str
    subject: str
    text: str
    reply_to: str | None = None
    attachments: list[DevAttachment] = []
    labels: dict[str, str] = {}


@router.get("/outbox")
def outbox(settings: AppSettings) -> list[DevMessage]:
    return [DevMessage(**message) for message in read_messages(settings.dev_outbox_dir)]
