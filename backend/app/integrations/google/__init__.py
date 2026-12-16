"""Google Calendar, through its web API (no SDK): https://developers.google.com/calendar/api

Asks for two scopes: reading the list of calendars, and reading and writing events. Both are
"sensitive", which needs Google's ordinary app verification, not a security assessment.
"""

from datetime import UTC, date, datetime, tzinfo
from typing import Any
from urllib.parse import quote

import httpx

from app.integrations.oauth import Tokens, authorize_url, call, post_form
from app.integrations.ports import (
    CalendarError,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    EventDraft,
)

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address, not a secret
REVOKE = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/calendar/v3/"
SCOPES = (
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly "
    "https://www.googleapis.com/auth/calendar.events"
)
PAGES = 10


def sign_in_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return authorize_url(
        AUTHORIZE,
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",  # so a refresh token comes back every time
            "include_granted_scopes": "false",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )


class GoogleCalendar:
    provider: CalendarProvider = "google"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        stored: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(timeout=20.0, transport=transport, follow_redirects=False)
        self._tokens = Tokens(
            token_url=TOKEN_URL,
            client_id=client_id,
            client_secret=client_secret,
            stored=stored,
            client=self._client,
        )

    @classmethod
    async def sign_in(
        cls,
        client_id: str,
        client_secret: str,
        code: str,
        verifier: str,
        redirect_uri: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> "GoogleCalendar":
        async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
            answer = await post_form(
                client,
                TOKEN_URL,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
        if not answer.get("refresh_token"):
            raise CalendarError("unexpected")
        granted = set(str(answer.get("scope", "")).split())
        if not set(SCOPES.split()) <= granted:
            raise CalendarError("signed_out")  # the owner unticked calendar access
        made = cls(
            client_id,
            client_secret,
            {
                "refresh_token": answer["refresh_token"],
                "access_token": answer["access_token"],
                "expires_at": datetime.now(UTC).timestamp() + float(answer.get("expires_in", 0)),
            },
            transport=transport,
        )
        primary = [c for c in await made._list() if c.get("primary")]
        made._tokens.account = str(primary[0]["id"]) if primary else ""
        return made

    @property
    def account(self) -> str:
        return self._tokens.account

    def credentials(self) -> dict[str, Any]:
        return self._tokens.stored()

    async def calendars(self) -> list[CalendarInfo]:
        return [
            CalendarInfo(
                str(c["id"]),
                str(c.get("summaryOverride") or c.get("summary") or "Calendar")[:200],
                c.get("accessRole") in ("owner", "writer"),
            )
            for c in await self._list()
            if c.get("id")
        ]

    async def events(
        self, calendar_id: str, start: datetime, end: datetime, zone: tzinfo
    ) -> list[CalendarEvent]:
        params = {
            "timeMin": start.astimezone(UTC).isoformat(),
            "timeMax": end.astimezone(UTC).isoformat(),
            "singleEvents": "true",
            "maxResults": "2500",
            "fields": "items(id,etag,status,start,end,transparency),nextPageToken",
        }
        found: list[CalendarEvent] = []
        for _ in range(PAGES):
            answer = await self._json("GET", self._events(calendar_id), params=params)
            found += [e for e in map(lambda i: _event(i, zone), answer.get("items", [])) if e]
            if not answer.get("nextPageToken"):
                break
            params["pageToken"] = str(answer["nextPageToken"])
        return found

    async def get(self, calendar_id: str, event_id: str, zone: tzinfo) -> CalendarEvent | None:
        try:
            item = await self._json("GET", self._events(calendar_id, event_id))
        except CalendarError as error:
            if error.failure == "gone":
                return None
            raise
        return _event(item, zone)  # deleted events stay readable, marked cancelled

    async def create(self, calendar_id: str, draft: EventDraft) -> CalendarEvent:
        body = _body(draft) | {"id": event_id(draft)}
        try:
            item = await self._json("POST", self._events(calendar_id), json=body)
        except CalendarError as error:
            if error.failure != "conflict":
                raise
            # 409: made by an earlier attempt, or deleted (the id stays taken). Write it again.
            return await self.update(calendar_id, event_id(draft), draft, None)
        return _written(item, draft)

    async def update(
        self, calendar_id: str, event_id: str, draft: EventDraft, etag: str | None
    ) -> CalendarEvent:
        item = await self._json(
            "PUT",
            self._events(calendar_id, event_id),
            json=_body(draft),
            headers={"If-Match": etag} if etag else None,
        )
        return _written(item, draft)

    async def delete(self, calendar_id: str, event_id: str) -> None:
        try:
            await call(
                self._client,
                self._tokens,
                "DELETE",
                self._events(calendar_id, event_id),
                allowed_prefix=API,
            )
        except CalendarError as error:
            if error.failure != "gone":
                raise

    async def revoke(self) -> None:
        """Best effort, when the owner disconnects."""
        try:
            await self._client.post(REVOKE, data={"token": self._tokens.stored()["refresh_token"]})
        except httpx.HTTPError:
            pass

    async def close(self) -> None:
        await self._client.aclose()

    async def _list(self) -> list[dict[str, Any]]:
        answer = await self._json(
            "GET", API + "users/me/calendarList", params={"maxResults": "250"}
        )
        return list(answer.get("items", []))

    def _events(self, calendar_id: str, event_id: str | None = None) -> str:
        url = API + f"calendars/{quote(calendar_id, safe='')}/events"
        return url + f"/{quote(event_id, safe='')}" if event_id else url

    async def _json(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        response = await call(
            self._client, self._tokens, method, url, allowed_prefix=API, **options
        )
        try:
            answer: dict[str, Any] = response.json()
        except ValueError as error:
            raise CalendarError("unexpected") from error
        return answer


def event_id(draft: EventDraft) -> str:
    """Google lets the app choose ids from a-v and 0-9; the appointment's id fits."""
    return "vea" + draft.key.hex


def _body(draft: EventDraft) -> dict[str, Any]:
    return {
        "summary": draft.title,
        "description": draft.description,
        "start": {"dateTime": draft.starts_at.astimezone(UTC).isoformat()},
        "end": {"dateTime": draft.ends_at.astimezone(UTC).isoformat()},
        "status": "tentative" if draft.tentative else "confirmed",
        "transparency": "opaque",
    }


def _written(item: dict[str, Any], draft: EventDraft) -> CalendarEvent:
    return CalendarEvent(
        str(item.get("id") or event_id(draft)),
        draft.starts_at,
        draft.ends_at,
        True,
        item.get("etag"),
    )


def _event(item: dict[str, Any], zone: tzinfo) -> CalendarEvent | None:
    if item.get("status") == "cancelled" or not item.get("id"):
        return None
    try:
        starts, ends = _when(item["start"], zone), _when(item["end"], zone)
    except (KeyError, ValueError, TypeError):
        return None
    busy = item.get("transparency") != "transparent"
    return CalendarEvent(str(item["id"]), starts, max(starts, ends), busy, item.get("etag"))


def _when(value: dict[str, Any], zone: tzinfo) -> datetime:
    if "dateTime" in value:
        moment = datetime.fromisoformat(str(value["dateTime"]))
        return moment if moment.tzinfo else moment.replace(tzinfo=zone)
    day = date.fromisoformat(str(value["date"]))
    return datetime.combine(day, datetime.min.time(), zone)
