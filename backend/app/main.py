"""Application factory. Run with: uv run uvicorn app.main:create_app --factory"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, Depends, FastAPI

from app import legal
from app.api import (
    answering,
    appointments,
    assistant,
    auth,
    automations,
    business,
    calendars,
    catalog,
    conversations,
    customers,
    dashboard,
    dev_outbox,
    documents,
    emails,
    health,
    integrations,
    knowledge,
    leads,
    leaving,
    newsletters,
    numbers,
    outbound_calls,
    owner_line,
    payments,
    people,
    platform_admin,
    records,
    resend,
    setup,
    site,
    stripe,
    subscription,
    supplies,
    tasks,
    twilio,
    zapier,
)
from app.auth.dependencies import require_same_origin
from app.config import Settings, get_settings
from app.dependencies import Resources, build_alerts
from app.errors import register_error_handlers
from app.services.spending import Limits
from app.utils.logging import configure_logging
from app.utils.middleware import BodyLimitMiddleware, RequestContextMiddleware
from app.utils.pauses import PauseWatch
from app.web import serve_frontend
from app.workers.outbox import OutboxWorker, build_mailer


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    alerts = build_alerts(settings)
    configure_logging(alerts)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resources = app.state.resources = Resources.from_settings(settings)
        worker: asyncio.Task[None] | None = None
        pauses = PauseWatch()
        pauses.start()
        if settings.worker_in_api and resources.database:
            outbox = OutboxWorker(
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
                buying=resources.buying,
                signature=legal.signature(settings),
            )
            worker = asyncio.create_task(outbox.run())
        try:
            yield
        finally:
            await pauses.stop()
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
            await resources.close()
            if alerts:
                await asyncio.to_thread(alerts.close)

    show_docs = settings.app_env in ("local", "test")
    app = FastAPI(
        title="AI Virtual Executive Assistant",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json" if show_docs else None,
        docs_url="/api/v1/docs" if show_docs else None,
        redoc_url=None,
    )
    app.state.settings = settings
    register_error_handlers(app)

    # Applies to every browser route, so a new one cannot forget it. Provider webhooks are
    # mounted separately below and check signatures instead.
    v1 = APIRouter(prefix="/api/v1", dependencies=[Depends(require_same_origin)])
    v1.include_router(health.router)
    v1.include_router(site.router)
    v1.include_router(auth.router)
    v1.include_router(business.router)
    v1.include_router(people.router)
    v1.include_router(leaving.router)
    v1.include_router(catalog.router)
    v1.include_router(assistant.router)
    v1.include_router(answering.router)
    v1.include_router(owner_line.router)
    v1.include_router(numbers.router)
    v1.include_router(setup.router)
    v1.include_router(records.router)
    v1.include_router(outbound_calls.router)
    v1.include_router(customers.router)
    v1.include_router(leads.router)
    v1.include_router(tasks.router)
    v1.include_router(appointments.router)
    v1.include_router(calendars.router)
    v1.include_router(documents.router)
    v1.include_router(emails.router)
    v1.include_router(automations.router)
    v1.include_router(supplies.router)
    v1.include_router(integrations.router)
    v1.include_router(newsletters.router)
    v1.include_router(newsletters.links)
    v1.include_router(knowledge.router)
    v1.include_router(conversations.router)
    v1.include_router(dashboard.router)
    v1.include_router(subscription.router)
    v1.include_router(payments.router)
    v1.include_router(platform_admin.router)
    if settings.dev_outbox_enabled:
        v1.include_router(dev_outbox.router)
    app.include_router(v1)
    webhooks = APIRouter(prefix="/api/v1")
    webhooks.include_router(twilio.router)
    webhooks.include_router(stripe.router)
    webhooks.include_router(resend.router)
    webhooks.include_router(newsletters.one_click)
    webhooks.include_router(zapier.router)  # it checks the business's key
    app.include_router(webhooks)
    if settings.web_dir:
        serve_frontend(app, settings)

    app.add_middleware(BodyLimitMiddleware)  # inside, so a refusal carries the request ID
    app.add_middleware(RequestContextMiddleware)
    return app
