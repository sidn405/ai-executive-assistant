"""Run with: uv run python -m tests.load --minutes 1

It erases the test database first, so never run it together with pytest or the browser tests.
Nothing leaves this computer and nothing costs money. `docs/LOAD_TEST.md` explains the figures.
"""

import argparse
import asyncio
import os
import random
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from alembic import command
from sqlalchemy import NullPool, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.auth.sealed import new_key
from app.dependencies import Resources
from app.integrations.mock.mailer import DevOutboxMailer
from app.main import create_app
from app.services.spending import Limits
from app.workers.outbox import OutboxWorker
from tests.browser import ORIGIN, Auth
from tests.database import BACKEND, TestDatabaseSettings, alembic_config
from tests.load.history import plant_history
from tests.load.people import Callers, Owner, Owners, Seen, Site
from tests.load.settings import load_settings, pretend
from tests.phone import give_number, new_number
from tests.shop import create, sign_up

BUSINESSES = 10
LOOKING = 5  # owners reading pages at the same time
HALF, MOST = 1.5, 2.5  # seconds: the targets for half and for 95% of replies
SLOWEST_PAGE = 1.0


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--callers", type=int, default=20)
    parser.add_argument("--minutes", type=float, default=1)
    parser.add_argument("--claude-seconds", type=float, default=0.6, help="an assumption")
    parser.add_argument("--worker", choices=["own", "in-api"], default="own")
    return parser.parse_args()


async def businesses(outbox: Path) -> list[Owner]:
    """Real accounts and businesses, made as people make them. The first has years of records."""
    app = create_app(load_settings())
    async with app.router.lifespan_context(app):
        resources: Resources = app.state.resources
        assert resources.database
        worker = OutboxWorker(
            resources.database,
            DevOutboxMailer(outbox),
            ORIGIN,
            lambda: resources.model,
            Limits.from_settings(app.state.settings),
        )
        auth = Auth(app, worker, outbox)
        owners = []
        for _ in range(BUSINESSES):
            http = await sign_up(auth)
            http.headers["X-Test-IP"] = f"10.9.{random.randrange(256)}.1"
            tenant_id = (await create(http)).json()["id"]
            http.headers["X-Tenant-Id"] = tenant_id
            number = new_number()
            await give_number(resources.database, tenant_id, number)
            me = (await http.get("auth/me")).json()
            email = me.get("email") or me["user"]["email"]
            owners.append(Owner(dict(http.cookies), tenant_id, email, number))
            await http.aclose()
        await plant_history(resources.database, owners[0].tenant_id)
    return owners


def start(module: str, env: dict[str, str], log: Path) -> subprocess.Popen[bytes]:
    with log.open("wb") as output:
        return subprocess.Popen(  # noqa: S603 - our own modules
            [sys.executable, "-m", module], cwd=BACKEND, env=env, stdout=output
        )


def used(process: subprocess.Popen[bytes]) -> tuple[float, float]:
    """Processor seconds so far, and megabytes of memory."""
    shown = subprocess.run(  # noqa: S603 - only a process id
        ["/bin/ps", "-o", "time=,rss=", "-p", str(process.pid)], capture_output=True, text=True
    ).stdout.split()
    *hours, minutes, seconds = shown[0].replace("-", ":").split(":")
    whole = sum(float(h) * 3600 for h in hours[-1:]) + float(minutes) * 60 + float(seconds)
    return whole, int(shown[1]) / 1024


async def take_stock(owner_url: str) -> None:
    """As PostgreSQL does by itself within minutes of so many new records."""
    engine = create_async_engine(owner_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(text("ANALYZE"))
    await engine.dispose()


async def jobs_left(database_url: str) -> dict[str, int]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT status, count(*) FROM outbox_events GROUP BY status")
        )
        found = {status: count for status, count in rows}
    await engine.dispose()
    return found


def figures(values: list[float]) -> str:
    if len(values) < 2:
        return f"{len(values)} measured"
    p95 = statistics.quantiles(values, n=20, method="inclusive")[18]
    return (
        f"half within {statistics.median(values):.3f} s, 95% within {p95:.3f} s, "
        f"slowest {max(values):.3f} s ({len(values)} measured)"
    )


def report(seen: Seen, args: argparse.Namespace) -> bool:
    turns = seen.turns
    total, own = [t.total for t in turns], [t.total - t.claude for t in turns]
    print(f"Calls: {seen.calls}, most at once {seen.most_at_once}")
    print(f"First ring answered: {figures(seen.answers)}")
    print(f"Added by the site to each reply: {figures(own)}")
    print(f"Whole reply, Claude taking about {args.claude_seconds} s a step: {figures(total)}")
    print(f"Heard 'One moment': {seen.held}. Sent to the message-taker: {seen.fell_back}")
    print(f"An email behind the other jobs left after: {figures(seen.emails)}")
    print("Slowest pages:")
    worst = sorted(seen.pages.items(), key=lambda page: -max(page[1]))
    for path, values in worst[:8]:
        print(f"  {path}: {figures(values)}")
    if seen.failures:
        print("FAILURES:", dict(seen.failures))
    p95 = statistics.quantiles(total, n=20, method="inclusive")[18] if len(total) > 1 else 99
    checks = {
        f"{args.callers} calls at once": seen.most_at_once == args.callers,
        f"half of replies within {HALF} s": statistics.median(total or [99]) < HALF,
        f"95% of replies within {MOST} s": p95 < MOST,
        f"every page within {SLOWEST_PAGE} s": max(map(max, seen.pages.values())) < SLOWEST_PAGE,
        "nothing failed": not seen.failures and not seen.fell_back,
    }
    for name, passed in checks.items():
        print("PASS" if passed else "MISSED", name)
    return all(checks.values())


async def main() -> bool:
    args = arguments()
    databases = TestDatabaseSettings()
    config = alembic_config(databases.owner_url)
    await asyncio.to_thread(command.downgrade, config, "base")
    await asyncio.to_thread(command.upgrade, config, "head")
    folder = Path(tempfile.mkdtemp(prefix="load-"))
    outbox = folder / "outbox"
    outbox.mkdir()
    port, key = random.randrange(20_000, 40_000), secrets.token_hex(16)
    os.environ |= {
        "LOAD_KEY": key,
        "LOAD_SEAL_KEY": new_key(),
        "LOAD_OUTBOX": str(outbox),
        "LOAD_PORT": str(port),
        "LOAD_CLAUDE_SECONDS": str(args.claude_seconds),
        "LOAD_WORKER": args.worker,
    }
    pretend()
    owners = await businesses(outbox)
    await take_stock(databases.owner_url)
    env = dict(os.environ)
    processes = {"site": start("tests.load.server", env, folder / "site.log")}
    if args.worker == "own":
        processes["jobs"] = start("tests.load.worker", env, folder / "jobs.log")
    print(f"Logs in {folder}")
    try:
        site, seen = Site(port, key), Seen()
        await site.ready()
        before = {name: used(process) for name, process in processes.items()}
        began, until = time.monotonic(), time.monotonic() + args.minutes * 60
        callers = Callers(site, owners, seen, until)
        looking = Owners(site, owners, seen, until, outbox)
        paths = await looking.paths()
        await asyncio.gather(
            callers.run(args.callers),
            *(looking.look(owners[n % 2], paths) for n in range(LOOKING)),
            looking.forget_passwords(every=max(5.0, args.minutes * 60 / 36)),
        )
        for name, process in processes.items():
            if process.poll() is not None:
                seen.failures[f"{name} stopped"] += 1
                continue
            seconds, memory = used(process)
            share = (seconds - before[name][0]) / (time.monotonic() - began)
            print(
                f"{name}: {share:.0%} of one processor, memory {before[name][1]:.0f} MB "
                f"at first, {memory:.0f} MB at the end"
            )
        print("Background jobs:", await jobs_left(databases.owner_url))
        await site.client.aclose()
        return report(seen, args)
    finally:
        for process in processes.values():
            process.terminate()
        for process in processes.values():
            process.wait(20)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
