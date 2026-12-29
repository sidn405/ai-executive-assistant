"""Sends faults written to the log to the operator, without anything about a customer.

Only the fields in FIELDS leave the server, and only when they look like the names and codes this
app writes itself. A new field in a log line therefore stays here until it is added below.
"""

import re
import threading
from collections.abc import Callable, MutableMapping
from datetime import UTC, date, datetime
from pathlib import Path
from queue import Empty, Full, Queue
from types import FrameType, TracebackType
from typing import Any, Literal, Protocol

APP = Path(__file__).resolve().parents[1]

# Every error is sent, and these warnings. Others are routine, or shown to the business concerned.
WARNINGS = {
    "app_paused",
    "call_fell_back",
    "dependency_down",
    "model_error",
    "numbers_full",
    "spending_low",
    "webhook_rejected",
}
# What tells one fault from another. The place in the code does too.
FIELDS = ("code", "dependency", "error_type", "fault", "kind", "limit", "provider", "reason",
          "route", "scope", "status", "stop_reason")  # fmt: skip
FIGURES = ("attempt", "cpu_ms", "ms", "whole_process")
PLAIN = re.compile(r"[\w./{}:-]{1,150}( [\w<>]{1,60})?", re.ASCII)
DAILY_MOST = 100  # of Sentry's 5,000 a month on the free plan

TITLES = {
    "app_paused": "The app froze for a few seconds",
    "call_fell_back": "A caller was given the message-taking fallback",
    "dependency_down": "The app could not reach something it needs",
    "model_error": "Claude refused or failed a request",
    "number_refused": "Twilio would not sell a phone number",
    "numbers_full": "No more phone numbers can be bought: the site's limit is reached",
    "outbox_attempt_failed": "A background job failed for good",
    "spending_limit": "The site's daily Claude limit is used up",
    "spending_low": "Most of the site's daily Claude limit is used",
    "unhandled_error": "A page or request failed",
    "webhook_rejected": "A notice from a provider was refused",
    "worker_error": "The background worker had an error",
}


class Reporter(Protocol):
    def report(
        self,
        title: str,
        *,
        level: Literal["error", "warning"],
        group: list[str],
        tags: MutableMapping[str, str],
        details: MutableMapping[str, Any],
    ) -> bool: ...
    def close(self) -> None: ...


def where(error: BaseException) -> list[str]:
    """The last few places in this app's own code: file, line and function. Never a value."""
    frames: list[tuple[FrameType, int]] = []
    trace: TracebackType | None = error.__traceback__
    while trace:
        frames.append((trace.tb_frame, trace.tb_lineno))
        trace = trace.tb_next
    return places(frames)


def places(frames: list[tuple[FrameType, int]]) -> list[str]:
    ours = [
        f"{Path(frame.f_code.co_filename).relative_to(APP)}:{line} {frame.f_code.co_name}"
        for frame, line in frames
        if Path(frame.f_code.co_filename).is_relative_to(APP)
    ]
    return ours[-4:]


def _plain(value: object) -> str | None:
    """The value, if it is a name or a code. Not an address, a sentence or a phone number."""
    text = str(value)
    return text if PLAIN.fullmatch(text) and not re.search(r"\d{7}", text) else None


class Alerts:
    """A step in the logging. It hands faults to a thread, so nobody waits for Sentry.

    Each fault is sent once a day. The day is part of its name, so one that goes on for days is a
    new issue, and a new email, every day.
    """

    def __init__(
        self, reporter: Reporter, *, today: Callable[[], date] = lambda: datetime.now(UTC).date()
    ) -> None:
        self._reporter, self._today = reporter, today
        self._lock = threading.Lock()
        self._day: date | None = None
        self._sent: set[tuple[str, ...]] = set()
        self._waiting: Queue[tuple[tuple[str, ...], dict[str, Any]]] = Queue(maxsize=DAILY_MOST)
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._run, name="alerts", daemon=True)
        self._thread.start()

    def __call__(
        self, _logger: Any, _method: str, event: MutableMapping[str, Any]
    ) -> MutableMapping[str, Any]:
        name, level = str(event.get("event")), event.get("level")
        if level in ("error", "critical") or (level == "warning" and name in WARNINGS):
            # A job that will be tried again isn't a fault yet.
            if not (name == "outbox_attempt_failed" and not event.get("final")):
                self._add(name, "warning" if level == "warning" else "error", event)
        return event

    def _add(
        self, name: str, level: Literal["error", "warning"], event: MutableMapping[str, Any]
    ) -> None:
        tags = {key: text for key in FIELDS if key in event and (text := _plain(event[key]))}
        at = [text for place in event.get("at") or [] if (text := _plain(place))]
        figures = {key: event[key] for key in FIGURES if isinstance(event.get(key), int)}
        today = self._today()
        group = (name, today.isoformat(), *(f"{k}={v}" for k, v in tags.items()), *at[-1:])
        with self._lock:
            if today != self._day:
                self._day, self._sent = today, set()
            if group in self._sent or len(self._sent) >= DAILY_MOST:
                return
            self._sent.add(group)
        title = TITLES.get(name, name)
        what = tags.get("kind") or tags.get("dependency") or tags.get("provider")
        report = {
            "title": f"{title}: {what}" if what else title,
            "level": level,
            "group": list(group),
            "tags": {"event": name, **tags},
            "details": {**figures, **({"at": at} if at else {})},
        }
        try:
            self._waiting.put_nowait((group, report))
        except Full:
            self._forget(group)

    def _forget(self, group: tuple[str, ...]) -> None:
        with self._lock:
            self._sent.discard(group)

    def _run(self) -> None:
        while True:
            try:
                group, report = self._waiting.get(timeout=0.2)
            except Empty:
                if self._closing.is_set():
                    return
                continue
            if not self._reporter.report(**report):
                self._forget(group)  # the next one like it is tried again

    def close(self) -> None:
        """Sends what is waiting, for up to three seconds."""
        self._closing.set()
        self._thread.join(timeout=3)
        self._reporter.close()
