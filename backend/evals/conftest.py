"""Runs against the real Claude API and costs money, so it never runs by accident.

uv run pytest evals --max-cost-usd 1
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytest
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import REPO_ROOT
from app.integrations.anthropic.model import ClaudeModel
from tests.browser import Auth
from tests.conftest import auth, database_settings, migrated  # noqa: F401 - fixtures

REPORT = REPO_ROOT / "var" / "evals" / "latest.md"
spent: list[int] = []


class Key(BaseSettings):
    """Optional: without a key, the SDK uses the sign-in left by `ant auth login`."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    anthropic_api_key: SecretStr | None = None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--max-cost-usd", help="stop before spending more than this")
    parser.addoption("--repeats", type=int, default=1, help="how often to ask each question")


def pytest_configure(config: pytest.Config) -> None:
    try:
        limit = Decimal(config.getoption("--max-cost-usd") or 0)
    except InvalidOperation:
        limit = Decimal(0)
    if not limit.is_finite() or limit <= 0:
        raise pytest.UsageError(
            "These checks use the real Claude API and cost money. Set a limit: --max-cost-usd 1"
        )


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "attempt" in metafunc.fixturenames:
        metafunc.parametrize("attempt", range(1, metafunc.config.getoption("--repeats") + 1))


@pytest.fixture
def claude(auth: Auth, request: pytest.FixtureRequest) -> Auth:  # noqa: F811
    """The app, answering with the real Claude and stopping at the limit given."""
    limit = Decimal(request.config.getoption("--max-cost-usd"))
    settings = auth.app.state.settings = auth.app.state.settings.model_copy(
        # The platform's total covers the whole run, because the database starts empty.
        update={"llm_daily_spend_limit_usd": limit, "llm_tenant_daily_spend_limit_usd": limit}
    )
    key = Key().anthropic_api_key
    auth.app.state.resources.model = ClaudeModel.connect(
        key.get_secret_value() if key else None,
        model=settings.llm_model_chat,
        effort=settings.llm_effort_chat,
    )
    return auth


@pytest.fixture(scope="session")
def report() -> Path:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("# What Claude said\n")
    return REPORT


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if spent:
        terminalreporter.write_line(f"Counted cost: ${sum(spent) / 1_000_000:.2f}")
        terminalreporter.write_line(f"Replies to read: {REPORT.relative_to(REPO_ROOT)}")
