"""Liveness says the process runs; readiness says its dependencies answer."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

import structlog
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from app.config import Settings
from app.dependencies import Resources

router = APIRouter(prefix="/health", tags=["health"])
log = structlog.get_logger()
CHECK_TIMEOUT_SECONDS = 2.0

DependencyStatus = Literal["up", "down", "not_configured"]


class Live(BaseModel):
    status: Literal["ok"] = "ok"


class Ready(BaseModel):
    status: Literal["ready", "not_ready"]
    database: DependencyStatus
    redis: DependencyStatus
    mocked_providers: list[str]
    faults: list[str]  # fault switches that are on: claude_off, relay_off


async def check(name: str, probe: Callable[[], Awaitable[object]] | None) -> DependencyStatus:
    if probe is None:
        return "not_configured"
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await probe()
    except Exception as exc:
        # The type only: driver messages can contain connection details.
        log.warning("dependency_down", dependency=name, error_type=type(exc).__name__)
        return "down"
    return "up"


@router.get("/live")
async def live() -> Live:
    return Live()


@router.get("/ready", responses={503: {"model": Ready}})
async def ready(request: Request, response: Response) -> Ready:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    database, redis = resources.database, resources.redis

    async def probe_redis() -> None:
        assert redis is not None  # noqa: S101 - narrows the type; guarded below
        await redis.ping()

    database_status, redis_status = await asyncio.gather(
        check("database", database.ping if database else None),
        check("redis", probe_redis if redis else None),
    )
    is_ready = database_status == redis_status == "up"
    if not is_ready:
        response.status_code = 503
    return Ready(
        status="ready" if is_ready else "not_ready",
        database=database_status,
        redis=redis_status,
        mocked_providers=settings.mocked_providers,
        faults=settings.faults,
    )
