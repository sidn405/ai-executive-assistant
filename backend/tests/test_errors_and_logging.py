from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import BaseModel

from app.auth.tokens import new_token
from app.errors import AppError
from app.utils.logging import redact


class Credentials(BaseModel):
    password: int


async def test_unknown_route_is_problem_json(client: AsyncClient) -> None:
    response = await client.get("/api/v1/nope", headers={"X-Request-Id": "forged"})
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "not_found"
    assert body["request_id"] == response.headers["x-request-id"] != "forged"


async def test_security_headers(client: AsyncClient) -> None:
    headers = (await client.get("/api/v1/health/live")).headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["cache-control"] == "no-store"
    assert "microphone=()" in headers["permissions-policy"]
    # Said only where the site is served over https, or a developer's machine would be stuck on it.
    assert "strict-transport-security" not in headers


async def test_a_secret_link_is_not_logged(
    client: AsyncClient, capsys: pytest.CaptureFixture[str]
) -> None:
    token, some_id = new_token(), str(uuid4())
    await client.get(f"/api/v1/newsletter-files/{token}/logo?also={token}")
    await client.get(f"/api/v1/customers/{some_id}")
    logged = capsys.readouterr().out
    assert token not in logged and "/newsletter-files/[token]/logo" in logged
    assert some_id in logged  # an ID opens nothing by itself, and helps to find a fault


async def test_validation_errors_do_not_echo_input(app: FastAPI, client: AsyncClient) -> None:
    @app.post("/test/login")
    async def login(credentials: Credentials) -> None: ...

    response = await client.post("/test/login", json={"password": "hunter2"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == ["body", "password"]
    assert "hunter2" not in response.text


async def test_unexpected_errors_hide_details(app: FastAPI, client: AsyncClient) -> None:
    @app.get("/test/crash")
    async def crash() -> None:
        raise RuntimeError("internal detail")

    response = await client.get("/test/crash")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "internal detail" not in response.text


async def test_app_error_keeps_its_code(app: FastAPI, client: AsyncClient) -> None:
    @app.get("/test/conflict")
    async def conflict() -> None:
        raise AppError(409, "stale_version", "Someone else changed this.")

    response = await client.get("/test/conflict")
    assert (response.status_code, response.json()["code"]) == (409, "stale_version")


def test_sensitive_log_fields_are_redacted() -> None:
    event = {"event": "x", "user_email": "a@example.com", "Access_Token": "t", "status": 200}
    assert redact(None, "info", event) == {
        "event": "x",
        "user_email": "[redacted]",
        "Access_Token": "[redacted]",
        "status": 200,
    }
