"""Which calendar providers this deployment can use, and a client for a stored connection."""

from dataclasses import dataclass
from typing import Any

import httpx

from app.auth.sealed import Sealer, decode_key
from app.config import Settings
from app.integrations import google as google_api
from app.integrations import microsoft as microsoft_api
from app.integrations.apple import AppleCalendar
from app.integrations.google import GoogleCalendar
from app.integrations.microsoft import OutlookCalendar
from app.integrations.mock.calendar import MockCalendar
from app.integrations.ports import CalendarClient, CalendarError, CalendarProvider


@dataclass(frozen=True)
class App:
    client_id: str
    client_secret: str


@dataclass(frozen=True)
class CalendarProviders:
    sealer: Sealer | None  # None: no key set, so nothing can be connected
    google: App | None = None
    microsoft: App | None = None
    mock: bool = False
    transport: httpx.AsyncBaseTransport | None = None  # tests only

    @classmethod
    def from_settings(cls, settings: Settings) -> "CalendarProviders":
        key = settings.calendar_credentials_key
        return cls(
            sealer=Sealer(decode_key(key.get_secret_value())) if key else None,
            google=App(settings.google_client_id, settings.google_client_secret.get_secret_value())
            if settings.google_client_id and settings.google_client_secret
            else None,
            microsoft=App(
                settings.microsoft_client_id, settings.microsoft_client_secret.get_secret_value()
            )
            if settings.microsoft_client_id and settings.microsoft_client_secret
            else None,
            mock=settings.calendar_mock and settings.app_env != "production",
        )

    def available(self) -> dict[CalendarProvider, bool]:
        ready = self.sealer is not None
        return {
            "apple": ready,
            "google": ready and self.google is not None,
            "microsoft": ready and self.microsoft is not None,
            "mock": ready and self.mock,
        }

    def client(self, provider: str, stored: dict[str, Any]) -> CalendarClient:
        if provider == "apple":
            return AppleCalendar(
                stored["username"],
                stored["password"],
                home=stored.get("home"),
                transport=self.transport,
            )
        if provider == "google" and self.google:
            return GoogleCalendar(
                self.google.client_id, self.google.client_secret, stored, transport=self.transport
            )
        if provider == "microsoft" and self.microsoft:
            return OutlookCalendar(
                self.microsoft.client_id,
                self.microsoft.client_secret,
                stored,
                transport=self.transport,
            )
        if provider == "mock" and self.mock:
            return MockCalendar.from_stored(stored)
        raise CalendarError("signed_out")  # that provider was switched off here since

    def sign_in_url(self, provider: str, redirect_uri: str, state: str, challenge: str) -> str:
        if provider == "google" and self.google:
            return google_api.sign_in_url(self.google.client_id, redirect_uri, state, challenge)
        if provider == "microsoft" and self.microsoft:
            return microsoft_api.sign_in_url(
                self.microsoft.client_id, redirect_uri, state, challenge
            )
        raise CalendarError("unexpected")

    async def finish_sign_in(
        self, provider: str, code: str, verifier: str, redirect_uri: str
    ) -> GoogleCalendar | OutlookCalendar:
        if provider == "google" and self.google:
            return await GoogleCalendar.sign_in(
                self.google.client_id,
                self.google.client_secret,
                code,
                verifier,
                redirect_uri,
                transport=self.transport,
            )
        if provider == "microsoft" and self.microsoft:
            return await OutlookCalendar.sign_in(
                self.microsoft.client_id,
                self.microsoft.client_secret,
                code,
                verifier,
                redirect_uri,
                transport=self.transport,
            )
        raise CalendarError("unexpected")
