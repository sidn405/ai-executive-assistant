"""Structured JSON logging with redaction of sensitive fields."""

import logging
from collections.abc import MutableMapping
from typing import Any

import structlog

from app.utils.alerts import Alerts

SENSITIVE_PARTS = (
    "password", "token", "secret", "api_key", "authorization", "cookie",
    "transcript", "body", "phone", "email", "_url",
)  # fmt: skip


def redact(_logger: Any, _method: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Replace values whose key suggests private content. A safety net, not permission to log it."""
    return {
        key: "[redacted]" if any(part in key.lower() for part in SENSITIVE_PARTS) else value
        for key, value in event.items()
    }


def configure_logging(alerts: Alerts | None = None) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact,
            *([alerts] if alerts else []),
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        cache_logger_on_first_use=False,
    )
