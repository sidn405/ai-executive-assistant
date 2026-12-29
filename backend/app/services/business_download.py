"""Everything a business has, as one zip file: a spreadsheet for each kind of record, and the files
it uploaded.

The tables come from the models, so a new one is included unless it is named in LEFT_OUT, and a test
says so. Row-level security limits every query to the business the session is open for.
"""

import asyncio
import csv
import io
import json
import re
import zipfile
from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from tempfile import SpooledTemporaryFile
from typing import IO, Any

from sqlalchemy import ColumnElement, LargeBinary, Table, case, select

from app.auth.tenancy import Access
from app.models import (
    BusinessProfile,
    DocumentSettings,
    KnowledgeDocument,
    Membership,
    Newsletter,
    User,
)
from app.models.base import Base
from app.services import audit

# Not the business's records, or of no use anywhere else.
LEFT_OUT = {
    "calendar_busy_times": "copied from the owner's own calendar, and copied again all the time",
    "calendar_event_links": "how appointments match events in that calendar",
    "knowledge_chunks": "passages of the documents, which are in it whole",
    "outbox_events": "work waiting to be done",
    "payment_links": "each opens an invoice to anyone who has it",
    "tenant_spend": "what the business costs the site",
    "usage_events": "what the business costs the site",
}
# Anything that signs in, or opens something without signing in; and columns only the app uses.
HIDDEN = {
    "calendar_connections": {"credentials", "sync_lease_until"},
    "conversations": {"busy_until"},
    "faqs": {"search"},
    "invitations": {"token_hash"},
    "newsletter_subscriptions": {"token"},
    "newsletters": {"files_token"},
    "owner_lines": {"pin_hash", "wrong_tries"},
    "quickbooks_connections": {"credentials", "lease_until"},
    "zapier_connections": {"key_hash"},
    "zapier_hooks": {"target_url"},
}
ROWS = 500
IN_MEMORY = 8 * 1024 * 1024
README = """Everything {business} has here, as of {at} (UTC).

Each .csv file opens in a spreadsheet program. Every row has an id, and columns ending in _id say
which row of another file it belongs to. team.csv says who the people are. Quotes and invoices are
in billing_documents.csv, and what is on them in document_lines.csv.

- Amounts in columns ending in _cents, and price_minor and minimum_minor, are in cents.
- Tax rates in columns ending in _bp are in hundredths of a percent: 825 is 8.25%.
- Times are in UTC. Dates and opening hours are the business's own.
- What was said in calls and chats is in messages.csv.
- Cells that begin with a character a spreadsheet would run as a formula start with an
  apostrophe.

The files folder holds the documents, logo and newsletter pictures that were uploaded.

Passwords, PINs, sign-ins to other services and the addresses of private links are left out. So are
the appointments copied from connected calendars, which are still in those calendars.
"""
FORMULA = re.compile(r"[=+\-@\t\r]")
PHONE_OR_NUMBER = re.compile(r"[+-]?[\d.]+")


def tables() -> list[Table]:
    return [
        table
        for table in Base.metadata.sorted_tables
        if "tenant_id" in table.columns and table.name not in LEFT_OUT
    ]


def columns(table: Table) -> list[ColumnElement[Any]]:
    hidden = HIDDEN.get(table.name, set()) | {"tenant_id"}
    return [
        c for c in table.columns if c.name not in hidden and not isinstance(c.type, LargeBinary)
    ]


def cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | Decimal | date | time):
        return str(value)
    text = (
        json.dumps(value, ensure_ascii=False, default=str)
        if isinstance(value, dict | list)
        else str(value)
    )
    # Callers and customers write some of this. A spreadsheet must show it, never run it.
    return f"'{text}" if FORMULA.match(text) and not PHONE_OR_NUMBER.fullmatch(text) else text


def _lines(rows: Iterable[Iterable[object]]) -> bytes:
    text = io.StringIO()
    csv.writer(text).writerows([cell(value) for value in row] for row in rows)
    return text.getvalue().encode()


def _safe(name: str) -> str:
    """A file name that can't leave the folder it is unpacked into."""
    last = re.split(r"[/\\]", name)[-1]
    return re.sub(r"[^\w .()-]", "_", last).strip(" .")[-100:] or "file"


async def download(access: Access) -> IO[bytes]:
    """The zip file, from its start. The caller closes it, which deletes it."""
    file: IO[bytes] = SpooledTemporaryFile(max_size=IN_MEMORY)
    try:
        with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
            await _write(access, archive)
    except BaseException:
        file.close()
        raise
    file.seek(0)
    audit.record(access, "business.download", target=access.tenant_id)
    return file


async def _write(access: Access, archive: zipfile.ZipFile) -> None:
    session = access.session
    name = await session.scalar(select(BusinessProfile.display_name))
    now = datetime.now(UTC)
    archive.writestr(
        "README.txt", README.format(business=name or "the business", at=f"{now:%Y-%m-%d %H:%M}")
    )
    people = await session.execute(
        select(User.id, User.full_name, User.email, Membership.role, Membership.created_at)
        .join(Membership, Membership.user_id == User.id)
        .order_by(Membership.created_at)
    )
    archive.writestr(
        "team.csv", _lines([("user_id", "full_name", "email", "role", "since"), *people.all()])
    )
    for table in tables():
        wanted = columns(table)
        if table.name == "audit_log":  # the site operator's reasons are the operator's own
            told = case((table.c.actor_type != "platform_admin", table.c.changes))
            wanted = [told.label("changes") if c.name == "changes" else c for c in wanted]
        rows = await session.stream(
            select(*wanted).order_by(table.c.created_at, table.c.id),
            execution_options={"yield_per": ROWS},
        )
        with archive.open(f"{table.name}.csv", "w") as sheet:
            sheet.write(_lines([[c.name for c in wanted]]))
            async for part in rows.partitions(ROWS):
                # In a thread: compressing would hold up every call being answered.
                await asyncio.to_thread(sheet.write, _lines(part))
    await _files(access, archive)


async def _files(access: Access, archive: zipfile.ZipFile) -> None:
    session = access.session

    async def add(path: str, content: bytes | None) -> None:
        if content:
            await asyncio.to_thread(archive.writestr, f"files/{path}", content)

    logo = await session.scalar(select(DocumentSettings.logo))
    await add(f"logo.{_kind(logo)}", logo)
    # One at a time: each can be many megabytes.
    for document_id, filename in (
        await session.execute(select(KnowledgeDocument.id, KnowledgeDocument.filename))
    ).all():
        content = await session.scalar(
            select(KnowledgeDocument.content).where(KnowledgeDocument.id == document_id)
        )
        await add(f"documents/{document_id} {_safe(filename)}", content)
    for newsletter_id in (
        await session.scalars(select(Newsletter.id).where(Newsletter.picture.is_not(None)))
    ).all():
        content = await session.scalar(
            select(Newsletter.picture).where(Newsletter.id == newsletter_id)
        )
        await add(f"newsletter pictures/{newsletter_id}.{_kind(content)}", content)


def _kind(content: bytes | None) -> str:
    return "png" if (content or b"").startswith(b"\x89PNG") else "jpg"
