"""PostgreSQL's own backup programs, and a fingerprint of what a database holds."""

import os
import shutil
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy import URL

MAJOR = 18  # pg_dump must not be older than the server

# A table's rows as text must not depend on the connection that reads them.
PLAIN = {
    "timezone": "UTC",
    "datestyle": "ISO, YMD",
    "intervalstyle": "postgres",
    "extra_float_digits": "1",
    "bytea_output": "hex",
}


def program(name: str) -> str:
    """Debian keeps each version in its own folder; elsewhere the one on the PATH is used."""
    debian = Path(f"/usr/lib/postgresql/{MAJOR}/bin/{name}")
    found = str(debian) if debian.exists() else shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} is not installed.")
    return found


def environment(url: URL) -> dict[str, str]:
    """For pg_dump and pg_restore. The password goes here, never on a command line."""
    wanted = {
        "PGHOST": url.host,
        "PGPORT": str(url.port) if url.port else None,
        "PGUSER": url.username,
        "PGPASSWORD": str(url.password) if url.password else None,
        "PGDATABASE": url.database,
    }
    return os.environ | {key: value for key, value in wanted.items() if value}


async def connect(url: URL) -> Any:
    return await asyncpg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        database=url.database,
        server_settings=PLAIN,
    )


async def fingerprint(connection: Any) -> dict[str, list[str]]:
    """For each table, how many rows it has and a sum over what they say, whatever their order."""
    tables = await connection.fetch(
        """
        SELECT format('%I.%I', n.nspname, c.relname) AS name
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
        ORDER BY 1
        """
    )
    found = {}
    for (table,) in tables:
        # The name comes from the database's own catalogue, quoted by it.
        row = await connection.fetchrow(
            f"SELECT count(*), coalesce(sum(hashtextextended(t::text, 0)), 0) FROM {table} t"  # noqa: S608
        )
        found[table] = [str(row[0]), str(row[1])]
    return found
