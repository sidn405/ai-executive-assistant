"""Makes one encrypted copy of the database and sends it away. Run with: python -m backups

Nothing readable is written to disk or sent: the copy is encrypted as it is made, to a public key.
The matching secret key is the owner's, and is not on the server.
"""

import asyncio
import json
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from uuid import uuid4

import httpx
from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings
from sqlalchemy import URL, make_url

from app.integrations.sentry import Sentry
from backups.postgres import connect, environment, fingerprint, program
from backups.storage import Storage


def classic_key(value: str) -> str:
    # Debian's age is too old for the longer kind that newer versions make unless told not to.
    if not re.fullmatch(r"age1[02-9ac-hj-np-z]{58}", value):
        raise ValueError("use the public key, starting age1, made with: age-keygen -pq=false")
    return value


class BackupSettings(BaseSettings):
    backup_database_url: SecretStr  # the read-only vea_backup login
    backup_public_key: Annotated[str, AfterValidator(classic_key)]
    backup_storage_url: str = Field(pattern=r"^https://[a-z0-9.-]+$")
    backup_bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    backup_access_key_id: str = Field(min_length=1)
    backup_secret_access_key: SecretStr = Field(min_length=1)
    sentry_dsn: SecretStr | None = None  # to be told when a night's backup fails or doesn't run

    model_config = {"hide_input_in_errors": True}


def encrypt(source: list[str], env: dict[str, str], public_key: str, target: Path) -> None:
    """What `source` prints, encrypted. Fails unless both programs finish cleanly, so half a
    backup is never sent."""
    with subprocess.Popen(source, env=env, stdout=subprocess.PIPE) as making:  # noqa: S603
        sealed = subprocess.run(  # noqa: S603
            [program("age"), "--encrypt", "--recipient", public_key, "--output", str(target)],
            stdin=making.stdout,
            check=False,
        )
    if making.returncode or sealed.returncode:
        raise SystemExit("The backup could not be made. Nothing was sent.")


async def make(url: URL, public_key: str, folder: Path) -> dict[str, list[str]]:
    """Writes database.dump.age and contents.json.age: the copy, and what a restored one must
    hold. Both see the database at the same moment, while it stays in use."""
    connection = await connect(url)
    try:
        async with connection.transaction(isolation="repeatable_read", readonly=True):
            snapshot = await connection.fetchval("SELECT pg_export_snapshot()")
            contents = await fingerprint(connection)
            if not contents:
                raise SystemExit("The database has no tables. Nothing was sent.")
            await asyncio.to_thread(
                encrypt,
                [program("pg_dump"), "--format=custom", f"--snapshot={snapshot}"],
                environment(url),
                public_key,
                folder / "database.dump.age",
            )
    finally:
        await connection.close()
    subprocess.run(  # noqa: ASYNC221, S603 - tiny, and nothing else is running
        [
            program("age"),
            "--encrypt",
            "--recipient",
            public_key,
            "--output",
            str(folder / "contents.json.age"),
        ],
        input=json.dumps(contents).encode(),
        check=True,
    )
    return contents


# The same time as the service's schedule. Sentry emails if no backup has started an hour later.
MONITOR = "nightly-backup"
SCHEDULE = {
    "schedule": {"type": "crontab", "value": "0 8 * * *"},
    "timezone": "UTC",
    "checkin_margin": 60,
    "max_runtime": 30,
}


def main() -> None:
    settings = BackupSettings()
    if settings.sentry_dsn is None:
        back_up(settings)
        return
    run = uuid4().hex
    with Sentry(settings.sentry_dsn.get_secret_value()) as sentry:
        # Whether Sentry answers makes no difference to the backup.
        sentry.check_in(MONITOR, "in_progress", run, SCHEDULE)
        try:
            back_up(settings)
        except BaseException:
            sentry.check_in(MONITOR, "error", run, SCHEDULE)
            raise
        if not sentry.check_in(MONITOR, "ok", run, SCHEDULE):
            print("The backup is saved, but Sentry could not be told.")


def back_up(settings: BackupSettings) -> None:
    started = time.monotonic()
    name = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    url = make_url(settings.backup_database_url.get_secret_value())
    with TemporaryDirectory() as temporary, httpx.Client(timeout=300) as client:
        folder = Path(temporary)
        contents = asyncio.run(make(url, settings.backup_public_key, folder))
        storage = Storage(
            client,
            endpoint=settings.backup_storage_url,
            bucket=settings.backup_bucket,
            access_key=settings.backup_access_key_id,
            secret_key=settings.backup_secret_access_key.get_secret_value(),
        )
        size = 0
        # The list goes last: a folder that has it is complete.
        for file in ("database.dump.age", "contents.json.age"):
            storage.save(folder / file, f"{name}/{file}")
            size += (folder / file).stat().st_size
    seconds = time.monotonic() - started
    print(f"Backup {name} saved: {len(contents)} tables, {size:,} bytes, {seconds:.0f} s.")


if __name__ == "__main__":
    main()
