from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

E164 = r"^\+[1-9][0-9]{6,14}$"


class PhoneNumber(Updated, TenantOwned, Base):
    """A number that rings this business's assistant. Released numbers are kept for the record."""

    __tablename__ = "phone_numbers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets calls reference both
        CheckConstraint(text(f"e164 ~ '{E164}'"), name="e164"),
        one_of("provider", "twilio"),
        one_of("status", "active", "released"),
        # One business per number at a time, so a call can never reach two of them.
        Index(
            "uq_phone_numbers_active_e164",
            "e164",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    e164: Mapped[str]
    provider: Mapped[str] = mapped_column(server_default="twilio")
    provider_sid: Mapped[str | None]  # the provider's own id, for managing the number later
    label: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")


class WebhookEvent(Base):
    """Requests from providers already acted on, so a repeat does nothing.

    Global, because it is written before the business is known. Holds only the provider's id.
    """

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_key"),)

    provider: Mapped[str]
    event_key: Mapped[str]
