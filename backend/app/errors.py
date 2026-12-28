"""All errors leave the API as RFC 9457 problem+json documents."""

from http import HTTPStatus
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.utils.alerts import where

log = structlog.get_logger()


class AppError(Exception):
    """An expected failure with a stable, machine-readable code."""

    def __init__(
        self, status: int, code: str, detail: str, *, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(detail)
        self.headers = headers or {}
        self.status, self.code, self.detail = status, code, detail


def problem(request: Request, status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": "about:blank",
            "title": HTTPStatus(status).phrase,
            "status": status,
            "code": code,
            "detail": detail,
            "request_id": getattr(request.state, "request_id", None),
            **extra,
        },
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def on_app_error(request: Request, exc: AppError) -> JSONResponse:
        response = problem(request, exc.status, exc.code, exc.detail)
        response.headers.update(exc.headers)
        return response

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = HTTPStatus(exc.status_code).name.lower()
        response = problem(request, exc.status_code, code, str(exc.detail))
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Never echo the submitted value: it may be a password.
        errors = [{"field": list(e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return problem(request, 422, "validation_failed", "Some fields are invalid.", errors=errors)

    @app.exception_handler(Exception)
    async def on_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # The route's pattern, not the address: that can hold IDs and codes.
        log.error(
            "unhandled_error",
            error_type=type(exc).__name__,
            route=getattr(request.scope.get("route"), "path", None),
            at=where(exc),
        )
        return problem(request, 500, "internal_error", "Something went wrong on our side.")
