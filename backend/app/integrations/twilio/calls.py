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

    def is_genuine(self, url: str, params: Mapping[str, str], signature: str) -> bool:
        if not signature or not self._validator.validate(url, dict(params), signature):
            return False
        # A signature from another Twilio account would need that account's token, but check anyway.
        return secrets.compare_digest(params.get("AccountSid", ""), self._account_sid)

    def say_and_hang_up(self, text: str, *, language: str) -> str:
        response = VoiceResponse()
        response.say(text, language=language)
        response.hangup()
        return str(response)
