from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app
from tests.database import TestDatabaseSettings


async def test_live(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready_reports_missing_configuration(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "not_configured",
        "redis": "not_configured",
        "mocked_providers": ["llm", "mail", "telephony"],
        "faults": [],
    }


async def test_ready_with_live_dependencies(migrated: TestDatabaseSettings) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            database_url=migrated.test_database_url,
            redis_url=migrated.redis_url,
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


async def test_ready_reports_unreachable_dependencies_without_leaking_details() -> None:
    # Port 1 refuses connections.
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            database_url=SecretStr("postgresql+asyncpg://someuser:hunter2@127.0.0.1:1/db"),
            redis_url=SecretStr("redis://127.0.0.1:1/0"),
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "down"
    assert response.json()["redis"] == "down"
    assert "hunter2" not in response.text
    assert "someuser" not in response.text
