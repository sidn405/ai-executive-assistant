"""A real backup and a real restore, between databases made for it. Only the storage is pretend."""

import asyncio
import hashlib
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import httpx
import pytest
from alembic import command
from pydantic import SecretStr, ValidationError
from sqlalchemy import URL, make_url

from backups import __main__ as backups
from backups.postgres import connect, fingerprint
from backups.restore import main as restore
from backups.storage import Storage, signature
from migrations.release import allow_backups
from tests.database import TestDatabaseSettings, alembic_config

SERVER = make_url("postgresql:///postgres")  # an administrator's login: PGHOST and so on apply
SOURCE, COPY = "vea_backup_test", "vea_restored_test"
PASSWORD = "0123456789abcdef" * 3
SECRET = "Bright Harbor Cleaning"


async def drop(name: str) -> None:
    connection = await connect(SERVER)
    try:
        await connection.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    finally:
        await connection.close()


@pytest.fixture
async def source(database_settings: TestDatabaseSettings) -> AsyncIterator[URL]:
    """A database with this version's tables, two businesses and a waiting job. Gives the login
    that backups use."""
    for name in (SOURCE, COPY):
        await drop(name)
    connection = await connect(SERVER)
    try:
        await connection.execute(f"CREATE DATABASE {SOURCE} OWNER vea_owner")
        await connection.execute(f"REVOKE ALL ON DATABASE {SOURCE} FROM PUBLIC")
        await connection.execute(f"GRANT CONNECT ON DATABASE {SOURCE} TO vea_app")
        await allow_backups(connection, SecretStr(PASSWORD), SOURCE)
    finally:
        await connection.close()
    owner = make_url(database_settings.owner_url).set(database=SOURCE)
    config = alembic_config(owner.render_as_string(hide_password=False))
    await asyncio.to_thread(command.upgrade, config, "head")
    connection = await connect(SERVER.set(database=SOURCE))
    try:
        await connection.execute("INSERT INTO tenants (name) VALUES ($1), ('Other')", SECRET)
        await connection.execute(
            "INSERT INTO outbox_events (kind, payload, dedupe_key) VALUES ('email', '{}', 'a')"
        )
    finally:
        await connection.close()
    yield make_url(database_settings.app_url).set(
        drivername="postgresql", username="vea_backup", password=PASSWORD, database=SOURCE
    )
    for name in (SOURCE, COPY):
        await drop(name)
    # Its password is in this file, and it can read past row-level security.
    connection = await connect(SERVER)
    try:
        await connection.execute("DROP ROLE vea_backup")
    finally:
        await connection.close()


def new_key(folder: Path, name: str = "key.txt") -> tuple[Path, str]:
    file = folder / name
    age_keygen = shutil.which("age-keygen")
    assert age_keygen
    # Newer versions make a longer kind unless told not to. Older ones don't know the option.
    for option in (["-pq=false"], []):
        made = subprocess.run(  # noqa: S603
            [age_keygen, *option, "-o", str(file)], capture_output=True, check=False
        )
        if made.returncode == 0:
            break
    return file, file.read_text().split("public key: ")[1].split()[0]


@pytest.fixture
def key(tmp_path: Path) -> tuple[Path, str]:
    return new_key(tmp_path)


async def test_a_restored_backup_is_the_same_and_still_keeps_businesses_apart(
    source: URL, key: tuple[Path, str], tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    contents = await backups.make(source, key[1], tmp_path)
    assert contents["public.tenants"][0] == "2"
    for file in ("database.dump.age", "contents.json.age"):
        sealed = (tmp_path / file).read_bytes()
        assert sealed.startswith(b"age-encryption.org/v1")
        assert SECRET.encode() not in sealed and b"tenants" not in sealed

    given = [str(tmp_path), "--key", str(key[0]), "--name", COPY]
    assert await asyncio.to_thread(restore, given) == 0
    said = capfd.readouterr().out
    assert "the same as when it was made" in said
    assert "email (1)" in said  # a job that would be done, perhaps again, once the app starts

    connection = await connect(SERVER.set(database=COPY))
    try:
        assert await fingerprint(connection) == contents
        await connection.execute("SET ROLE vea_app")
        assert await connection.fetchval("SELECT count(*) FROM tenants") == 0  # no business chosen
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY")
    finally:
        await connection.close()

    # Never over a database that exists, however it is asked.
    with pytest.raises(SystemExit, match="exists"):
        await asyncio.to_thread(restore, given)


async def test_a_copy_that_differs_is_reported(
    source: URL,
    key: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async def wrong(connection: Any) -> dict[str, list[str]]:
        found = await fingerprint(connection)
        # The same number of rows, one of them saying something else.
        return found | {"public.tenants": [found["public.tenants"][0], "1"]}

    monkeypatch.setattr(backups, "fingerprint", wrong)
    await backups.make(source, key[1], tmp_path)
    given = [str(tmp_path), "--key", str(key[0]), "--name", COPY]
    assert await asyncio.to_thread(restore, given) == 1
    assert "NOT THE SAME as when it was made: public.tenants" in capfd.readouterr().err


async def test_the_fingerprint_sees_a_changed_row(source: URL) -> None:
    connection = await connect(SERVER.set(database=SOURCE))
    try:
        before = await fingerprint(connection)
        await connection.execute("UPDATE tenants SET name = 'Changed' WHERE name = 'Other'")
        after = await fingerprint(connection)
    finally:
        await connection.close()
    assert [t for t in before if before[t] != after[t]] == ["public.tenants"]


async def test_the_wrong_key_or_a_damaged_copy_restores_nothing(
    source: URL, key: tuple[Path, str], tmp_path: Path
) -> None:
    await backups.make(source, key[1], tmp_path)
    other, _ = new_key(tmp_path, "other.txt")
    with pytest.raises(SystemExit, match="can't be opened"):
        await asyncio.to_thread(restore, [str(tmp_path), "--key", str(other), "--name", COPY])
    connection = await connect(SERVER)
    try:
        assert not await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", COPY)
    finally:
        await connection.close()
    dump = tmp_path / "database.dump.age"
    dump.write_bytes(dump.read_bytes()[:-100])
    with pytest.raises(SystemExit, match="incomplete"):
        await asyncio.to_thread(restore, [str(tmp_path), "--key", str(key[0]), "--name", COPY])


async def test_the_backup_login_reads_everything_and_changes_nothing(source: URL) -> None:
    connection = await connect(source)
    try:
        assert await connection.fetchval("SELECT count(*) FROM tenants") == 2
        with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
            await connection.execute("DELETE FROM tenants")
        await connection.execute("SET default_transaction_read_only = off")
        for statement in ("DELETE FROM tenants", "UPDATE tenants SET name = 'x'"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(statement)
    finally:
        await connection.close()


def test_half_a_backup_is_an_error(key: tuple[Path, str], tmp_path: Path) -> None:
    half = ["sh", "-c", "echo half; exit 1"]
    with pytest.raises(SystemExit, match="Nothing was sent"):
        backups.encrypt(half, {"PATH": "/bin:/usr/bin"}, key[1], tmp_path / "out")
    with pytest.raises(SystemExit, match="Nothing was sent"):
        backups.encrypt(["echo", "x"], {"PATH": "/bin:/usr/bin"}, "age1wrong", tmp_path / "out")


def test_signatures_match_the_published_example() -> None:
    """From AWS's own documentation of Signature Version 4, with its made-up keys."""
    payload = hashlib.sha256(b"Welcome to Amazon S3.").hexdigest()
    signed = signature(
        method="PUT",
        path="/test$file.text",
        headers={
            "host": "examplebucket.s3.amazonaws.com",
            "date": "Fri, 24 May 2013 00:00:00 GMT",
            "x-amz-content-sha256": payload,
            "x-amz-date": "20130524T000000Z",
            "x-amz-storage-class": "REDUCED_REDUNDANCY",
        },
        payload_hash=payload,
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
    )
    assert signed.endswith(
        "Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"
    )


def storage(answers: dict[str, httpx.Response], seen: list[httpx.Request]) -> Storage:
    def answer(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return answers[request.method]

    return Storage(
        httpx.Client(transport=httpx.MockTransport(answer)),
        endpoint="https://account.storage.example",
        bucket="copies",
        access_key="id",
        secret_key="not-a-real-key",
    )


def test_a_file_is_sent_whole_and_looked_for_afterwards(tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_bytes(b"sealed" * 500_000)
    size = {"content-length": str(file.stat().st_size)}
    seen: list[httpx.Request] = []
    storage({"PUT": httpx.Response(200), "HEAD": httpx.Response(200, headers=size)}, seen).save(
        file, "2026-12-27/file"
    )
    put, head = seen
    assert put.url == head.url == "https://account.storage.example/copies/2026-12-27/file"
    assert put.content == file.read_bytes()
    assert put.headers["content-length"] == size["content-length"]
    assert "transfer-encoding" not in put.headers  # the storage refuses chunks of unknown length
    assert put.headers["x-amz-content-sha256"] == hashlib.sha256(put.content).hexdigest()
    assert "not-a-real-key" not in str(put.headers)


@pytest.mark.parametrize(
    "answers",
    [
        {"PUT": httpx.Response(403)},
        {"PUT": httpx.Response(200), "HEAD": httpx.Response(404)},
        {"PUT": httpx.Response(200), "HEAD": httpx.Response(200, headers={"content-length": "1"})},
    ],
)
def test_a_file_that_did_not_arrive_is_an_error(
    answers: dict[str, httpx.Response], tmp_path: Path
) -> None:
    (tmp_path / "file").write_bytes(b"sealed")
    with pytest.raises(SystemExit):
        storage(answers, []).save(tmp_path / "file", "file")


async def test_the_whole_run_sends_the_list_last(
    source: URL,
    key: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(Storage, "save", lambda self, file, name: sent.append(name))
    for name, value in {
        "BACKUP_DATABASE_URL": source.render_as_string(hide_password=False),
        "BACKUP_PUBLIC_KEY": key[1],
        "BACKUP_STORAGE_URL": "https://account.storage.example",
        "BACKUP_BUCKET": "copies",
        "BACKUP_ACCESS_KEY_ID": "id",
        "BACKUP_SECRET_ACCESS_KEY": "not-a-real-key",
    }.items():
        monkeypatch.setenv(name, value)
    await asyncio.to_thread(backups.main)
    assert [name.split("/")[1] for name in sent] == ["database.dump.age", "contents.json.age"]
    said = capsys.readouterr().out
    assert said.startswith("Backup 20") and SECRET not in said and PASSWORD not in said


@pytest.mark.parametrize("wrong", ["AGE-SECRET-KEY-1" + "Q" * 58, "age1pq1" + "q" * 1952])
def test_only_a_public_key_the_server_can_use_is_accepted(
    wrong: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BACKUP_PUBLIC_KEY", wrong)
    with pytest.raises(ValidationError, match="age-keygen -pq=false") as caught:
        backups.BackupSettings()
    assert wrong not in str(caught.value)
