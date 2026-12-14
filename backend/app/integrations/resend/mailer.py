import asyncio

import resend


class ResendMailer:
    def __init__(self, *, api_key: str, sender: str) -> None:
        resend.api_key = api_key  # the SDK keeps its key globally
        self._sender = sender

    async def send(self, *, to: str, subject: str, text: str) -> None:
        params: resend.Emails.SendParams = {
            "from": self._sender,
            "to": [to],
            "subject": subject,
            "text": text,
        }
        await asyncio.to_thread(resend.Emails.send, params)
