"""The deployed image serves the frontend from the API's origin."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from app.auth.dependencies import get_device
from app.config import REPO_ROOT, Settings
from app.main import create_app
from app.web import TITLE


@pytest.fixture
async def site(tmp_path: Path) -> AsyncIterator[AsyncClient]:
    (tmp_path / "secret.txt").write_text("outside")
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text(f"{TITLE}<div id=root>")
    (web / "theme.js").write_text("theme")
    (web / "assets" / "app-abc.js").write_text("code")
    app = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            web_dir=web,
            product_name="Ann & <Co>",
            public_app_url="https://www.example.com",
            other_app_urls="https://old.example.com, https://example.com/",
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client


@pytest.mark.parametrize("path", ["/", "/login", "/assistant/permissions", "/verify-email?t=x"])
async def test_app_pages_get_the_frontend(site: AsyncClient, path: str) -> None:
    response = await site.get(path)
    assert response.status_code == 200
    assert "id=root" in response.text
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["strict-transport-security"] == "max-age=31536000"


async def test_pages_carry_the_products_name(site: AsyncClient) -> None:
    for path in ("/", "/index.html"):
        assert "<title>Ann &amp; &lt;Co&gt;</title>" in (await site.get(path)).text


def test_the_real_page_has_the_title_that_is_replaced() -> None:
    assert (REPO_ROOT / "frontend" / "index.html").read_text().count(TITLE) == 1


@pytest.mark.parametrize("host", ["old.example.com", "example.com"])
async def test_another_address_sends_visitors_to_the_sites_own(
    site: AsyncClient, host: str
) -> None:
    for path in ("/", "/unsubscribe", "/calendar?connected=1", "/a%20b", "//evil.example"):
        moved = await site.get(f"https://{host}{path}")
        assert moved.status_code == 307, path
        assert moved.headers["location"].startswith("https://www.example.com/"), path
    moved = await site.get(f"https://{host}/calendar?connected=1")
    assert moved.headers["location"] == "https://www.example.com/calendar?connected=1"
    # Not the API, which mail programs, Stripe and the health check may still ask there.
    assert (await site.get(f"https://{host}/api/v1/health/live")).status_code == 200
    assert (await site.get(f"https://{host}/api/v1/nothing")).status_code == 404


async def test_the_sites_own_address_and_unknown_ones_are_not_sent_on(site: AsyncClient) -> None:
    for host in ("www.example.com", "evil.example", "old.example.com.evil.example"):
        assert (await site.get(f"https://{host}/login")).status_code == 200


async def test_files_are_served(site: AsyncClient) -> None:
    assert (await site.get("/theme.js")).text == "theme"
    asset = await site.get("/assets/app-abc.js")
    assert asset.text == "code"
    assert "immutable" in asset.headers["cache-control"]


async def test_recordings_can_be_fetched_in_parts(site: AsyncClient) -> None:
    """Safari plays nothing from a server that can't do this."""
    part = await site.get("/assets/app-abc.js", headers={"Range": "bytes=0-1"})
    assert (part.status_code, part.text) == (206, "co")
    assert part.headers["content-range"] == "bytes 0-1/4"


async def test_a_missing_asset_is_not_cached(site: AsyncClient) -> None:
    response = await site.get("/assets/old-build.js")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/api", "/api/v1/nothing"])
async def test_unknown_api_paths_stay_errors(site: AsyncClient, path: str) -> None:
    response = await site.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


async def test_api_still_answers(site: AsyncClient) -> None:
    assert (await site.get("/api/v1/health/live")).json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/%2e%2e/secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt"])
async def test_files_outside_the_build_are_unreachable(site: AsyncClient, path: str) -> None:
    assert "outside" not in (await site.get(path)).text


@pytest.mark.parametrize(
    ("header", "expected"), [(None, "10.0.0.0/24"), ("X-Real-IP", "203.0.113.0/24")]
)
def test_proxy_address_is_used_only_when_configured(header: str | None, expected: str) -> None:
    app = FastAPI()
    app.state.settings = Settings(_env_file=None, app_env="test", client_ip_header=header)
    request = Request(
        {
            "type": "http",
            "app": app,
            "client": ("10.0.0.9", 1),
            "headers": [(b"x-real-ip", b"203.0.113.7")],
        }
    )
    assert get_device(request).ip_prefix == expected
