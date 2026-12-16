"""Apple iCloud calendars, through CalDAV (RFC 4791) with the app's own web client.

The owner makes an app-specific password in their Apple account; it works only for iCloud data
such as calendars, and they can revoke it there. Requests go only to iCloud's own https hosts,
so the password can never be sent anywhere else, whatever a server answers.
"""

import posixpath
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, tzinfo
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.integrations import ical
from app.integrations.ports import (
    CalendarError,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    EventDraft,
)

START = "https://caldav.icloud.com/"
MAX_BYTES = 5_000_000
DAV, CALDAV = "DAV:", "urn:ietf:params:xml:ns:caldav"
NS = {"d": DAV, "c": CALDAV}
WRITE = {"write", "write-content", "all"}

PRINCIPAL = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>"""
HOME = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><c:calendar-home-set/></d:prop></d:propfind>"""
LIST = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>
<d:displayname/><d:resourcetype/><c:supported-calendar-component-set/>
<d:current-user-privilege-set/></d:prop></d:propfind>"""
QUERY = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><d:getetag/><c:calendar-data/></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
<c:time-range start="{start}" end="{end}"/></c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return (
        parts.scheme == "https"
        and parts.username is None
        and (host == "icloud.com" or host.endswith(".icloud.com"))
    )


class AppleCalendar:
    provider: CalendarProvider = "apple"

    def __init__(
        self,
        username: str,
        password: str,
        *,
        home: str | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._username, self._password, self._home = username, password, home
        self._client = httpx.AsyncClient(
            auth=httpx.BasicAuth(username, password),
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers={"User-Agent": "ai-executive-assistant-calendar-sync"},
        )

    def credentials(self) -> dict[str, Any]:
        return {"username": self._username, "password": self._password, "home": self._home}

    async def calendars(self) -> list[CalendarInfo]:
        home = await self._calendar_home()
        tree = await self._xml("PROPFIND", home, LIST, depth="1")
        found = []
        for response in tree.findall("d:response", NS):
            href = urljoin(home, response.findtext("d:href", "", NS))
            prop = _ok_prop(response)
            if prop is None or prop.find("d:resourcetype/c:calendar", NS) is None:
                continue
            components = prop.find("c:supported-calendar-component-set", NS)
            if components is not None and not any(
                c.get("name") == "VEVENT" for c in components.findall("c:comp", NS)
            ):
                continue  # reminders lists and the like
            privileges = prop.find("d:current-user-privilege-set", NS)
            writable = privileges is None or any(
                child.tag.split("}")[-1] in WRITE
                for p in privileges.findall("d:privilege", NS)
                for child in p
            )
            name = (prop.findtext("d:displayname", "", NS) or "").strip() or "Calendar"
            if allowed(href):
                found.append(CalendarInfo(href, name[:200], writable))
        return found

    async def events(
        self, calendar_id: str, start: datetime, end: datetime, zone: tzinfo
    ) -> list[CalendarEvent]:
        body = QUERY.format(start=_utc(start), end=_utc(end))
        tree = await self._xml("REPORT", calendar_id, body, depth="1")
        found = []
        for response in tree.findall("d:response", NS):
            prop = _ok_prop(response)
            data = prop.findtext("c:calendar-data", None, NS) if prop is not None else None
            if prop is None or not data:
                continue
            href = urljoin(calendar_id, response.findtext("d:href", "", NS))
            etag = prop.findtext("d:getetag", None, NS)
            for o in ical.occurrences(data, start, end, zone):
                found.append(CalendarEvent(href, o.starts_at, o.ends_at, o.busy, etag))
        return found

    async def get(self, calendar_id: str, event_id: str, zone: tzinfo) -> CalendarEvent | None:
        try:
            response = await self._send("GET", self._inside(calendar_id, event_id))
        except CalendarError as error:
            if error.failure == "gone":
                return None
            raise
        found = ical.first(response.content, zone)
        if found is None:
            raise CalendarError("unexpected")
        etag = response.headers.get("etag")
        return CalendarEvent(event_id, found.starts_at, found.ends_at, found.busy, etag)

    async def create(self, calendar_id: str, draft: EventDraft) -> CalendarEvent:
        # The name comes from the appointment, so creating it twice finds it there.
        href = calendar_id.rstrip("/") + f"/{draft.key}.ics"
        headers = {"If-None-Match": "*"}
        try:
            response = await self._put(href, draft, headers)
        except CalendarError as error:
            if error.failure != "conflict":
                raise
            response = await self._put(href, draft, {})
        return CalendarEvent(
            href, draft.starts_at, draft.ends_at, True, response.headers.get("etag")
        )

    async def update(
        self, calendar_id: str, event_id: str, draft: EventDraft, etag: str | None
    ) -> CalendarEvent:
        href = self._inside(calendar_id, event_id)
        response = await self._put(href, draft, {"If-Match": etag} if etag else {})
        return CalendarEvent(
            href, draft.starts_at, draft.ends_at, True, response.headers.get("etag")
        )

    async def delete(self, calendar_id: str, event_id: str) -> None:
        try:
            await self._send("DELETE", self._inside(calendar_id, event_id))
        except CalendarError as error:
            if error.failure != "gone":
                raise

    async def close(self) -> None:
        await self._client.aclose()

    async def _calendar_home(self) -> str:
        if self._home:
            return self._home
        tree = await self._xml("PROPFIND", START, PRINCIPAL, depth="0")
        principal = tree.findtext(".//d:current-user-principal/d:href", None, NS)
        if not principal:
            raise CalendarError("unexpected")
        tree = await self._xml("PROPFIND", urljoin(START, principal), HOME, depth="0")
        home = tree.findtext(".//c:calendar-home-set/d:href", None, NS)
        if not home:
            raise CalendarError("unexpected")
        self._home = urljoin(urljoin(START, principal), home)
        if not allowed(self._home):
            raise CalendarError("unexpected")
        return self._home

    def _inside(self, calendar_id: str, event_id: str) -> str:
        """An event of this calendar, and nowhere else."""
        root = calendar_id.rstrip("/") + "/"
        parts = urlsplit(event_id)
        clean = posixpath.normpath(parts.path)
        if not (event_id.startswith(root) and clean.startswith(urlsplit(root).path)):
            raise CalendarError("unexpected")
        return event_id

    async def _put(self, href: str, draft: EventDraft, headers: dict[str, str]) -> httpx.Response:
        body = ical.write(draft, datetime.now(UTC))
        return await self._send(
            "PUT", href, body, headers | {"Content-Type": "text/calendar; charset=utf-8"}
        )

    async def _xml(self, method: str, url: str, body: str, *, depth: str) -> ET.Element:
        response = await self._send(
            method,
            url,
            body.encode(),
            {"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
        )
        if b"<!DOCTYPE" in response.content or b"<!ENTITY" in response.content:
            raise CalendarError("unexpected")
        try:
            return ET.fromstring(response.content)  # noqa: S314 - no DTDs, checked above
        except ET.ParseError as error:
            raise CalendarError("unexpected") from error

    async def _send(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if not allowed(url):
            raise CalendarError("unexpected")
        try:
            response = await self._client.request(method, url, content=body, headers=headers)
        except httpx.HTTPError as error:
            raise CalendarError("unavailable") from error
        if len(response.content) > MAX_BYTES:
            raise CalendarError("unexpected")
        _check(response.status_code)
        return response


def _check(status: int) -> None:
    if status < 300:
        return
    if status == 401:
        raise CalendarError("signed_out")
    if status in (404, 410):
        raise CalendarError("gone")
    if status == 412:
        raise CalendarError("conflict")
    if status == 429 or status >= 500:
        raise CalendarError("unavailable")
    raise CalendarError("unexpected")


def _ok_prop(response: ET.Element) -> ET.Element | None:
    for propstat in response.findall("d:propstat", NS):
        if " 200 " in (propstat.findtext("d:status", "", NS) + " "):
            return propstat.find("d:prop", NS)
    return None


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
