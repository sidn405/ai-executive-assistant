import asyncio

import resend


class ResendMailer:
    def __init__(self, *, api_key: str, sender: str) -> None:
        resend.api_key = api_key  # the SDK keeps its key globally
        self._sender = sender

    async def send(
        self, *, to: str, subject: str, text: str, idempotency_key: str | None = None
    ) -> None:
        """With a key, Resend sends a repeat of the same request only once (within 24 hours)."""
        params: resend.Emails.SendParams = {
            "from": self._sender,
            "to": [to],
            "subject": subject,
            "text": text,
        }
        options: resend.Emails.SendOptions = {}
        if idempotency_key:
            options["idempotency_key"] = idempotency_key
        await asyncio.to_thread(resend.Emails.send, params, options)
