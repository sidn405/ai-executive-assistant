from uuid import UUID

from sqlalchemy import ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of


class Customer(Updated, TenantOwned, Base):
    """Someone who contacted the business. Phase 3 adds the full record and merging."""

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),  # lets contacts and calls reference both
        one_of("source", "phone", "manual"),
    )

    display_name: Mapped[str | None]  # unknown until the caller gives it
    source: Mapped[str] = mapped_column(server_default="phone")


class CustomerContact(Updated, TenantOwned, Base):
    """One way to reach a customer. A phone number belongs to one customer per business."""

    __tablename__ = "customer_contacts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "value"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        one_of("kind", "phone", "email"),
    )

    customer_id: Mapped[UUID]
    kind: Mapped[str]
    value: Mapped[str]  # E.164 for phones, lower case for email
