"""Stand-ins for iCloud's CalDAV server, Google Calendar and Microsoft Graph, for tests only.

They keep events in memory and answer the requests the adapters send, closely enough to test
signing in, writing, and the owner moving or deleting events on their side.
"""

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import httpx
from icalendar import Calendar, Event

APPLE_ID = "owner@example.com"
APP_PASSWORD = "abcd-efgh-ijkl-mnop"
HOME = "https://p01-caldav.icloud.com:443/123/calendars/"


def ics(
    starts: date | datetime, ends: date | datetime, *, uid: str | None = None, **props: str
) -> bytes:
    calendar = Calendar()
    calendar.add("prodid", "-//Example//EN")
    calendar.add("version", "2.0")
    event = Event()
    event.add("uid", uid or str(uuid4()))
    event.add("dtstart", starts)
    event.add("dtend", ends)
    for name, value in props.items():
        event.add(name, value)
    calendar.add_component(event)
    return bytes(calendar.to_ical())


@dataclass
class Stored:
    data: bytes
    etag: str = field(default_factory=lambda: f'"{uuid4().hex}"')


class FakeICloud:
    def __init__(self) -> None:
        self.password = APP_PASSWORD
        self.calendars: dict[str, dict[str, Any]] = {
            "home": {"name": "Home", "write": True, "events": {}},
            "work": {"name": "Work", "write": True, "events": {}},
            "holidays": {"name": "US Holidays", "write": False, "events": {}},
            "reminders": {"name": "Reminders", "write": True, "events": {}, "todo": True},
        }
        self.requests: list[tuple[str, str]] = []

    def url(self, calendar: str, name: str | None = None) -> str:
        return HOME + f"{calendar}/" + (name or "")

    def events(self, calendar: str) -> dict[str, Stored]:
        return self.calendars[calendar]["events"]  # type: ignore[no-any-return]

    def put(self, calendar: str, name: str, data: bytes) -> None:
        self.events(calendar)[name] = Stored(data)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, str(request.url)))
        expected = "Basic " + base64.b64encode(f"{APPLE_ID}:{self.password}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401)
        path = request.url.path
        if request.method == "PROPFIND" and path == "/":
            return _xml(
                "<d:response><d:href>/</d:href><d:propstat><d:prop><d:current-user-principal>"
                "<d:href>/123/principal/</d:href></d:current-user-principal></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )
        if request.method == "PROPFIND" and path == "/123/principal/":
            return _xml(
                "<d:response><d:href>/123/principal/</d:href><d:propstat><d:prop>"
                f"<c:calendar-home-set><d:href>{HOME}</d:href></c:calendar-home-set></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )
        if request.method == "PROPFIND" and path == "/123/calendars/":
            parts = [
                "<d:response><d:href>/123/calendars/</d:href><d:propstat><d:prop>"
                "<d:resourcetype><d:collection/></d:resourcetype></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            ]
            for key, calendar in self.calendars.items():
                component = "VTODO" if calendar.get("todo") else "VEVENT"
                privilege = "<d:write/>" if calendar["write"] else "<d:read/>"
                parts.append(
                    f"<d:response><d:href>/123/calendars/{key}/</d:href><d:propstat><d:prop>"
                    f"<d:displayname>{calendar['name']}</d:displayname>"
                    "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                    "<c:supported-calendar-component-set>"
                    f'<c:comp name="{component}"/></c:supported-calendar-component-set>'
                    "<d:current-user-privilege-set><d:privilege><d:read/></d:privilege>"
                    f"<d:privilege>{privilege}</d:privilege></d:current-user-privilege-set>"
                    "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                )
            return _xml("".join(parts))
        match = re.fullmatch(r"/123/calendars/(\w+)/([^/]*)", path)
        if not match or match[1] not in self.calendars:
            return httpx.Response(404)
        key, name = match[1], match[2]
        events = self.events(key)
        if request.method == "REPORT":
            parts = [
                f"<d:response><d:href>/123/calendars/{key}/{n}</d:href><d:propstat><d:prop>"
                f"<d:getetag>{s.etag}</d:getetag>"
                f"<c:calendar-data>{_escape(s.data.decode())}</c:calendar-data></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                for n, s in events.items()
            ]
            return _xml("".join(parts))
        found = events.get(name)
        if request.method == "GET":
            if found is None:
                return httpx.Response(404)
            return httpx.Response(200, content=found.data, headers={"ETag": found.etag})
        if request.method == "PUT":
            if not self.calendars[key]["write"]:
                return httpx.Response(403)
            if request.headers.get("if-none-match") == "*" and found is not None:
                return httpx.Response(412)
            if_match = request.headers.get("if-match")
            if if_match and (found is None or found.etag != if_match):
                return httpx.Response(412)
            events[name] = Stored(request.content)
            return httpx.Response(
                201 if found is None else 204, headers={"ETag": events[name].etag}
            )
        if request.method == "DELETE":
            return httpx.Response(404 if events.pop(name, None) is None else 204)
        return httpx.Response(405)


def _xml(body: str) -> httpx.Response:
    text = (
        '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" '
        f'xmlns:c="urn:ietf:params:xml:ns:caldav">{body}</d:multistatus>'
    )
    return httpx.Response(207, content=text.encode())


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class FakeOAuth:
    """The parts Google's and Microsoft's sign-in share: codes tied to a PKCE challenge."""

    def __init__(self, scope: str) -> None:
        self.scope = scope
        self.codes: dict[str, str] = {}  # code -> challenge
        self.access: set[str] = set()
        self.refreshes = 0
        self.revoked = False
        self.refresh_token = "refresh-" + uuid4().hex

    def approve(self, sign_in_url: str) -> str:
        """The owner signs in and agrees: returns the code sent back to the app."""
        query = parse_qs(urlsplit(sign_in_url).query)
        code = "code-" + uuid4().hex
        self.codes[code] = query["code_challenge"][0]
        return code

    def token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form.get("grant_type") == "authorization_code":
            challenge = self.codes.pop(form.get("code", ""), None)
            verifier = form.get("code_verifier", "")
            made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            if challenge is None or made.rstrip(b"=").decode() != challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
        elif form.get("grant_type") == "refresh_token":
            if self.revoked or form.get("refresh_token") != self.refresh_token:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.refreshes += 1
        else:
            return httpx.Response(400)
        access = "access-" + uuid4().hex
        self.access.add(access)
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "expires_in": 3600,
                "refresh_token": self.refresh_token,
                "scope": self.scope,
                "token_type": "Bearer",
            },
        )

    def signed_in(self, request: httpx.Request) -> bool:
        return request.headers.get("authorization", "").removeprefix("Bearer ") in self.access


class FakeGoogle(FakeOAuth):
    def __init__(self) -> None:
        super().__init__(
            "https://www.googleapis.com/auth/calendar.calendarlist.readonly "
            "https://www.googleapis.com/auth/calendar.events"
        )
        self.calendars: dict[str, dict[str, Any]] = {
            "owner@gmail.example": {"summary": "Owner", "accessRole": "owner", "primary": True},
            "family#group@group.calendar.google.com": {"summary": "Family", "accessRole": "reader"},
        }
        self.events: dict[str, dict[str, dict[str, Any]]] = {c: {} for c in self.calendars}

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            if request.url.path == "/revoke":
                self.revoked = True
                return httpx.Response(200)
            return self.token(request)
        if not self.signed_in(request):
            return httpx.Response(401)
        path = unquote(request.url.raw_path.decode().split("?")[0])
        if path == "/calendar/v3/users/me/calendarList":
            return httpx.Response(
                200, json={"items": [{"id": k, **v} for k, v in self.calendars.items()]}
            )
        raw = request.url.raw_path.decode().split("?")[0]
        match = re.fullmatch(r"/calendar/v3/calendars/([^/]+)/events(?:/([^/]+))?", raw)
        if not match or unquote(match[1]) not in self.events:
            return httpx.Response(404)
        events = self.events[unquote(match[1])]
        event_id = unquote(match[2]) if match[2] else None
        if request.method == "GET" and event_id is None:
            return httpx.Response(200, json={"items": list(events.values())})
        if request.method == "POST":
            body = json.loads(request.content)
            if body["id"] in events:
                return httpx.Response(409)
            events[body["id"]] = body | {"etag": f'"{uuid4().hex}"'}
            return httpx.Response(200, json=events[body["id"]])
        found = events.get(event_id or "")
        if found is None:
            return httpx.Response(404)
        if request.method == "GET":
            return httpx.Response(200, json=found)
        if request.method == "PUT":
            if_match = request.headers.get("if-match")
            if if_match and if_match != found["etag"]:
                return httpx.Response(412)
            events[found["id"]] = json.loads(request.content) | {
                "id": found["id"],
                "etag": f'"{uuid4().hex}"',
            }
            return httpx.Response(200, json=events[found["id"]])
        if request.method == "DELETE":
            if found.get("status") == "cancelled":
                return httpx.Response(410)
            found["status"] = "cancelled"  # Google keeps deleted events, marked so
            return httpx.Response(204)
        return httpx.Response(405)


class FakeGraph(FakeOAuth):
    def __init__(self) -> None:
        super().__init__("https://graph.microsoft.com/Calendars.ReadWrite")
        self.calendars = {
            "AAMk-cal/1=": {
                "name": "Calendar",
                "canEdit": True,
                "isDefaultCalendar": True,
                "owner": {"address": "owner@outlook.example"},
            },
        }
        self.events: dict[str, dict[str, Any]] = {}  # id -> event, with "calendar"
        self.transactions: dict[str, str] = {}
        self.next_link: str | None = None  # a further page, wherever a test says it is

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            return self.token(request)
        if not self.signed_in(request):
            return httpx.Response(401)
        raw = request.url.raw_path.decode().split("?")[0]
        if raw == "/v1.0/me/calendars":
            return httpx.Response(
                200, json={"value": [{"id": k, **v} for k, v in self.calendars.items()]}
            )
        match = re.fullmatch(r"/v1.0/me/calendars/([^/]+)/(calendarView|events)", raw)
        if match:
            calendar = unquote(match[1])
            if match[2] == "calendarView":
                listed = [
                    {k: v for k, v in e.items() if k != "calendar"}
                    for e in self.events.values()
                    if e["calendar"] == calendar
                ]
                page: dict[str, Any] = {"value": listed}
                if self.next_link:
                    page["@odata.nextLink"] = self.next_link
                return httpx.Response(200, json=page)
            body = json.loads(request.content)
            known = self.transactions.get(body.get("transactionId", ""))
            if known and known in self.events:
                return httpx.Response(201, json=self.events[known])
            event_id = "AAMk-" + uuid4().hex + "/="
            self.events[event_id] = body | {
                "id": event_id,
                "calendar": calendar,
                "@odata.etag": f'W/"{uuid4().hex}"',
            }
            self.transactions[body.get("transactionId", "")] = event_id
            return httpx.Response(201, json=self.events[event_id])
        match = re.fullmatch(r"/v1.0/me/events/([^/]+)", raw)
        found = self.events.get(unquote(match[1])) if match else None
        if found is None:
            return httpx.Response(404)
        if request.method == "GET":
            return httpx.Response(200, json=found)
        if request.method == "PATCH":
            if_match = request.headers.get("if-match")
            if if_match and if_match != found["@odata.etag"]:
                return httpx.Response(412)
            found.update(json.loads(request.content))
            found["@odata.etag"] = f'W/"{uuid4().hex}"'
            return httpx.Response(200, json=found)
        if request.method == "DELETE":
            del self.events[found["id"]]
            return httpx.Response(204)
        return httpx.Response(405)

    def move(self, event_id: str, starts: datetime, ends: datetime) -> None:
        self.events[event_id]["start"] = {"dateTime": _graph(starts), "timeZone": "UTC"}
        self.events[event_id]["end"] = {"dateTime": _graph(ends), "timeZone": "UTC"}
        self.events[event_id]["@odata.etag"] = f'W/"{uuid4().hex}"'


def _graph(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.0000000")


class Network:
    """Routes each request to the fake that owns its host. Anything else is refused."""

    def __init__(self) -> None:
        self.icloud, self.google, self.graph = FakeICloud(), FakeGoogle(), FakeGraph()
        self.hosts: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.hosts.append(host)
        if host.endswith("icloud.com"):
            return self.icloud.handle(request)
        if host in ("oauth2.googleapis.com", "www.googleapis.com"):
            return self.google.handle(request)
        if host in ("login.microsoftonline.com", "graph.microsoft.com"):
            return self.graph.handle(request)
        raise AssertionError(f"unexpected host {host}")

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)
