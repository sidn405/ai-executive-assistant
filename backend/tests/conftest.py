from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import NullPool, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.config import Settings
from app.database import Database
from app.integrations.mock.mailer import DevOutboxMailer
from app.main import create_app
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import ORIGIN, Auth
from tests.database import TestDatabaseSettings, alembic_config
from tests.shop import Shop, open_shop


@pytest.fixture
def settings() -> Settings:
    # _env_file=None keeps a developer's .env out of the tests.
    return Settings(_env_file=None, app_env="test", database_url=None, redis_url=None)


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


@pytest.fixture(scope="session")
def database_settings() -> TestDatabaseSettings:
    # Missing settings fail rather than skip: isolation tests must never be silently absent.
    return TestDatabaseSettings()


@pytest.fixture(scope="session")
def migrated(database_settings: TestDatabaseSettings) -> TestDatabaseSettings:
    """Rebuild the schema once per run. Tests then keep apart by using new tenants."""
    config = alembic_config(database_settings.owner_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return database_settings


@pytest.fixture
async def database(migrated: TestDatabaseSettings) -> AsyncIterator[Database]:
    """Connected as the restricted application role, through a single pooled connection."""
    database = Database(migrated.app_url, pool_size=1, max_overflow=0)
    yield database
    await database.close()


@pytest.fixture
async def owner(migrated: TestDatabaseSettings) -> AsyncIterator[AsyncConnection]:
    """Owner role, for reading the catalog."""
    engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
    async with engine.connect() as connection:
        yield connection
    await engine.dispose()


@pytest.fixture
async def auth(migrated: TestDatabaseSettings, tmp_path: Path) -> AsyncIterator[Auth]:
    # Call jobs wait before they run, and indexing jobs wait for a worker with embeddings on, so an
    # earlier test's can still be queued. Without this, this test's worker would run them with this
    # test's scripted model or embedder.
    engine = create_async_engine(migrated.owner_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE outbox_events SET status = 'done', payload = '{}' "
                "WHERE status IN ('pending', 'processing') "
                "AND (kind LIKE 'automation\\_%' OR kind LIKE 'call\\_%' "
                "OR kind LIKE 'billing\\_%' "
                "OR kind LIKE 'payment\\_%' OR kind LIKE 'newsletter\\_%' "
                "OR kind IN ('embed_document', 'calendar_sync', 'extra_minutes', 'example', "
                "'quickbooks_invoice', 'zapier_event', 'outbound_call', 'number_purchase'))"
            )
        )
    await engine.dispose()
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=migrated.test_database_url,
        redis_url=migrated.redis_url,
        dev_outbox_dir=tmp_path,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        resources = app.state.resources
        worker = OutboxWorker(
            resources.database,
            DevOutboxMailer(tmp_path),
            ORIGIN,
            lambda: resources.model,
            Limits.from_settings(settings),
            buying=resources.buying,
        )
        yield Auth(app, worker, tmp_path)


@pytest.fixture
async def shop(auth: Auth) -> AsyncIterator[Shop]:
    shop = await open_shop(auth)
    yield shop
    await shop.http.aclose()
