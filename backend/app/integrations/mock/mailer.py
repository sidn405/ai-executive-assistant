"""Development stand-in for email. Nothing is sent: messages are saved as local files."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.integrations.ports import Attachment, BulkEmail


class DevOutboxMailer:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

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
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Like Resend, a repeat with the same key is not sent again."""
        now = datetime.now(UTC)
        suffix = sha256(idempotency_key.encode()).hexdigest()[:16] if idempotency_key else None
        if suffix and any(self._directory.glob(f"*-{suffix}.json")):
            return
        message = {
            "id": f"{now:%Y%m%dT%H%M%S%f}-{suffix or uuid4().hex[:8]}",
            "sent_at": now.isoformat(),
            "to": to,
            "subject": f"[MOCK] {subject}",
            "text": text,
            "sender_name": sender_name,
            "reply_to": reply_to,
            # Names and sizes only: the files themselves stay out of the folder.
            "attachments": [
                {"filename": a.filename, "content_type": a.content_type, "size": len(a.content)}
                for a in attachments
            ],
            **(extra or {}),
        }
        await asyncio.to_thread(self._write, message)

    async def send_many(
        self,
        emails: Sequence[BulkEmail],
        *,
        idempotency_key: str,
        sender_name: str,
        reply_to: str | None,
    ) -> set[int]:
        for i, email in enumerate(emails):
            await self.send(
                to=email.to,
                subject=email.subject,
                text=email.text,
                idempotency_key=f"{idempotency_key}-{i}",
                sender_name=sender_name,
                reply_to=reply_to,
                extra={
                    "html": email.html,
                    "unsubscribe_url": email.unsubscribe_url,
                    "labels": email.labels,
                },
            )
        return set()

    def _write(self, message: dict[str, Any]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._directory / f"{message['id']}.json"
        path.touch(mode=0o600)  # messages contain sign-in links
        path.write_text(json.dumps(message, indent=2))


def read_messages(directory: Path, limit: int = 20) -> list[dict[str, Any]]:
    """Newest first."""
    paths = sorted(directory.glob("*.json"), reverse=True)[:limit]
    return [json.loads(path.read_text()) for path in paths]
