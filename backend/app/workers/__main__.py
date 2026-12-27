"""Run with: uv run python -m app.workers"""

import asyncio

from app.config import get_settings
from app.dependencies import Resources
from app.services.spending import Limits
from app.utils.logging import configure_logging
from app.workers.outbox import OutboxWorker, build_mailer


async def main() -> None:
    configure_logging()
    settings = get_settings()
    resources = Resources.from_settings(settings)
    if resources.database is None:
        raise SystemExit("DATABASE_URL is required")
    try:
        await OutboxWorker(
            resources.database,
            build_mailer(settings),
            settings.origin,
            lambda: resources.model,
            Limits.from_settings(settings),
            resources.embedder,
            calendars=resources.calendars,
            billing=resources.billing,
            card_payments=resources.card_payments,
            quickbooks=resources.quickbooks,
            zapier=resources.zapier,
            calls=resources.calls if resources.outbound else None,
        ).run()
    finally:
        await resources.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
