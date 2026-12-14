"""A real PostgreSQL test database. Mocks cannot prove that isolation works."""

from pathlib import Path

from alembic.config import Config
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from app.config import REPO_ROOT

BACKEND = Path(__file__).resolve().parents[1]


class TestDatabaseSettings(BaseSettings):
    __test__ = False  # not a test class, despite the name
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", extra="ignore", hide_input_in_errors=True
    )

    test_database_url: SecretStr
    test_migration_database_url: SecretStr
    redis_url: SecretStr  # tests use random keys that expire, so nothing is overwritten

    @property
    def app_url(self) -> str:
        return only_test_database(self.test_database_url.get_secret_value())

    @property
    def owner_url(self) -> str:
        return only_test_database(self.test_migration_database_url.get_secret_value())


def only_test_database(url: str) -> str:
    """Tests drop every table, so refuse anything not clearly named as a test database."""
    if not (make_url(url).database or "").endswith("_test"):
        raise RuntimeError("Test database names must end in _test")
    return url


def alembic_config(owner_url: str) -> Config:
    config = Config(BACKEND / "alembic.ini")
    config.attributes["database_url"] = owner_url
    return config
