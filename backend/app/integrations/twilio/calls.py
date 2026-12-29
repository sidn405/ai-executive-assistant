"""Twilio Programmable Voice. The only module that imports Twilio's SDK."""

import asyncio
import random
import re
import secrets
from collections.abc import Mapping
from typing import Any

from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse

from app.integrations.ports import (
    AvailableNumber,
    CallRefused,
    NumberRefused,
    NumberUnavailable,
    Voice,
)
from app.integrations.twilio.voices import twilio_voice

RING_SECONDS = 25  # short of most voicemail that never answers; long enough to reach a phone
MOST_SECONDS = 600  # an outbound call ends by itself, whatever happens
MACHINE_SECONDS = 20  # to hear out a voicemail greeting
OFFERED = 8  # numbers shown for an area code
# Twilio's errors for a number that is taken, isn't valid, or isn't to be had.
# https://www.twilio.com/docs/iam/test-credentials
UNAVAILABLE = {21421, 21422, 21452}


PRETEND = re.compile(r"\+1\d{3}55501\d{2}$")


class TwilioCalls:
    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        *,
        name: str = "twilio",
        api_key: tuple[str, str] | None = None,
    ) -> None:
        self.name = name
        self._account_sid = account_sid
        self._token = auth_token
        self._validator = RequestValidator(auth_token)
        # Managing numbers uses a restricted API key when there is one; signatures always need
        # the auth token.
        self._api_key = api_key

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

    def connect(
        self,
        *,
        greeting: str,
        language: str,
        voice: Voice,
        relay_url: str,
        action_url: str,
        keypad: bool = False,
        line: str | None = None,
    ) -> str:
        """ConversationRelay turns speech into text for us, and our text back into speech."""
        response = VoiceResponse()
        connect = response.connect(action=action_url)
        chosen = twilio_voice(language, voice)
        relay = connect.conversation_relay(
            tts_provider=chosen[0] if chosen else None,
            voice=chosen[1] if chosen else None,
            url=relay_url,
            welcome_greeting=greeting,
            language=language,
            interruptible="any",
            welcome_greeting_interruptible="any",
            # Without this, a dropped connection ends the call.
            application_reconnect="true",
            dtmf_detection="true" if keypad else None,
        )
        if line:
            relay.parameter(name="line", value=line)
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

    def ask_digits(self, *, prompt: str, language: str, action_url: str) -> str:
        response = VoiceResponse()
        gather = response.gather(
            input="dtmf",
            action=action_url,
            finish_on_key="#",
            timeout=10,
            action_on_empty_result=True,
        )
        gather.say(prompt, language=language)
        return str(response)

    def transfer(
        self, *, number: str, action_url: str, ring_seconds: int, shown: str | None = None
    ) -> str:
        # Without callerId, the owner's phone shows the caller's own number.
        response = VoiceResponse()
        response.dial(number, action=action_url, timeout=ring_seconds, caller_id=shown)
        return str(response)

    async def place_call(self, *, to: str, line: str, answer_url: str, status_url: str) -> str:
        if self.name == "mock":
            return "CA-MOCK"  # labelled: nobody was rung
        try:
            return await asyncio.to_thread(self._place, to, line, answer_url, status_url)
        except TwilioRestException as error:
            if 400 <= error.status < 500:
                raise CallRefused from error
            raise  # it may have been placed all the same

    def _place(self, to: str, line: str, answer_url: str, status_url: str) -> str:
        call = self._client().calls.create(
            to=to,
            from_=line,
            url=answer_url,
            status_callback=status_url,
            timeout=RING_SECONDS,
            time_limit=MOST_SECONDS,
            # So a voicemail hears one short message, after its greeting, and no private matter.
            machine_detection="DetectMessageEnd",
            machine_detection_timeout=MACHINE_SECONDS,
        )
        return str(call.sid)

    async def point_number(
        self, e164: str, *, voice_url: str, fallback_url: str | None, keep_fallback: bool = False
    ) -> str:
        if self.name == "mock":
            return "PN-MOCK-" + e164.removeprefix("+")  # labelled: nothing was changed at Twilio
        changes = {"voice_url": voice_url, "voice_method": "POST"}
        if not keep_fallback:
            changes |= {"voice_fallback_url": fallback_url or "", "voice_fallback_method": "POST"}
        return await asyncio.to_thread(self._point, e164, changes)

    def _point(self, e164: str, changes: dict[str, Any]) -> str:
        client = self._client()
        found = client.incoming_phone_numbers.list(phone_number=e164, limit=2)
        if len(found) != 1:
            raise LookupError("The Twilio account has no such number")
        number = found[0].update(**changes)
        return str(number.sid)

    async def available_numbers(
        self, *, area_code: str | None = None, exact: str | None = None
    ) -> list[AvailableNumber]:
        if self.name == "mock":  # numbers kept for fiction, so nobody has them
            if exact:
                return [AvailableNumber(exact, "Pretend number")] if PRETEND.match(exact) else []
            return [
                AvailableNumber(f"+1{area_code}55501{n:02}", "Pretend number")
                for n in sorted(random.sample(range(100), OFFERED))
            ]
        return await asyncio.to_thread(self._available, area_code, exact)

    def _client(self) -> Client:
        username, password = self._api_key or (self._account_sid, self._token)
        return Client(username, password, self._account_sid)

    def _available(self, area_code: str | None, exact: str | None) -> list[AvailableNumber]:
        found = (
            self._client()
            .available_phone_numbers("US")
            .local.list(
                **(
                    {"contains": exact.removeprefix("+1")}
                    if exact
                    else {"area_code": int(area_code or 0)}
                ),
                voice_enabled=True,
                exclude_all_address_required=True,
                beta=False,
                limit=OFFERED,
            )
        )
        return [
            AvailableNumber(
                n.phone_number, ", ".join(p for p in (n.locality, n.region) if p) or None
            )
            for n in found
            if exact in (None, n.phone_number)
        ]

    async def buy_number(
        self, e164: str, *, reference: str, voice_url: str, fallback_url: str | None
    ) -> str:
        if self.name == "mock":
            return "PN-MOCK-" + e164.removeprefix("+")  # labelled: nothing was bought
        return await asyncio.to_thread(self._buy, e164, reference, voice_url, fallback_url)

    def _bought(self, client: Client, e164: str, reference: str) -> Any:
        """Our number, if it was bought with this reference. The name is compared here, so one the
        operator bought by hand is never taken for it."""
        for number in client.incoming_phone_numbers.list(phone_number=e164, limit=2):
            if number.phone_number == e164 and number.friendly_name == reference:
                return number
        return None

    def _buy(self, e164: str, reference: str, voice_url: str, fallback_url: str | None) -> str:
        client = self._client()
        # An earlier try may have bought it without our hearing back.
        number = self._bought(client, e164, reference)
        if number is None:
            try:
                number = client.incoming_phone_numbers.create(
                    phone_number=e164,
                    friendly_name=reference,
                    voice_url=voice_url,
                    voice_method="POST",
                    **(
                        {"voice_fallback_url": fallback_url, "voice_fallback_method": "POST"}
                        if fallback_url
                        else {}
                    ),
                )
            except TwilioRestException as error:
                if error.code in UNAVAILABLE:
                    raise NumberUnavailable from error
                if 400 <= error.status < 500 and error.status != 429:
                    raise NumberRefused(str(error.code or error.status)) from error
                raise  # it may have been bought all the same
        return str(number.sid)

    async def give_up_number(self, e164: str, *, reference: str) -> bool:
        if self.name == "mock":
            return True
        return await asyncio.to_thread(self._give_up, e164, reference)

    def _give_up(self, e164: str, reference: str) -> bool:
        number = self._bought(self._client(), e164, reference)
        if number is None:
            return False
        if not number.delete():
            raise RuntimeError("Twilio kept the number")
        return True

    def say_and_hang_up(self, text: str, *, language: str) -> str:
        response = VoiceResponse()
        response.say(text, language=language)
        response.hangup()
        return str(response)
