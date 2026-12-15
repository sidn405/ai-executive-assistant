from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Numeric,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from app.models.base import Base, TenantOwned, Updated, one_of


class Assistant(Updated, TenantOwned, Base):
    __tablename__ = "assistants"
    __table_args__ = (
        UniqueConstraint("tenant_id"),
        UniqueConstraint("tenant_id", "id"),  # lets child rows reference both
        one_of("voice_gender", "female", "male"),
        one_of("personality", "professional", "friendly", "formal", "conversational"),
        CheckConstraint("speaking_rate BETWEEN 0.5 AND 2.0", name="speaking_rate"),
        CheckConstraint("cardinality(intake_questions) <= 10", name="intake_questions"),
    )

    name: Mapped[str]
    voice_gender: Mapped[str] = mapped_column(server_default="female")
    voice_accent: Mapped[str | None]
    speaking_rate: Mapped[Decimal] = mapped_column(Numeric(3, 2), server_default=text("1.0"))
    personality: Mapped[str] = mapped_column(server_default="professional")
    language: Mapped[str] = mapped_column(server_default="en-US")
    communication_style: Mapped[str | None]
    greeting: Mapped[str | None]
    difficult_customer_instructions: Mapped[str | None]
    # Asked of callers, one at a time where relevant. Their answers stay in the conversation.
    intake_questions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    active: Mapped[bool] = mapped_column(server_default=true())
    version: Mapped[int] = mapped_column(server_default=text("1"))


class AssistantPermission(Updated, TenantOwned, Base):
    __tablename__ = "assistant_permissions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "assistant_id"],
            ["assistants.tenant_id", "assistants.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "assistant_id", "tool_key"),
        one_of("mode", "allow", "ask", "deny"),
    )

    assistant_id: Mapped[UUID]
    tool_key: Mapped[str]
    mode: Mapped[str]
