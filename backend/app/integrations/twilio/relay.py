"""ConversationRelay's WebSocket messages, translated to and from plain events.

Twilio sends `setup` once per connection, then `prompt` for each thing the caller says, and
`interrupt` when the caller talks over the assistant. We send `text` tokens as they are written.
"""

import json
from typing import Any

from app.integrations.ports import CallEvent, Interrupted, Other, Pressed, Said, Started


class Malformed(ValueError):
    pass


def read(raw: str) -> CallEvent:
    try:
        message: Any = json.loads(raw)
        kind = message["type"]
        if kind == "setup":
            return Started(
                session_id=_text(message["sessionId"]),
                call_sid=_text(message["callSid"]),
                account_sid=_text(message["accountSid"]),
                dialled=_text(_line(message)),
                reconnected=message.get("connectionType") == "reconnect",
            )
        if kind == "prompt" and message.get("last", True):
            return Said(_text(message["voicePrompt"]))
        if kind == "interrupt":
            return Interrupted(_text(message.get("utteranceUntilInterrupt", "")))
        if kind == "dtmf":
            return Pressed(_text(message["digit"]))
        return Other(str(kind) if kind != "prompt" else "partial_prompt")
    except (ValueError, KeyError, TypeError) as error:
        raise Malformed from error


def _line(message: Any) -> Any:
    """The business's number. On a call the assistant made, `to` is the customer's, so our own
    reply that opened the conversation names the business's."""
    return (message.get("customParameters") or {}).get("line") or message["to"]


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError
    return value


def token(text: str, *, last: bool = False) -> str:
    return json.dumps({"type": "text", "token": text, "last": last})


def end(handoff: str) -> str:
    """Ends the live conversation. Twilio passes `handoff` to the <Connect> action address."""
    return json.dumps({"type": "end", "handoffData": handoff})
