import asyncio
import base64
import re
from collections.abc import Sequence
from email.utils import formataddr, parseaddr

import resend

from app.integrations.ports import Attachment

UNSAFE = re.compile(r"[\x00-\x1f\x7f<>\"\\]")


def sender(configured: str, name: str | None) -> str:
    """The configured address, under another display name if one is given. The name is reduced
    to one plain line, so it can never add a header or change the address."""
    if not name:
        return configured
    cleaned = " ".join(UNSAFE.sub(" ", name).split())[:70]
    _, address = parseaddr(configured)
    return formataddr((cleaned, address)) if cleaned and address else configured


class ResendMailer:
    def __init__(self, *, api_key: str, sender: str) -> None:
        resend.api_key = api_key  # the SDK keeps its key globally
        self._sender = sender

    async def send(
        self,
        *,
        to: str,
        subject: str,
        text: str,
        idempotency_key: str | None = None,
        sender_name: str | None = None,
        reply_to: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> None:
        """With a key, Resend sends a repeat of the same request only once (within 24 hours)."""
        params: resend.Emails.SendParams = {
            "from": sender(self._sender, sender_name),
            "to": [to],
            "subject": subject,
            "text": text,
        }
        if reply_to:
            params["reply_to"] = reply_to
        if attachments:
            params["attachments"] = [
                {
                    "filename": a.filename,
                    "content": base64.b64encode(a.content).decode(),
                    "content_type": a.content_type,
                }
                for a in attachments
            ]
        options: resend.Emails.SendOptions = {}
        if idempotency_key:
            options["idempotency_key"] = idempotency_key
        await asyncio.to_thread(resend.Emails.send, params, options)
