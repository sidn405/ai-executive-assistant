"""Reading and writing iCalendar (RFC 5545), the format Apple's calendar stores events in.

Events in an owner's calendar are data from outside: only their times and free/busy setting are
read. Repeating events are expanded here, with a cap, so an odd rule can't run forever.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from itertools import islice
from typing import Any

from dateutil.rrule import rruleset, rrulestr
from icalendar import Calendar, Event, vRecur

from app.integrations.ports import EventDraft

PRODUCT = "-//AI Virtual Executive Assistant//Calendar sync//EN"
MAX_STEPS = 20_000  # occurrences looked at per repeating event, from its first one
MAX_OCCURRENCES = 2_000  # kept per repeating event within the window


@dataclass(frozen=True)
class Occurrence:
    starts_at: datetime
    ends_at: datetime
    busy: bool


def write(draft: EventDraft, now: datetime) -> bytes:
    calendar = Calendar()
    calendar.add("prodid", PRODUCT)
    calendar.add("version", "2.0")
    event = Event()
    event.add("uid", f"{draft.key}@vea")
    event.add("dtstamp", now.astimezone(UTC))
    event.add("dtstart", draft.starts_at.astimezone(UTC))
    event.add("dtend", draft.ends_at.astimezone(UTC))
    event.add("summary", draft.title)
    event.add("description", draft.description)
    event.add("status", "TENTATIVE" if draft.tentative else "CONFIRMED")
    event.add("transp", "OPAQUE")
    calendar.add_component(event)
    return bytes(calendar.to_ical())


def occurrences(
    data: bytes | str, start: datetime, end: datetime, zone: tzinfo
) -> list[Occurrence]:
    """Every occurrence in the calendar data that overlaps [start, end)."""
    try:
        calendar = Calendar.from_ical(data)
    except ValueError:
        return []
    events = [c for c in calendar.walk("VEVENT") if c.get("dtstart") is not None]
    # A changed occurrence of a repeating event is its own VEVENT with a RECURRENCE-ID.
    changed = {
        (str(e.get("uid")), _moment(e.decoded("recurrence-id"), zone))
        for e in events
        if e.get("recurrence-id") is not None and e.get("rrule") is None
    }
    found: list[Occurrence] = []
    for event in events:
        try:
            found += _expand(event, start, end, zone, changed)
        except (ValueError, TypeError, KeyError, OverflowError):
            continue  # unreadable rules are skipped rather than guessed at
    return found


def first(data: bytes | str, zone: tzinfo) -> Occurrence | None:
    """The event's own times, without repeats: for one event the app wrote."""
    try:
        calendar = Calendar.from_ical(data)
    except ValueError:
        return None
    for event in calendar.walk("VEVENT"):
        if event.get("dtstart") is not None and event.get("recurrence-id") is None:
            starts, ends = _times(event, zone)
            return Occurrence(starts, ends, _busy(event))
    return None


def _expand(
    event: Any,
    start: datetime,
    end: datetime,
    zone: tzinfo,
    changed: set[tuple[str, datetime]],
) -> Iterator[Occurrence]:
    starts, ends = _times(event, zone)
    length = ends - starts
    busy = _busy(event)
    if event.get("rrule") is None or event.get("recurrence-id") is not None:
        if starts < end and ends > start:
            yield Occurrence(starts, ends, busy)
        return
    rules = rruleset()
    for rule in _list(event.get("rrule")):
        rules.rrule(rrulestr(_rule_text(rule, starts, zone), dtstart=starts))
    for extra in _dates(event.get("rdate"), zone):
        rules.rdate(extra)
    for skipped in _dates(event.get("exdate"), zone):
        rules.exdate(skipped)
    uid = str(event.get("uid"))
    kept = 0
    for moment in islice(rules, MAX_STEPS):
        if moment >= end or kept >= MAX_OCCURRENCES:
            break
        if moment + length > start and (uid, moment) not in changed:
            kept += 1
            yield Occurrence(moment, moment + length, busy)


def _rule_text(rule: vRecur, starts: datetime, zone: tzinfo) -> str:
    """dateutil wants UNTIL in UTC when DTSTART has a zone; calendars often give a date."""
    rule = vRecur(rule)
    until = rule.get("UNTIL")
    if until:
        value = until[0]
        if not isinstance(value, datetime):
            value = datetime.combine(value + timedelta(days=1), datetime.min.time(), zone)
        elif value.tzinfo is None:
            value = value.replace(tzinfo=zone)
        rule["UNTIL"] = [value.astimezone(UTC)]
    text: bytes = rule.to_ical()  # type: ignore[no-untyped-call]
    return "RRULE:" + text.decode()


def _times(event: Any, zone: tzinfo) -> tuple[datetime, datetime]:
    raw_start = event.decoded("dtstart")
    starts = _moment(raw_start, zone)
    if event.get("dtend") is not None:
        ends = _moment(event.decoded("dtend"), zone)
    elif event.get("duration") is not None:
        ends = starts + event.decoded("duration")
    elif isinstance(raw_start, datetime):
        ends = starts
    else:
        ends = starts + timedelta(days=1)
    return starts, max(ends, starts)


def _busy(event: Any) -> bool:
    if str(event.get("status", "")).upper() == "CANCELLED":
        return False
    transparency = str(event.get("transp", "")).upper()
    if transparency:
        return transparency != "TRANSPARENT"
    # Without a setting, all-day events (birthdays, holidays) are free and timed ones busy.
    return isinstance(event.decoded("dtstart"), datetime)


def _moment(value: date | datetime, zone: tzinfo) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone)
    return datetime.combine(value, datetime.min.time(), zone)


def _dates(prop: Any, zone: tzinfo) -> Iterator[datetime]:
    for item in _list(prop):
        for value in getattr(item, "dts", []):
            if isinstance(value.dt, date):  # periods are not used by calendar apps
                yield _moment(value.dt, zone)


def _list(prop: Any) -> list[Any]:
    if prop is None:
        return []
    return prop if isinstance(prop, list) else [prop]
