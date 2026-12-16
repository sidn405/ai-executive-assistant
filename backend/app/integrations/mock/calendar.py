"""A development mock of a calendar account. MOCK: nothing reaches Apple, Google or Microsoft.
Refused in production.

Its events travel in its credentials, which the sync seals into the connection after each run,
so they survive a restart and are the same in every process. Kept in one process's memory, a
restart or a second worker would find them gone and cancel every appointment synced to it."""

from dataclasses import replace
from datetime import datetime, tzinfo
from typing import Any
from uuid import uuid4

from app.integrations.ports import (
    CalendarError,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    EventDraft,
)

NAME = "Practice calendar (mock, not a real calendar)"
MAX_EVENTS = 500  # the oldest are dropped beyond this


class MockCalendar:
    provider: CalendarProvider = "mock"

    def __init__(self, account: str, events: list[dict[str, str]] | None = None) -> None:
        self.account = account
        self.events_by_id = {e["id"]: _read(e) for e in events or []}

    @classmethod
    def new(cls) -> "MockCalendar":
        return cls(f"mock-{uuid4()}")

    @classmethod
    def from_stored(cls, stored: dict[str, Any]) -> "MockCalendar":
        return cls(str(stored["account"]), list(stored.get("events", [])))

    def credentials(self) -> dict[str, Any]:
        kept = sorted(self.events_by_id.values(), key=lambda e: e.starts_at)[-MAX_EVENTS:]
        return {"account": self.account, "events": [_write(e) for e in kept]}

    async def calendars(self) -> list[CalendarInfo]:
        return [CalendarInfo("practice", NAME, True)]

    async def events(
        self, calendar_id: str, start: datetime, end: datetime, zone: tzinfo
    ) -> list[CalendarEvent]:
        self._check(calendar_id)
        return [e for e in self.events_by_id.values() if e.starts_at < end and e.ends_at > start]

    async def get(self, calendar_id: str, event_id: str, zone: tzinfo) -> CalendarEvent | None:
        self._check(calendar_id)
        return self.events_by_id.get(event_id)

    async def create(self, calendar_id: str, draft: EventDraft) -> CalendarEvent:
        self._check(calendar_id)
        event = CalendarEvent(str(draft.key), draft.starts_at, draft.ends_at, True, str(uuid4()))
        self.events_by_id[event.id] = event
        return event

    async def update(
        self, calendar_id: str, event_id: str, draft: EventDraft, etag: str | None
    ) -> CalendarEvent:
        self._check(calendar_id)
        found = self.events_by_id.get(event_id)
        if found is None:
            raise CalendarError("gone")
        if etag and found.etag != etag:
            raise CalendarError("conflict")
        event = replace(found, starts_at=draft.starts_at, ends_at=draft.ends_at, etag=str(uuid4()))
        self.events_by_id[event_id] = event
        return event

    async def delete(self, calendar_id: str, event_id: str) -> None:
        self._check(calendar_id)
        self.events_by_id.pop(event_id, None)

    async def close(self) -> None:
        pass

    def _check(self, calendar_id: str) -> None:
        if calendar_id != "practice":
            raise CalendarError("gone")


def _write(event: CalendarEvent) -> dict[str, str]:
    return {
        "id": event.id,
        "starts_at": event.starts_at.isoformat(),
        "ends_at": event.ends_at.isoformat(),
        "etag": event.etag or "",
    }


def _read(stored: dict[str, str]) -> CalendarEvent:
    return CalendarEvent(
        stored["id"],
        datetime.fromisoformat(stored["starts_at"]),
        datetime.fromisoformat(stored["ends_at"]),
        True,
        stored["etag"] or None,
    )
