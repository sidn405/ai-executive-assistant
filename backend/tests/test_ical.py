"""Reading the owner's calendar data: only times and free/busy, repeats expanded with a cap."""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from app.integrations import ical
from app.integrations.ports import EventDraft

CHICAGO = ZoneInfo("America/Chicago")
WEEKLY = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:a
DTSTART;TZID=America/Chicago:20261201T090000
DTEND;TZID=America/Chicago:20261201T100000
RRULE:FREQ=WEEKLY;BYDAY=TU;UNTIL=20270105
EXDATE;TZID=America/Chicago:20261222T090000
END:VEVENT
BEGIN:VEVENT
UID:a
RECURRENCE-ID;TZID=America/Chicago:20261229T090000
DTSTART;TZID=America/Chicago:20261229T130000
DTEND;TZID=America/Chicago:20261229T140000
END:VEVENT
BEGIN:VEVENT
UID:b
RECURRENCE-ID;TZID=America/Chicago:20261215T090000
DTSTART;TZID=America/Chicago:20261216T090000
DTEND;TZID=America/Chicago:20261216T100000
END:VEVENT
BEGIN:VEVENT
UID:floating
DTSTART:20261218T150000
DURATION:PT30M
END:VEVENT
BEGIN:VEVENT
UID:holiday
DTSTART;VALUE=DATE:20261225
SUMMARY:Holiday
END:VEVENT
END:VCALENDAR
"""


def local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=CHICAGO)


def test_repeats_skips_and_moved_occurrences() -> None:
    found = sorted(
        ical.occurrences(WEEKLY, local(2026, 12, 15), local(2027, 1, 31), CHICAGO),
        key=lambda o: o.starts_at,
    )
    assert [(o.starts_at, o.ends_at - o.starts_at, o.busy) for o in found] == [
        (local(2026, 12, 15, 9), local(1, 1, 1, 1) - local(1, 1, 1), True),
        # Another event's moved occurrence doesn't hide this one's 15 December.
        (local(2026, 12, 16, 9), local(1, 1, 1, 1) - local(1, 1, 1), True),
        (local(2026, 12, 18, 15), local(1, 1, 1, 0, 30) - local(1, 1, 1), True),  # no zone: local
        (local(2026, 12, 25), local(1, 1, 2) - local(1, 1, 1), False),  # all-day: free
        # 22 December skipped; 29 December moved to the afternoon; 5 January is the last.
        (local(2026, 12, 29, 13), local(1, 1, 1, 1) - local(1, 1, 1), True),
        (local(2027, 1, 5, 9), local(1, 1, 1, 1) - local(1, 1, 1), True),
    ]


def test_a_rule_that_never_ends_is_capped() -> None:
    every_minute = (
        b"BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:x\n"
        b"DTSTART:20200101T000000Z\nDTEND:20200101T000100Z\nRRULE:FREQ=MINUTELY\n"
        b"END:VEVENT\nEND:VCALENDAR\n"
    )
    found = ical.occurrences(every_minute, local(2026, 12, 15), local(2027, 1, 31), CHICAGO)
    assert found == []  # 20,000 steps from 2020 never reach the window; nothing is guessed
    assert ical.occurrences(b"not a calendar", local(2026, 1, 1), local(2027, 1, 1), CHICAGO) == []


def test_written_events_read_back_the_same() -> None:
    draft = EventDraft(
        UUID(int=5),
        "Deep clean - Ana",
        "Line one\nLine two",
        local(2026, 12, 16, 9),
        local(2026, 12, 16, 13),
        True,
    )
    data = ical.write(draft, local(2026, 12, 15))
    assert b"UID:00000000-0000-0000-0000-000000000005@vea" in data
    assert b"STATUS:TENTATIVE" in data
    found = ical.first(data, CHICAGO)
    assert found and (found.starts_at, found.ends_at) == (draft.starts_at, draft.ends_at)
