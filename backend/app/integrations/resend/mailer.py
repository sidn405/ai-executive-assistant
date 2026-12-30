import asyncio
import base64
import re
from collections.abc import Sequence
from email.utils import formataddr, parseaddr

import resend

from app.integrations.ports import Attachment, BulkEmail

# Resend takes 10 requests a second for the whole account (its documentation, December 2026). Half
# of that leaves room for a second copy of the app while a new version starts.
GAP_SECONDS = 0.2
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
        self._next = 0.0

    async def _take_turn(self) -> None:
        now = asyncio.get_running_loop().time()
        turn = max(now, self._next)
        self._next = turn + GAP_SECONDS
        await asyncio.sleep(turn - now)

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
        await self._take_turn()
        await asyncio.to_thread(resend.Emails.send, params, options)

    async def send_many(
        self,
        emails: Sequence[BulkEmail],
        *,
        idempotency_key: str,
        sender_name: str,
        reply_to: str | None,
    ) -> set[int]:
        params: list[resend.Emails.SendParams] = []
        for email in emails:
            one: resend.Emails.SendParams = {
                "from": sender(self._sender, sender_name),
                "to": [email.to],
                "subject": email.subject,
                "text": email.text,
                "html": email.html,
            }
            if reply_to:
                one["reply_to"] = reply_to
            if email.unsubscribe_url:
                # The mail program's own unsubscribe button (RFC 8058).
                one["headers"] = {
                    "List-Unsubscribe": f"<{email.unsubscribe_url}>",
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                }
            if email.labels:
                one["tags"] = [{"name": n, "value": v} for n, v in email.labels.items()]
            params.append(one)
        # "permissive": one address it won't take doesn't stop the others.
        options: resend.Batch.SendOptions = {
            "idempotency_key": idempotency_key,
            "batch_validation": "permissive",
        }
        await self._take_turn()
        answer = await asyncio.to_thread(resend.Batch.send, params, options)
        return {error["index"] for error in answer.get("errors") or []}
