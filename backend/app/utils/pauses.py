"""Notices when the whole app stops answering for a while, and what it was doing.

On 23 and 24 December 2026 it froze 11 times, for 4 to 23 seconds, using almost no processor. The
logs could not say whether our code was waiting on something or the machine had stopped running us.
"""

import asyncio
import sys
import threading
import time
from contextlib import suppress
from types import FrameType

import structlog

from app.utils.alerts import places

log = structlog.get_logger()


class PauseWatch:
    def __init__(self, *, report_after: float = 5.0, every: float = 0.5) -> None:
        self._report_after, self._every = report_after, every
        self._beat = self._tick = time.monotonic()
        self._longest_tick = 0.0
        self._at: list[str] = []
        self._stop = threading.Event()
        self._loop_thread = 0
        self._task: asyncio.Task[None] | None = None
        self._thread = threading.Thread(target=self._watch, name="pauses", daemon=True)

    def start(self) -> None:
        self._loop_thread = threading.get_ident()
        self._beat = self._tick = time.monotonic()
        self._task = asyncio.create_task(self._keep_time())
        self._thread.start()

    async def _keep_time(self) -> None:
        cpu = time.process_time()
        while True:
            await asyncio.sleep(self._every)
            now, cpu_now = time.monotonic(), time.process_time()
            paused = now - self._beat - self._every
            if paused >= self._report_after:
                # A second thread keeps time too. If it stopped as well, nothing in the process
                # ran: the machine paused it, unless the processor time says it was busy.
                other = max(self._longest_tick, now - self._tick)
                log.warning(
                    "app_paused",
                    ms=round(paused * 1000),
                    cpu_ms=round((cpu_now - cpu) * 1000),
                    whole_process=other >= paused / 2,
                    at=self._at,
                )
            self._beat, cpu = now, cpu_now
            self._longest_tick, self._at = 0.0, []

    def _watch(self) -> None:
        while not self._stop.wait(self._every):
            now = time.monotonic()
            self._longest_tick = max(self._longest_tick, now - self._tick)
            self._tick = now
            if not self._at and now - self._beat > self._report_after / 2 + self._every:
                self._at = self._doing()

    def _doing(self) -> list[str]:
        frame: FrameType | None = sys._current_frames().get(self._loop_thread)
        frames: list[tuple[FrameType, int]] = []
        while frame:
            frames.append((frame, frame.f_lineno))
            frame = frame.f_back
        return places(frames[::-1])

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
