"""What the two server processes of the load test share. Nothing in it leaves this computer."""

import os
from pathlib import Path

from pydantic import SecretStr

from app import dependencies
from app.config import REPO_ROOT, Settings
from app.integrations.twilio.calls import TwilioCalls
from tests.browser import ORIGIN
from tests.database import TestDatabaseSettings
from tests.load.paced import PacedModel

ACCOUNT = "AC" + "0" * 32
ADDRESS_HEADER = "X-Test-IP"


def load_settings(*, worker_in_api: bool = False) -> Settings:
    databases = TestDatabaseSettings()
    return Settings(
        _env_file=None,
        app_env="test",
        public_app_url=ORIGIN,
        database_url=SecretStr(databases.app_url),
        redis_url=databases.redis_url,
        calendar_credentials_key=SecretStr(os.environ["LOAD_SEAL_KEY"]),
        llm_daily_spend_limit_usd=1_000_000,
        llm_tenant_daily_spend_limit_usd=100_000,
        worker_in_api=worker_in_api,
        dev_outbox_dir=Path(os.environ["LOAD_OUTBOX"]),
        web_dir=REPO_ROOT / "frontend" / "dist",
        client_ip_header=ADDRESS_HEADER,
    )


def practice_line(key: str) -> TwilioCalls:
    """The mock, with a key the pretend callers know too."""
    return TwilioCalls(ACCOUNT, key, name="mock")


def pretend() -> None:
    """In place of the two providers that a call waits for."""
    line = practice_line(os.environ["LOAD_KEY"])
    model = PacedModel(float(os.environ["LOAD_CLAUDE_SECONDS"]))
    dependencies.build_calls = lambda settings: line
    dependencies.build_model = lambda settings: model
