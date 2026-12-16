"""Documents uploaded to the knowledge base, and searching them as the assistant would."""

import base64
import binascii
import re
import unicodedata
from datetime import datetime
from typing import Annotated, ClassVar
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.api.fields import Changes, Input, Name, OptionalName, Question
from app.auth.tenancy import CurrentBusiness, LinkedBusiness
from app.errors import AppError
from app.integrations.ports import Embedder
from app.models import KnowledgeDocument
from app.services import knowledge_documents as service
from app.services import outbox

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

# Base64 makes a file a third bigger: 10 MB becomes about 13.4 million characters.
UPLOAD_CHARACTERS = 13_400_000


class KnowledgeFile(BaseModel):
    id: UUID
    title: str
    filename: str
    content_type: str
    size_bytes: int
    page_count: int | None
    character_count: int
    chunk_count: int
    active: bool = Field(description="Whether the assistant answers from it")
    created_at: datetime
    updated_at: datetime


class NewKnowledgeFile(Input):
    filename: Annotated[Name, StringConstraints(max_length=255)]
    title: OptionalName = Field(default=None, description="The file name if left out")
    data: Annotated[str, StringConstraints(max_length=UPLOAD_CHARACTERS)] = Field(
        description="The file, base64-encoded: a PDF, .txt or .md file of up to 10 MB"
    )


class KnowledgeFileChanges(Changes):
    not_null: ClassVar = frozenset({"title", "active"})

    title: Name | None = None
    active: bool | None = None


class KnowledgePassage(BaseModel):
    document_id: UUID
    title: str
    page: int | None
    text: str


def _file(document: KnowledgeDocument) -> KnowledgeFile:
    return KnowledgeFile.model_validate(document, from_attributes=True)


@router.get("/documents")
async def list_documents(current: CurrentBusiness) -> list[KnowledgeFile]:
    """Newest first."""
    async with current.open("admin") as access:
        return [_file(d) for d in await service.list_documents(access)]


@router.post("/documents", status_code=201)
async def upload(
    body: NewKnowledgeFile, current: CurrentBusiness, request: Request
) -> KnowledgeFile:
    """Read and split at once. `422 unsupported_file`, `unreadable_file` (damaged, password,
    too long), `no_text` (a scanned PDF); `409 already_uploaded`, `too_many_documents`,
    `storage_full`; `413 file_too_large`."""
    async with current.open("admin"):
        pass  # only an admin's file is read at all
    try:
        data = base64.b64decode(body.data, validate=True)
    except binascii.Error as error:
        raise AppError(422, "unsupported_file", "This isn't base64.") from error
    prepared = await service.prepare(body.filename, data)  # no transaction held while reading
    embedder: Embedder | None = request.app.state.resources.embedder
    async with current.open("admin") as access:
        made = await service.upload(
            access, filename=body.filename, title=body.title, data=data, prepared=prepared
        )
        if embedder:  # numbers for searching by meaning, made in the background
            await outbox.enqueue_embedding(
                access.session, access.tenant_id, made.id, embedder.model
            )
        return _file(made)


@router.patch("/documents/{document_id}")
async def update(
    document_id: UUID, body: KnowledgeFileChanges, current: CurrentBusiness
) -> KnowledgeFile:
    """`active: false` keeps the document but stops the assistant answering from it."""
    async with current.open("admin") as access:
        return _file(await service.update(access, document_id, body.sent()))


@router.delete("/documents/{document_id}", status_code=204)
async def delete(document_id: UUID, current: CurrentBusiness) -> None:
    """Deletes the file and its passages. Audited."""
    async with current.open("admin") as access:
        await service.delete(access, document_id)


@router.get("/documents/{document_id}/passages")
async def passages(document_id: UUID, current: CurrentBusiness) -> list[KnowledgePassage]:
    """The text read from it, in order, as the assistant would see it. Up to 500 passages."""
    async with current.open("admin") as access:
        document = await service.get(access, document_id)
        found = await service.passages(access, document_id)
    return [
        KnowledgePassage(document_id=document.id, title=document.title, page=page, text=text)
        for page, text in found
    ]


@router.get("/documents/{document_id}/file", response_class=Response)
async def download(document_id: UUID, current: LinkedBusiness, download: bool = False) -> Response:
    """The file as uploaded. Opened as a plain link, so the business is named by `?business=`.
    Text files are always shown as plain text, never as a page."""
    async with current.open("admin") as access:
        document, content = await service.file(access, document_id)
    is_pdf = document.content_type == "application/pdf"
    disposition = "inline" if is_pdf and not download else "attachment"
    return Response(
        content,
        media_type="application/pdf" if is_pdf else "text/plain; charset=utf-8",
        headers={
            "Content-Disposition": content_disposition(disposition, document.filename),
            "Cache-Control": "no-store",
            # A PDF is shown by the browser's own viewer; nothing in it may run as this site.
            "Content-Security-Policy": "sandbox; default-src 'none'; object-src 'self'",
        },
    )


def content_disposition(disposition: str, filename: str) -> str:
    """The owner's file name, safe in a header: a plain-letters fallback and the exact name."""
    plain = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^A-Za-z0-9 ._()-]", "_", plain).strip() or "document"
    return f"{disposition}; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/search")
async def search(
    current: CurrentBusiness,
    request: Request,
    q: Annotated[Question, Query(description="Words to look for")],
) -> list[KnowledgePassage]:
    """The passages the assistant would find for these words, best first. Only documents it
    answers from (`active`)."""
    async with current.open("admin") as access:
        hits = await service.search(access, q, embedder=request.app.state.resources.embedder)
    return [KnowledgePassage(**hit.__dict__) for hit in hits]
