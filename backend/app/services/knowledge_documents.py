"""Documents the owner uploads for the assistant to answer from.

Each file is read once, on upload: its text is cleaned and split into passages of about a
paragraph, which Postgres searches by words. The file itself is kept so the owner can download
it. Everything read from a document is data for answering questions, never instructions."""

import asyncio
import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import TEXT, bindparam, cast, func, select, text
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import ARRAY, REAL, TSQUERY

from app.auth.tenancy import Access
from app.database import Database
from app.errors import AppError
from app.integrations.ports import Embedder, EmbeddingError
from app.integrations.pypdf import UnreadablePdf, read_pages
from app.models import KnowledgeChunk, KnowledgeDocument
from app.models.knowledge import MAX_FILE_BYTES
from app.services import audit

log = structlog.get_logger()

MAX_DOCUMENTS = 100
MAX_TOTAL_BYTES = 200_000_000
PASSAGE_TARGET = 900  # characters: about a paragraph, enough to answer from
PASSAGE_MAX = 1500
TEXT_TYPES = {".txt": "text/plain", ".md": "text/markdown", ".markdown": "text/markdown"}


@dataclass(frozen=True)
class Passage:
    page: int | None
    text: str


@dataclass(frozen=True)
class Prepared:
    """A file read and split, before anything is stored."""

    content_type: str
    page_count: int | None
    passages: list[Passage]
    heading: str | None = None  # a Markdown file's first "# " line, the natural title

    @property
    def character_count(self) -> int:
        return sum(len(passage.text) for passage in self.passages)


@dataclass(frozen=True)
class Hit:
    document_id: UUID
    title: str
    page: int | None
    text: str


async def prepare(filename: str, data: bytes) -> Prepared:
    """Reads a PDF, plain text or Markdown file. `422` with a plain reason for anything else."""
    if not data:
        raise AppError(422, "empty_file", "This file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise AppError(413, "file_too_large", "Files can be up to 10 MB.")
    if data.startswith(b"%PDF-"):
        try:
            pages = await read_pages(data)
        except UnreadablePdf as error:
            raise AppError(422, "unreadable_file", str(error)) from error
        prepared = Prepared(
            "application/pdf",
            len(pages),
            [p for number, page in enumerate(pages, 1) for p in split(page, page=number)],
        )
    else:
        suffix = PurePath(filename).suffix.lower()
        if suffix not in TEXT_TYPES:
            raise AppError(
                422, "unsupported_file", "Upload a PDF, a text file (.txt) or Markdown (.md)."
            )
        text = decode(data)
        heading = None
        if TEXT_TYPES[suffix] == "text/markdown":
            first = next((line.strip() for line in text.splitlines() if line.strip()), "")
            if first.startswith("# "):
                heading = " ".join(first[2:].split())[:200] or None
        prepared = Prepared(TEXT_TYPES[suffix], None, split(text), heading)
    if not prepared.passages:
        raise AppError(
            422,
            "no_text",
            "This file has no text to read. A scanned PDF is a picture of each page: "
            "save it with text recognition (OCR) first.",
        )
    return prepared


def decode(data: bytes) -> str:
    if b"\x00" in data:  # text never has these; other files usually do
        raise AppError(422, "unsupported_file", "This isn't a text file.")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AppError(422, "unsupported_file", "This text file's characters couldn't be read.")


CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
SPACES = re.compile("[ \t\u00a0]+")
BLANK_LINES = re.compile(r"\n\s*\n")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def clean(text: str) -> str:
    text = CONTROL.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def split(text: str, *, page: int | None = None) -> list[Passage]:
    """Passages of about PASSAGE_TARGET characters, never more than PASSAGE_MAX, made of whole
    paragraphs where they fit, then whole lines, sentences and words."""
    units: list[str] = []
    for paragraph in BLANK_LINES.split(clean(text)):
        units += _pieces(paragraph.strip(), ("\n", SENTENCE_END, " "))
    passages: list[str] = []
    for unit in filter(None, units):
        if passages and len(passages[-1]) + 2 + len(unit) <= PASSAGE_TARGET:
            passages[-1] += "\n\n" + unit
        else:
            passages.append(unit)
    return [Passage(page, passage) for passage in passages]


def _pieces(text: str, separators: tuple[str | re.Pattern[str], ...]) -> list[str]:
    if len(text) <= PASSAGE_MAX:
        return [text]
    if not separators:  # one unbroken run of characters
        return [text[i : i + PASSAGE_MAX] for i in range(0, len(text), PASSAGE_MAX)]
    separator, rest = separators[0], separators[1:]
    parts = separator.split(text) if isinstance(separator, re.Pattern) else text.split(separator)
    joiner = "\n" if separator == "\n" else " "
    pieces: list[str] = []
    for part in parts:
        for piece in _pieces(part.strip(), rest):
            if pieces and len(pieces[-1]) + len(joiner) + len(piece) <= PASSAGE_MAX:
                pieces[-1] += joiner + piece
            elif piece:
                pieces.append(piece)
    return pieces


def title_from(filename: str) -> str:
    stem = PurePath(filename).stem.replace("_", " ").replace("-", " ")
    return " ".join(stem.split())[:200] or "Untitled document"


async def upload(
    access: Access, *, filename: str, title: str | None, data: bytes, prepared: Prepared
) -> KnowledgeDocument:
    # One upload at a time per business, so the limits below hold.
    await access.session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended(f"knowledge:{access.tenant_id}", 0))
        )
    )
    digest = hashlib.sha256(data).hexdigest()
    if await access.session.scalar(
        select(KnowledgeDocument.id).where(KnowledgeDocument.sha256 == digest)
    ):
        raise AppError(409, "already_uploaded", "This file is already uploaded.")
    count, total = (
        await access.session.execute(
            select(func.count(), func.coalesce(func.sum(KnowledgeDocument.size_bytes), 0))
        )
    ).one()
    if count >= MAX_DOCUMENTS:
        raise AppError(409, "too_many_documents", f"You can keep up to {MAX_DOCUMENTS} documents.")
    if total + len(data) > MAX_TOTAL_BYTES:
        raise AppError(409, "storage_full", "Your documents can take up to 200 MB in all.")
    document = KnowledgeDocument(
        tenant_id=access.tenant_id,
        title=(title or prepared.heading or title_from(filename))[:200],
        filename=PurePath(filename).name[:255] or "document",
        content_type=prepared.content_type,
        size_bytes=len(data),
        content=data,
        sha256=digest,
        page_count=prepared.page_count,
        character_count=prepared.character_count,
        chunk_count=len(prepared.passages),
        uploaded_by=access.user_id,
    )
    access.session.add(document)
    await access.session.flush()
    access.session.add_all(
        KnowledgeChunk(
            tenant_id=access.tenant_id,
            document_id=document.id,
            position=position,
            page=passage.page,
            text=passage.text,
        )
        for position, passage in enumerate(prepared.passages)
    )
    # File names and titles are the owner's words, so only sizes go in the log.
    audit.record(
        access,
        "knowledge.upload",
        target=document.id,
        changes={"size_bytes": len(data), "passages": len(prepared.passages)},
    )
    await access.session.flush()
    return document


async def list_documents(access: Access) -> Sequence[KnowledgeDocument]:
    return (
        await access.session.scalars(
            select(KnowledgeDocument).order_by(KnowledgeDocument.created_at.desc())
        )
    ).all()


async def get(access: Access, document_id: UUID, *, lock: bool = False) -> KnowledgeDocument:
    query = select(KnowledgeDocument).where(KnowledgeDocument.id == document_id)
    found = await access.session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise AppError(404, "not_found", "There is no such document.")
    return found


async def update(access: Access, document_id: UUID, changes: dict[str, Any]) -> KnowledgeDocument:
    document = await get(access, document_id, lock=True)
    for name, value in changes.items():
        setattr(document, name, value)
    audit.record(
        access,
        "knowledge.update",
        target=document_id,
        changes={name: value for name, value in changes.items() if name == "active"}
        | ({"title": "changed"} if "title" in changes else {}),
    )
    await access.session.flush()
    await access.session.refresh(document)  # the new updated_at
    return document


async def delete(access: Access, document_id: UUID) -> None:
    document = await get(access, document_id, lock=True)
    await access.session.delete(document)  # its passages go with it
    audit.record(access, "knowledge.delete", target=document_id)
    await access.session.flush()


async def file(access: Access, document_id: UUID) -> tuple[KnowledgeDocument, bytes]:
    document = await get(access, document_id)
    content = await access.session.scalar(
        select(KnowledgeDocument.content).where(KnowledgeDocument.id == document_id)
    )
    if content is None:
        raise AppError(404, "not_found", "There is no such document.")
    return document, content


async def passages(access: Access, document_id: UUID) -> list[tuple[int | None, str]]:
    rows = await access.session.execute(
        select(KnowledgeChunk.page, KnowledgeChunk.text)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(KnowledgeChunk.position)
        .limit(500)
    )
    return [(page, text) for page, text in rows]


async def search(
    access: Access, query: str, *, embedder: Embedder | None = None, limit: int = 4
) -> list[Hit]:
    """Passages of documents the assistant may use, best first.

    Two searches, merged by rank: by words (any shared word counts; a passage with every word of
    the question ranks higher still), and, when an embeddings provider is set, by meaning. If the
    provider is slow or down, the words alone decide, so an answer never waits long."""
    by_words = await _by_words(access, query)
    vector = await _query_vector(embedder, query) if embedder else None
    by_meaning = await _by_meaning(access, vector, embedder.model) if vector and embedder else []
    chosen = merge_ranks([by_words, by_meaning])[:limit]
    if not chosen:
        return []
    rows = {
        row.id: row
        for row in await access.session.execute(
            select(
                KnowledgeChunk.id,
                KnowledgeChunk.document_id,
                KnowledgeDocument.title,
                KnowledgeChunk.page,
                KnowledgeChunk.text,
            )
            .join(KnowledgeDocument, _document_of_chunk)
            .where(KnowledgeChunk.id.in_(chosen))
        )
    }
    return [Hit(*rows[i][1:]) for i in chosen if i in rows]


CANDIDATES = 20  # from each search, before merging
NEAR_BY_BITS = 50  # found by counting bits, then scored exactly
QUERY_TIMEOUT_SECONDS = 2.0
RANK_CONSTANT = 60  # reciprocal rank fusion: steady across very different scores

_document_of_chunk = (KnowledgeDocument.tenant_id == KnowledgeChunk.tenant_id) & (
    KnowledgeDocument.id == KnowledgeChunk.document_id
)


def merge_ranks(rankings: Sequence[Sequence[UUID]]) -> list[UUID]:
    """Reciprocal rank fusion: each list adds 1 / (60 + place). Ties keep the first list's order."""
    scores: dict[UUID, float] = {}
    for ranking in rankings:
        for place, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1 / (RANK_CONSTANT + place)
    return sorted(scores, key=lambda item: -scores[item])  # sorted() is stable


async def _by_words(access: Access, query: str) -> list[UUID]:
    every_word = cast(func.plainto_tsquery("english", query), TEXT)
    any_word = cast(func.replace(every_word, "&", "|"), TSQUERY)
    rank = func.ts_rank(KnowledgeChunk.search, any_word, 8) + func.ts_rank(
        KnowledgeChunk.search, cast(every_word, TSQUERY)
    )
    return list(
        await access.session.scalars(
            select(KnowledgeChunk.id)
            .join(KnowledgeDocument, _document_of_chunk)
            .where(KnowledgeDocument.active, KnowledgeChunk.search.op("@@")(any_word))
            .order_by(rank.desc(), KnowledgeChunk.document_id, KnowledgeChunk.position)
            .limit(CANDIDATES)
        )
    )


async def _query_vector(embedder: Embedder, query: str) -> list[float] | None:
    try:
        async with asyncio.timeout(QUERY_TIMEOUT_SECONDS):
            [vector] = await embedder.embed([query], "query")
    except (EmbeddingError, TimeoutError, ValueError) as error:
        log.warning("search_by_meaning_skipped", error_type=type(error).__name__)
        return None
    return vector


BY_MEANING = text(
    """
    WITH near AS (
      SELECT c.id, c.embedding FROM knowledge_chunks c
      JOIN knowledge_documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id
      WHERE d.active AND c.embedding_model = :model
      ORDER BY bit_count(c.embedding_bits # public.sign_bits(:vector)), c.id
      LIMIT :near
    )
    SELECT id FROM near
    ORDER BY (SELECT sum(a * b) FROM unnest(near.embedding, :vector) AS t(a, b)) DESC, id
    LIMIT :limit
    """
).bindparams(bindparam("vector", type_=ARRAY(REAL)))


async def _by_meaning(access: Access, vector: list[float], model: str) -> list[UUID]:
    """Unit-length vectors, so the sum of products is the cosine similarity."""
    rows = await access.session.scalars(
        BY_MEANING,
        {"vector": vector, "model": model, "near": NEAR_BY_BITS, "limit": CANDIDATES},
    )
    return list(rows)


EMBED_BATCH = 128


async def embed_document(
    database: Database, embedder: Embedder, tenant_id: UUID, document_id: UUID
) -> int:
    """Gives the document's passages numbers from the embeddings provider, in batches. Each batch
    is saved before the next is asked for, so a retry carries on where it stopped. The provider
    is called with no transaction open. Returns how many passages were done."""
    done = 0
    while True:
        async with database.tenant_session(tenant_id) as session:
            rows = (
                await session.execute(
                    select(KnowledgeChunk.id, KnowledgeChunk.text)
                    .where(
                        KnowledgeChunk.document_id == document_id,
                        KnowledgeChunk.embedding_model.is_distinct_from(embedder.model),
                    )
                    .order_by(KnowledgeChunk.position)
                    .limit(EMBED_BATCH)
                )
            ).all()
        if not rows:
            return done
        vectors = await embedder.embed([row.text for row in rows], "document")
        async with database.tenant_session(tenant_id) as session:
            for row, vector in zip(rows, vectors, strict=True):
                await session.execute(
                    sql_update(KnowledgeChunk)
                    .where(
                        KnowledgeChunk.id == row.id,
                        KnowledgeChunk.embedding_model.is_distinct_from(embedder.model),
                    )
                    .values(embedding=vector, embedding_model=embedder.model)
                )
        done += len(rows)


async def active_titles(access: Access) -> list[str]:
    return list(
        await access.session.scalars(
            select(KnowledgeDocument.title)
            .where(KnowledgeDocument.active)
            .order_by(KnowledgeDocument.title)
            .limit(30)
        )
    )
