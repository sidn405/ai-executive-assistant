"""Reads the text of a PDF, page by page, in a separate short-lived process.

A PDF can be made to hang a reader or use a great deal of memory. Reading it in its own process,
with a time limit and a memory limit, means a bad file fails on its own: it can't stall the
server or take it down. Only the text comes back."""

import asyncio
import json
import sys

MAX_PAGES = 500
MAX_CHARACTERS = 2_000_000
TIME_LIMIT_SECONDS = 30


class UnreadablePdf(ValueError):
    """The message is safe to show the owner."""


async def read_pages(data: bytes) -> list[str]:
    """The text of each page, in order. An empty string for a page with no text."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-E",  # ignores PYTHON* settings in the environment
        "-s",  # and the user's own packages; the app's folder (cwd) is the only one added
        "-m",
        "app.integrations.pypdf.reader",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd=_root(),
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), TIME_LIMIT_SECONDS)
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise UnreadablePdf("This PDF took too long to read.") from error
    try:
        result = json.loads(output)
    except ValueError:
        result = {"error": "unreadable"}
    if process.returncode != 0 or "error" in result:
        raise UnreadablePdf(MESSAGES.get(result.get("error"), MESSAGES["unreadable"]))
    pages = result["pages"]
    if not isinstance(pages, list) or not all(isinstance(page, str) for page in pages):
        raise UnreadablePdf(MESSAGES["unreadable"])
    return pages


MESSAGES = {
    "unreadable": "This PDF couldn't be read. Try saving it again as a PDF, or upload its text.",
    "encrypted": "This PDF has a password. Save a copy without one and upload that.",
    "too_many_pages": f"This PDF has more than {MAX_PAGES} pages.",
    "too_much_text": f"This PDF has more than {MAX_CHARACTERS:,} characters of text.",
}


def _root() -> str:
    from pathlib import Path

    return str(Path(__file__).resolve().parents[3])
