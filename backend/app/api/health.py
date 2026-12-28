"""Liveness says the process runs; readiness says its dependencies answer."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Literal

import structlog
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from sqlalchemy import text

from app.config import Settings
from app.dependencies import Resources

router = APIRouter(prefix="/health", tags=["health"])
log = structlog.get_logger()
CHECK_TIMEOUT_SECONDS = 2.0
JOBS_LATE = timedelta(minutes=15)

DependencyStatus = Literal["up", "down", "not_configured"]


class Live(BaseModel):
    status: Literal["ok"] = "ok"


class Ready(BaseModel):
    status: Literal["ready", "not_ready"]
    database: DependencyStatus
    redis: DependencyStatus
    mocked_providers: list[str]
    faults: list[str]  # fault switches that are on: claude_off, relay_off


class Working(BaseModel):
    status: Literal["working", "not_working"]
    jobs: Literal["on_time", "late", "unknown"]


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


@router.get("/working", responses={503: {"model": Working}})
async def working(request: Request, response: Response) -> Working:
    """For the outside check that emails the operator: also fails when background jobs aren't being
    done. Not for the hosting provider, which would stop a new version from starting to fix them."""
    state = await ready(request, response)
    database = request.app.state.resources.database
    late: int | None = None

    async def count() -> None:
        nonlocal late
        async with database.system_session() as session:
            late = await session.scalar(
                text("SELECT overdue_outbox_events(:late)"), {"late": JOBS_LATE}
            )

    if state.database == "up":
        await check("jobs", count)
    fine = state.status == "ready" and late == 0
    if not fine:
        response.status_code = 503
    return Working(
        status="working" if fine else "not_working",
        jobs="unknown" if late is None else "late" if late else "on_time",
    )
