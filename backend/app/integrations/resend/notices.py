"""What Resend tells us became of an email: https://resend.com/docs/webhooks/event-types"""

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import resend

from app.integrations.ports import InvalidSignature, MailNotice, Outcome

# Refused by Resend's own list of addresses that bounced or complained before, whoever wrote then.
ALREADY_BLOCKED = {"Suppressed", "OnAccountSuppressionList"}


class ResendNotices:
    def __init__(self, webhook_secret: str) -> None:
        self._secret = webhook_secret

    def read_notice(self, payload: bytes, headers: Mapping[str, str]) -> MailNotice | None:
        try:
            body = payload.decode()
            resend.Webhooks.verify(
                {
                    "payload": body,
                    "headers": {
                        "id": headers.get("svix-id", ""),
                        "timestamp": headers.get("svix-timestamp", ""),
                        "signature": headers.get("svix-signature", ""),
                    },
                    "webhook_secret": self._secret,
                }
            )
        except ValueError as error:
            raise InvalidSignature from error
        event = json.loads(body)
        outcome = _outcome(event)
        if outcome is None:
            return None
        labels = event["data"].get("tags") or {}
        try:
            return MailNotice(outcome, UUID(labels["tenant_id"]), UUID(labels["newsletter_send"]))
        except (KeyError, TypeError, ValueError):
            return None  # another kind of email


def _outcome(event: dict[str, Any]) -> Outcome | None:
    kind = event.get("type")
    if kind == "email.complained":
        return "complained"
    if kind == "email.suppressed":
        return "blocked"
    if kind == "email.bounced":
        bounce = event["data"].get("bounce") or {}
        if bounce.get("subType") in ALREADY_BLOCKED:
            return "blocked"
        # Anything else, such as a full mailbox, may work next time.
        return "bounced" if bounce.get("type") == "Permanent" else None
    return None
