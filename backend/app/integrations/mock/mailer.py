"""Development stand-in for email. Nothing is sent: messages are saved as local files."""

import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4


class DevOutboxMailer:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    async def send(
        self, *, to: str, subject: str, text: str, idempotency_key: str | None = None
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
        }
        await asyncio.to_thread(self._write, message)

    def _write(self, message: dict[str, str]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._directory / f"{message['id']}.json"
        path.touch(mode=0o600)  # messages contain sign-in links
        path.write_text(json.dumps(message, indent=2))


def read_messages(directory: Path, limit: int = 20) -> list[dict[str, str]]:
    """Newest first."""
    paths = sorted(directory.glob("*.json"), reverse=True)[:limit]
    return [json.loads(path.read_text()) for path in paths]
