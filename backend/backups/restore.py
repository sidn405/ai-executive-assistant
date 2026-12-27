"""Brings a backup back into a new database, and checks it. Run with:

    python -m backups.restore FOLDER --key KEYFILE [--name vea_restored]

FOLDER holds the two files of one backup. It never touches a database that exists. The server is
this computer's unless RESTORE_SERVER_URL names another, with an administrator's login.
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import URL, make_url

from backups.postgres import connect, environment, fingerprint, program

ROLES = ("vea_owner", "vea_app")


async def create(server: URL, name: str) -> None:
    connection = await connect(server)
    try:
        for role in ROLES:
            if not await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                raise SystemExit(f"The server has no {role} login yet. See docs/BACKUPS.md.")
        if await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            raise SystemExit(f"A database called {name} exists. Choose another --name.")
        await connection.execute(f"CREATE DATABASE {name} OWNER vea_owner TEMPLATE template0")
        await connection.execute(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        await connection.execute(f"GRANT CONNECT ON DATABASE {name} TO vea_app")
    finally:
        await connection.close()


async def differences(database: URL, expected: dict[str, list[str]]) -> list[str]:
    connection = await connect(database)
    try:
        found = await fingerprint(connection)
        waiting = await connection.fetch(
            "SELECT kind, count(*) FROM outbox_events WHERE status IN ('pending', 'processing')"
            " GROUP BY kind ORDER BY kind"
        )
    finally:
        await connection.close()
    for kind, count in waiting:
        print(f"Waiting to be done when the app starts: {kind} ({count})")
    return sorted(t for t in expected.keys() | found.keys() if expected.get(t) != found.get(t))


def restore(folder: Path, key: Path, name: str, server: URL) -> int:
    started = time.monotonic()
    age = [program("age"), "--decrypt", "--identity", str(key)]
    # First, so that a wrong key or a damaged file stops everything before a database is made.
    listed = subprocess.run(  # noqa: S603
        [*age, str(folder / "contents.json.age")], stdout=subprocess.PIPE, check=False
    )
    if listed.returncode:
        raise SystemExit("The backup can't be opened with this key, or is damaged.")
    expected: dict[str, list[str]] = json.loads(listed.stdout)
    asyncio.run(create(server, name))
    database = server.set(database=name)
    with subprocess.Popen(  # noqa: S603
        [*age, str(folder / "database.dump.age")], stdout=subprocess.PIPE
    ) as opening:
        restored = subprocess.run(  # noqa: S603
            [program("pg_restore"), "--exit-on-error", f"--dbname={name}"],
            env=environment(database),
            stdin=opening.stdout,
            check=False,
        )
    if opening.returncode or restored.returncode:
        raise SystemExit(f"The restore failed. {name} is incomplete: delete it.")
    different = asyncio.run(differences(database, expected))
    seconds = time.monotonic() - started
    rows = sum(int(count) for count, _ in expected.values())
    if different:
        print(f"NOT THE SAME as when it was made: {', '.join(different)}", file=sys.stderr)
        return 1
    print(
        f"Restored to {name}, the same as when it was made: "
        f"{len(expected)} tables, {rows:,} rows, {seconds:.0f} s."
    )
    return 0


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m backups.restore")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--name", default="vea_restored")
    given = parser.parse_args(arguments)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", given.name):
        parser.error("--name takes small letters, digits and _ only")
    server = make_url(os.environ.get("RESTORE_SERVER_URL") or "postgresql:///postgres")
    return restore(given.folder, given.key, given.name, server)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
