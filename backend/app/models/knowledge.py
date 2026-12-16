from uuid import UUID

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Computed,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    SmallInteger,
    UniqueConstraint,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, BIT, REAL, TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

MAX_FILE_BYTES = 10_000_000
EMBEDDING_DIMENSIONS = 1024


class KnowledgeDocument(Updated, TenantOwned, Base):
    """A file the owner uploaded for the assistant to answer from. The file itself is kept, so
    the owner can download it again; its text is split into `knowledge_chunks` for searching."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "sha256"),  # the same file isn't uploaded twice
        Index(None, "tenant_id", "created_at"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 200", name="title"),
        CheckConstraint("char_length(filename) BETWEEN 1 AND 255", name="filename"),
        one_of("content_type", "application/pdf", "text/plain", "text/markdown"),
        CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}", name="size_bytes"),
        CheckConstraint("octet_length(content) = size_bytes", name="content_size"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="page_count"),
        CheckConstraint("character_count >= 0 AND chunk_count >= 0", name="counts"),
    )

    title: Mapped[str]
    filename: Mapped[str]
    content_type: Mapped[str]
    size_bytes: Mapped[int]
    content: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
    sha256: Mapped[str] = mapped_column(CHAR(64))
    page_count: Mapped[int | None] = mapped_column(SmallInteger)  # PDFs only
    character_count: Mapped[int]
    chunk_count: Mapped[int]
    active: Mapped[bool] = mapped_column(server_default=true())  # the assistant may use it
    uploaded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class KnowledgeChunk(TenantOwned, Base):
    """A passage of a document's text, searched by words. `page` is the PDF page it is on."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["knowledge_documents.tenant_id", "knowledge_documents.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "document_id", "position"),
        Index("ix_knowledge_chunks_search", "search", postgresql_using="gin"),
        CheckConstraint("char_length(text) BETWEEN 1 AND 2000", name="text"),
        CheckConstraint("page IS NULL OR page >= 1", name="page"),
        CheckConstraint("(embedding IS NULL) = (embedding_model IS NULL)", name="embedding_model"),
        CheckConstraint(
            f"embedding IS NULL OR array_length(embedding, 1) = {EMBEDDING_DIMENSIONS}",
            name="embedding_length",
        ),
    )

    document_id: Mapped[UUID]
    position: Mapped[int]
    page: Mapped[int | None] = mapped_column(SmallInteger)
    text: Mapped[str]
    search: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, text)", persisted=True),
        deferred=True,
    )
    # Numbers for searching by meaning, made in the background by the embeddings provider.
    embedding: Mapped[list[float] | None] = mapped_column(ARRAY(REAL), deferred=True)
    embedding_model: Mapped[str | None]
    # One bit per number (its sign): compared by counting bits, to find candidates fast.
    embedding_bits: Mapped[str | None] = mapped_column(
        BIT(EMBEDDING_DIMENSIONS),
        Computed("public.sign_bits(embedding)", persisted=True),
        deferred=True,
    )
