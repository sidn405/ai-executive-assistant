from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    SmallInteger,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantOwned, Updated, one_of

WAYS = ("email", "phone", "online")


class Supplier(Updated, TenantOwned, Base):
    """Who a business buys from. `order_by` says how: the app emails the order, or the owner
    phones or buys on the supplier's own site."""

    __tablename__ = "suppliers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        one_of("order_by", *WAYS),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint("char_length(notes) <= 2000", name="notes_length"),
        CheckConstraint(
            "CASE order_by WHEN 'email' THEN email IS NOT NULL WHEN 'phone' THEN phone IS NOT NULL "
            "ELSE website IS NOT NULL END",
            name="contact",
        ),
    )

    name: Mapped[str]
    order_by: Mapped[str]
    email: Mapped[str | None] = mapped_column(CITEXT)
    phone: Mapped[str | None]
    website: Mapped[str | None]
    account_number: Mapped[str | None]  # the business's own, with this supplier; goes on orders
    notes: Mapped[str | None]  # for the business only
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class Supply(Updated, TenantOwned, Base):
    """Something bought from a supplier, a service included. With `every` it is on a schedule:
    `next_on` is the day its next order is prepared, counted from `starts_on` so that the 31st
    stays the 31st after a shorter month."""

    __tablename__ = "supplies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "supplier_id"],
            ["suppliers.tenant_id", "suppliers.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint("quantity > 0 AND quantity <= 99999", name="quantity"),
        one_of("every", "week", "month"),
        CheckConstraint("every_count BETWEEN 1 AND 52", name="every_count"),
        CheckConstraint(
            "(every IS NULL) = (every_count IS NULL) AND (every IS NULL) = (starts_on IS NULL) "
            "AND (every IS NULL) = (next_on IS NULL)",
            name="schedule",
        ),
        Index("ix_supplies_tenant_id_supplier_id", "tenant_id", "supplier_id"),
        Index("ix_supplies_next_on", "next_on", postgresql_where=text("next_on IS NOT NULL")),
    )

    supplier_id: Mapped[UUID]
    name: Mapped[str]
    quantity: Mapped[Decimal] = mapped_column(Numeric(7, 2))  # what is usually ordered
    unit: Mapped[str | None]
    link: Mapped[str | None]
    every: Mapped[str | None]
    every_count: Mapped[int | None] = mapped_column(SmallInteger)
    starts_on: Mapped[date | None]
    next_on: Mapped[date | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class SupplyOrder(Updated, TenantOwned, Base):
    """An order to one supplier. A `draft` waits for the owner. Approved, one that goes by email
    is `queued` and then `ordered`; one placed by phone or online is `ordered` at once, because
    the owner says they placed it. What was approved is kept here, so nothing else can be sent.
    """

    __tablename__ = "supply_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "supplier_id"],
            ["suppliers.tenant_id", "suppliers.id"],
            ondelete="SET NULL (supplier_id)",
        ),
        one_of("source", "manual", "schedule"),
        one_of("order_by", *WAYS),
        one_of("status", "draft", "queued", "ordered", "failed", "discarded"),
        # No order leaves without a person's approval.
        CheckConstraint(
            "(status IN ('queued', 'ordered', 'failed')) = "
            "(approved_by IS NOT NULL AND approved_at IS NOT NULL AND order_by IS NOT NULL "
            "AND contact IS NOT NULL)",
            name="approved",
        ),
        CheckConstraint(
            "(order_by IS NOT DISTINCT FROM 'email') = (subject IS NOT NULL AND body IS NOT NULL)",
            name="email",
        ),
        CheckConstraint("status NOT IN ('queued', 'failed') OR order_by = 'email'", name="queued"),
        CheckConstraint("(status = 'ordered') = (ordered_at IS NOT NULL)", name="ordered_at"),
        CheckConstraint(
            "supplier_id IS NOT NULL OR status NOT IN ('draft', 'queued')", name="supplier"
        ),
        CheckConstraint("char_length(note) <= 2000", name="note_length"),
        Index("ix_supply_orders_tenant_id_status", "tenant_id", "status"),
    )

    supplier_id: Mapped[UUID | None]  # none once the supplier is deleted
    supplier_name: Mapped[str]
    source: Mapped[str] = mapped_column(server_default="manual")
    status: Mapped[str] = mapped_column(server_default="draft")
    note: Mapped[str | None]  # to the supplier
    order_by: Mapped[str | None]  # from here down, as approved
    contact: Mapped[str | None]
    subject: Mapped[str | None]
    body: Mapped[str | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    ordered_at: Mapped[datetime | None]


class SupplyOrderLine(TenantOwned, Base):
    """`supply_id` is what it was made from, if that is still on the list."""

    __tablename__ = "supply_order_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["supply_orders.tenant_id", "supply_orders.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supply_id"],
            ["supplies.tenant_id", "supplies.id"],
            ondelete="SET NULL (supply_id)",
        ),
        UniqueConstraint("tenant_id", "order_id", "position"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint("quantity > 0 AND quantity <= 99999", name="quantity"),
        Index("ix_supply_order_lines_tenant_id_supply_id", "tenant_id", "supply_id"),
    )

    order_id: Mapped[UUID]
    supply_id: Mapped[UUID | None]
    position: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str]
    quantity: Mapped[Decimal] = mapped_column(Numeric(7, 2))
    unit: Mapped[str | None]
    link: Mapped[str | None]
