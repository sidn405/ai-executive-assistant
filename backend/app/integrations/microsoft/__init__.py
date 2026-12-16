"""Outlook calendars (Microsoft 365 and Outlook.com), through Microsoft Graph's web API (no SDK):
https://learn.microsoft.com/graph/api/resources/calendar

Asks only for Calendars.ReadWrite, plus offline_access so the connection lasts.
"""

from datetime import UTC, datetime, tzinfo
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

LOGIN = "https://login.microsoftonline.com/common/oauth2/v2.0/"
API = "https://graph.microsoft.com/v1.0/"
SCOPES = "offline_access https://graph.microsoft.com/Calendars.ReadWrite"
FIELDS = "id,start,end,showAs,isCancelled,isAllDay"
FREE = {"free", "workingElsewhere", "unknown"}
PAGES = 10


def sign_in_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return authorize_url(
        LOGIN + "authorize",
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        },
    )


class OutlookCalendar:
    provider: CalendarProvider = "microsoft"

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
            token_url=LOGIN + "token",
            client_id=client_id,
            client_secret=client_secret,
            stored=stored,
            client=self._client,
            scope=SCOPES,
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
    ) -> "OutlookCalendar":
        async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
            answer = await post_form(
                client,
                LOGIN + "token",
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": SCOPES,
                },
            )
        if not answer.get("refresh_token"):
            raise CalendarError("unexpected")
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
        found = await made._list()
        default = [c for c in found if c.get("isDefaultCalendar")] or found
        owner = (default[0].get("owner") or {}) if default else {}
        made._tokens.account = str(owner.get("address") or "")
        return made

    @property
    def account(self) -> str:
        return self._tokens.account

    def credentials(self) -> dict[str, Any]:
        return self._tokens.stored()

    async def calendars(self) -> list[CalendarInfo]:
        return [
            CalendarInfo(
                str(c["id"]), str(c.get("name") or "Calendar")[:200], bool(c.get("canEdit"))
            )
            for c in await self._list()
            if c.get("id")
        ]

    async def events(
        self, calendar_id: str, start: datetime, end: datetime, zone: tzinfo
    ) -> list[CalendarEvent]:
        url: str | None = API + f"me/calendars/{quote(calendar_id, safe='')}/calendarView"
        params: dict[str, str] | None = {
            "startDateTime": start.astimezone(UTC).isoformat(),
            "endDateTime": end.astimezone(UTC).isoformat(),
            "$select": FIELDS,
            "$top": "500",
        }
        found: list[CalendarEvent] = []
        for _ in range(PAGES):
            if url is None:
                break
            answer = await self._json("GET", url, params=params)
            found += [e for e in (_event(i, zone) for i in answer.get("value", [])) if e]
            url, params = answer.get("@odata.nextLink"), None  # the link carries its own query
        return found

    async def get(self, calendar_id: str, event_id: str, zone: tzinfo) -> CalendarEvent | None:
        try:
            item = await self._json("GET", self._event(event_id), params={"$select": FIELDS})
        except CalendarError as error:
            if error.failure == "gone":
                return None
            raise
        return _event(item, zone)

    async def create(self, calendar_id: str, draft: EventDraft) -> CalendarEvent:
        # transactionId makes Outlook return the first event if this is sent twice.
        body = _body(draft) | {"transactionId": str(draft.key)}
        item = await self._json(
            "POST", API + f"me/calendars/{quote(calendar_id, safe='')}/events", json=body
        )
        return _written(item, draft)

    async def update(
        self, calendar_id: str, event_id: str, draft: EventDraft, etag: str | None
    ) -> CalendarEvent:
        item = await self._json(
            "PATCH",
            self._event(event_id),
            json=_body(draft),
            headers={"If-Match": etag} if etag else None,
        )
        return _written(item, draft)

    async def delete(self, calendar_id: str, event_id: str) -> None:
        try:
            await call(
                self._client, self._tokens, "DELETE", self._event(event_id), allowed_prefix=API
            )
        except CalendarError as error:
            if error.failure != "gone":
                raise

    async def close(self) -> None:
        await self._client.aclose()

    async def _list(self) -> list[dict[str, Any]]:
        answer = await self._json(
            "GET",
            API + "me/calendars",
            params={"$select": "id,name,canEdit,owner,isDefaultCalendar", "$top": "100"},
        )
        return list(answer.get("value", []))

    def _event(self, event_id: str) -> str:
        return API + f"me/events/{quote(event_id, safe='')}"

    async def _json(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        headers = options.pop("headers", None) or {}
        response = await call(
            self._client,
            self._tokens,
            method,
            url,
            allowed_prefix=API,
            headers=headers | {"Prefer": 'outlook.timezone="UTC"'},
            **options,
        )
        try:
            answer: dict[str, Any] = response.json()
        except ValueError as error:
            raise CalendarError("unexpected") from error
        return answer


def _body(draft: EventDraft) -> dict[str, Any]:
    return {
        "subject": draft.title,
        "body": {"contentType": "text", "content": draft.description},
        "start": {"dateTime": _naive_utc(draft.starts_at), "timeZone": "UTC"},
        "end": {"dateTime": _naive_utc(draft.ends_at), "timeZone": "UTC"},
        "showAs": "tentative" if draft.tentative else "busy",
    }


def _written(item: dict[str, Any], draft: EventDraft) -> CalendarEvent:
    if not item.get("id"):
        raise CalendarError("unexpected")
    return CalendarEvent(
        str(item["id"]), draft.starts_at, draft.ends_at, True, item.get("@odata.etag")
    )


def _event(item: dict[str, Any], zone: tzinfo) -> CalendarEvent | None:
    if item.get("isCancelled") or not item.get("id"):
        return None
    try:
        starts, ends = _when(item["start"]), _when(item["end"])
    except (KeyError, ValueError, TypeError):
        return None
    if item.get("isAllDay"):  # whole days where the owner is, whatever zone Outlook reports
        starts = datetime.combine(starts.date(), datetime.min.time(), zone)
        ends = datetime.combine(ends.date(), datetime.min.time(), zone)
    busy = item.get("showAs") not in FREE
    return CalendarEvent(str(item["id"]), starts, max(starts, ends), busy, item.get("@odata.etag"))


def _when(value: dict[str, Any]) -> datetime:
    """Outlook gives seven decimal places and the zone separately; times are asked for in UTC."""
    text = str(value["dateTime"])[:26]
    moment = datetime.fromisoformat(text)
    if str(value.get("timeZone", "UTC")) != "UTC":
        raise ValueError("unexpected zone")
    return moment.replace(tzinfo=UTC)


def _naive_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
