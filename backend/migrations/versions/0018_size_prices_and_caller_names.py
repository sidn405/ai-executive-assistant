"""Prices per unit and by size, and keeping a customer whose caller gave another name

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

OLD_TYPES = "'fixed', 'starting_at', 'hourly', 'quote_only'"
NEW_TYPES = "'fixed', 'starting_at', 'hourly', 'per_unit', 'tiered', 'quote_only'"


def upgrade() -> None:
    op.add_column("services", sa.Column("unit_name", sa.Text(), nullable=True))
    op.add_column("services", sa.Column("minimum_minor", sa.BigInteger(), nullable=True))
    op.add_column(
        "services",
        sa.Column("price_tiers", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.drop_constraint("price_type", "services", type_="check")
    op.drop_constraint("price", "services", type_="check")
    op.create_check_constraint("price_type", "services", f"price_type IN ({NEW_TYPES})")
    op.create_check_constraint(
        "price", "services", "(price_type IN ('quote_only', 'tiered')) = (price_minor IS NULL)"
    )
    op.create_check_constraint(
        "unit", "services", "(price_type IN ('per_unit', 'tiered')) = (unit_name IS NOT NULL)"
    )
    op.create_check_constraint(
        "minimum",
        "services",
        "minimum_minor IS NULL OR (price_type = 'per_unit' AND minimum_minor >= 0)",
    )
    op.create_check_constraint(
        "tiers", "services", "(price_type = 'tiered') = (price_tiers IS NOT NULL)"
    )
    op.create_check_constraint(
        "tiers_shape",
        "services",
        "price_tiers IS NULL OR (jsonb_typeof(price_tiers) = 'array' "
        "AND jsonb_array_length(price_tiers) BETWEEN 1 AND 10)",
    )
    op.add_column(
        "calls", sa.Column("caller_name_kept_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("calls", "caller_name_kept_at")
    for name in ("tiers_shape", "tiers", "minimum", "unit", "price", "price_type"):
        op.drop_constraint(name, "services", type_="check")
    # The old types can't hold a rate or tiers: those services go back to being quoted, in
    # every business. Row security would hide them all from this update, so it is lifted for
    # this statement only, inside the migration's transaction.
    op.execute("ALTER TABLE services NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE services SET price_type = 'quote_only', price_minor = NULL "
        "WHERE price_type IN ('per_unit', 'tiered')"
    )
    op.execute("ALTER TABLE services FORCE ROW LEVEL SECURITY")
    op.create_check_constraint("price_type", "services", f"price_type IN ({OLD_TYPES})")
    op.create_check_constraint(
        "price", "services", "(price_type = 'quote_only') = (price_minor IS NULL)"
    )
    op.drop_column("services", "price_tiers")
    op.drop_column("services", "minimum_minor")
    op.drop_column("services", "unit_name")
