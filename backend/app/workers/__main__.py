"""Background jobs, in a service of their own. Run with: uv run python -m app.workers

It needs the same settings as the API. Several may run at once.
"""

import asyncio
import signal
from contextlib import suppress

import structlog

from app.config import Settings, get_settings
from app.dependencies import Resources, build_alerts
from app.utils.logging import configure_logging
from app.utils.pauses import PauseWatch
from app.workers.outbox import EVENT_TIMEOUT_SECONDS, build_worker

log = structlog.get_logger()


async def main(settings: Settings) -> None:
    alerts = build_alerts(settings)
    configure_logging(alerts)
    resources = Resources.from_settings(settings)
    pauses = PauseWatch()
    # A deploy stops the old copy with SIGTERM. It takes no more jobs and finishes those it has.
    worker = build_worker(resources, settings, stop_seconds=EVENT_TIMEOUT_SECONDS)
    running = asyncio.create_task(worker.run())
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, running.cancel)
    pauses.start()
    log.info("worker_started")
    try:
        with suppress(asyncio.CancelledError):
            await running
    finally:
        log.info("worker_stopped")
        await pauses.stop()
        await resources.close()
        if alerts:
            await asyncio.to_thread(alerts.close)


if __name__ == "__main__":
    asyncio.run(main(get_settings()))
