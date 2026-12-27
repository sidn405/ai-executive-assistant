"""Prepares a deployed database, then migrates it. Run with: python -m migrations.release

Runs as its own service, because it holds the administrator and owner passwords. The service
that answers the public is given only the restricted `vea_app` login. Safe to run repeatedly.
"""

import asyncio
import re
from pathlib import Path
from typing import Annotated, Any

import asyncpg  # type: ignore[import-untyped]
from alembic import command
from alembic.config import Config
from pydantic import AfterValidator, SecretStr
from pydantic_settings import BaseSettings
from sqlalchemy import URL, make_url

DATABASE = "vea"
MINIMUM_VERSION = 18  # uuidv7()


def hex_only(value: SecretStr) -> SecretStr:
    # ALTER ROLE cannot take the password as a parameter, so nothing else may reach it.
    if not re.fullmatch(r"[0-9a-f]{32,}", value.get_secret_value()):
        raise ValueError("use at least 32 characters, 0-9 and a-f only (openssl rand -hex 24)")
    return value


RolePassword = Annotated[SecretStr, AfterValidator(hex_only)]


class ReleaseSettings(BaseSettings):
    admin_database_url: SecretStr
    vea_owner_password: RolePassword
    vea_app_password: RolePassword
    vea_backup_password: RolePassword | None = None  # once backups are set up (docs/BACKUPS.md)

    model_config = {"hide_input_in_errors": True}


async def allow_backups(connection: Any, password: SecretStr, database: str) -> None:
    """A login that reads every table past row-level security, and can change nothing. Only the
    backup service has it: the app never does."""
    if not await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = 'vea_backup'"):
        await connection.execute("CREATE ROLE vea_backup")
    await connection.execute(
        "ALTER ROLE vea_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
        f"BYPASSRLS PASSWORD '{password.get_secret_value()}'"
    )
    await connection.execute("ALTER ROLE vea_backup SET default_transaction_read_only = on")
    await connection.execute("GRANT pg_read_all_data TO vea_backup")
    await connection.execute(f"GRANT CONNECT ON DATABASE {database} TO vea_backup")


async def prepare(admin: URL, settings: ReleaseSettings) -> None:
    connection = await asyncpg.connect(
        host=admin.host,
        port=admin.port or 5432,
        user=admin.username,
        password=admin.password,
        database=admin.database,
    )
    try:
        if connection.get_server_version().major < MINIMUM_VERSION:
            raise SystemExit(f"PostgreSQL {MINIMUM_VERSION} or newer is required.")
        await connection.execute("SET log_statement = 'none'")
        await connection.execute("SET log_min_error_statement = 'panic'")
        for role, password in (
            ("vea_owner", settings.vea_owner_password),
            ("vea_app", settings.vea_app_password),
        ):
            if not await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                await connection.execute(f"CREATE ROLE {role}")
            await connection.execute(
                f"ALTER ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                f"NOBYPASSRLS PASSWORD '{password.get_secret_value()}'"
            )
        exists = await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DATABASE)
        if not exists:
            await connection.execute(f"CREATE DATABASE {DATABASE} OWNER vea_owner")
        await connection.execute(f"REVOKE ALL ON DATABASE {DATABASE} FROM PUBLIC")
        await connection.execute(f"GRANT CONNECT ON DATABASE {DATABASE} TO vea_app")
        if settings.vea_backup_password is not None:
            await allow_backups(connection, settings.vea_backup_password, DATABASE)
    finally:
        await connection.close()


def main() -> None:
    settings = ReleaseSettings()
    admin = make_url(settings.admin_database_url.get_secret_value())
    asyncio.run(prepare(admin, settings))

    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    config.attributes["database_url"] = admin.set(
        drivername="postgresql+asyncpg",
        username="vea_owner",
        password=settings.vea_owner_password.get_secret_value(),
        database=DATABASE,
        query={},
    )
    command.upgrade(config, "head")
    print("Database is ready.")


if __name__ == "__main__":
    main()
