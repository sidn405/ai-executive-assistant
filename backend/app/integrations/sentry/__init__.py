"""Tells the operator about faults, through Sentry's web API (no SDK, which gathers far more by
itself): https://develop.sentry.dev/sdk/foundations/envelopes/

It sends what it is given. What may be sent is decided in app/utils/alerts.py.
"""

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Literal, Self
from uuid import uuid4

import httpx

ADDRESS = re.compile(r"https://(?P<key>[0-9a-f]+)@(?P<host>[a-z0-9.-]+)/(?P<project>\d+)")


class Sentry:
    def __init__(
        self,
        dsn: str,
        *,
        environment: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        address = ADDRESS.fullmatch(dsn)
        if address is None:
            raise ValueError("not a Sentry DSN")
        self._environment = {"environment": environment} if environment else {}
        self._url = f"https://{address['host']}/api/{address['project']}/envelope/"
        self._client = httpx.Client(
            headers={
                "X-Sentry-Auth": "Sentry sentry_version=7, sentry_client=vea/1.0, "
                f"sentry_key={address['key']}",
                "Content-Type": "application/x-sentry-envelope",
            },
            timeout=5,
            transport=transport,
        )

    def report(
        self,
        title: str,
        *,
        level: Literal["error", "warning"],
        group: list[str],
        tags: Mapping[str, str],
        details: Mapping[str, Any],
    ) -> bool:
        """Whether Sentry took it. Reports with the same `group` are one issue, and one email."""
        event_id = uuid4().hex
        event = {
            "event_id": event_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "platform": "python",
            "level": level,
            "message": title,
            "fingerprint": group,
            "tags": dict(tags),
            "extra": dict(details),
            **self._environment,
        }
        return self._send({"event_id": event_id}, "event", event)

    def check_in(
        self,
        monitor: str,
        status: Literal["in_progress", "ok", "error"],
        check_in_id: str,
        config: Mapping[str, Any],
    ) -> bool:
        """Says a scheduled job started or ended. Sentry notices when one doesn't."""
        return self._send(
            {},
            "check_in",
            {
                "check_in_id": check_in_id,
                "monitor_slug": monitor,
                "status": status,
                "monitor_config": dict(config),
                **self._environment,
            },
        )

    def _send(self, header: dict[str, str], kind: str, payload: dict[str, Any]) -> bool:
        body = json.dumps(payload).encode()
        item = json.dumps({"type": kind, "length": len(body)}).encode()
        try:
            answer = self._client.post(
                self._url, content=b"\n".join([json.dumps(header).encode(), item, body])
            )
        except httpx.HTTPError:
            return False
        return answer.status_code == 200

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()
