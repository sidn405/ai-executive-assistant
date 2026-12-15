"""Twilio Programmable Voice. The only module that imports Twilio's SDK."""

import secrets
from collections.abc import Mapping

from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse


class TwilioCalls:
    def __init__(self, account_sid: str, auth_token: str, *, name: str = "twilio") -> None:
        self.name = name
        self._account_sid = account_sid
        self._token = auth_token
        self._validator = RequestValidator(auth_token)

    @classmethod
    def mock(cls) -> "TwilioCalls":
        """Signs with a key made up when the process starts, so the real Twilio can never reach it.

        The call simulator and the tests sign their requests with `signing_key`.
        """
        return cls("AC" + "0" * 32, secrets.token_hex(16), name="mock")

    @property
    def signing_key(self) -> str:
        if self.name != "mock":
            raise RuntimeError("Only the mock reveals its signing key")
        return self._token

    def is_signed(self, url: str, params: Mapping[str, str], signature: str) -> bool:
        return bool(signature) and bool(self._validator.validate(url, dict(params), signature))

    def is_ours(self, account_id: str) -> bool:
        # Another account's signature would need its token, but check anyway.
        return secrets.compare_digest(account_id, self._account_sid)

    def connect(self, *, greeting: str, language: str, relay_url: str, action_url: str) -> str:
        """ConversationRelay turns speech into text for us, and our text back into speech."""
        response = VoiceResponse()
        connect = response.connect(action=action_url)
        connect.conversation_relay(
            url=relay_url,
            welcome_greeting=greeting,
            language=language,
            interruptible="any",
            welcome_greeting_interruptible="any",
            # Without this, a dropped connection ends the call.
            application_reconnect="true",
        )
        return str(response)

    def hang_up(self) -> str:
        response = VoiceResponse()
        response.hangup()
        return str(response)

    def take_message(self, *, prompt: str, language: str, action_url: str) -> str:
        response = VoiceResponse()
        # actionOnEmptyResult: the address is told even when the caller says nothing.
        gather = response.gather(
            input="speech",
            action=action_url,
            language=language,
            speech_timeout="auto",
            timeout=8,
            action_on_empty_result=True,
        )
        gather.say(prompt, language=language)
        return str(response)

    def transfer(self, *, number: str, action_url: str, ring_seconds: int) -> str:
        # Without callerId, the owner's phone shows the caller's own number.
        response = VoiceResponse()
        response.dial(number, action=action_url, timeout=ring_seconds)
        return str(response)

    def say_and_hang_up(self, text: str, *, language: str) -> str:
        response = VoiceResponse()
        response.say(text, language=language)
        response.hangup()
        return str(response)
