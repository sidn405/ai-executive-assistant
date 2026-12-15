"""Customer records: address, notes and merging

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op

from migrations.tenancy import protect_tenant_table

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_notes",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("written_by", sa.Uuid(), nullable=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(body) BETWEEN 1 AND 2000", name=op.f("ck_customer_notes_body_length")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_customer_notes_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_customer_notes_tenant_id")
        ),
        sa.ForeignKeyConstraint(
            ["written_by"], ["users.id"], name=op.f("fk_customer_notes_written_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_notes")),
    )
    op.create_index(
        "ix_customer_notes_tenant_id_customer_id",
        "customer_notes",
        ["tenant_id", "customer_id"],
        unique=False,
    )
    op.add_column("customers", sa.Column("address", sa.Text(), nullable=True))
    op.add_column("customers", sa.Column("merged_into_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_customers_tenant_id_merged_into_id"),
        "customers",
        "customers",
        ["tenant_id", "merged_into_id"],
        ["tenant_id", "id"],
    )
    op.create_check_constraint(
        op.f("ck_customers_not_merged_into_itself"), "customers", "merged_into_id <> id"
    )
    op.create_check_constraint(
        op.f("ck_customers_address_length"), "customers", "char_length(address) <= 500"
    )
    # Notes move with a merge and can be deleted by the owner.
    protect_tenant_table("customer_notes")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_customers_address_length"), "customers")
    op.drop_constraint(op.f("ck_customers_not_merged_into_itself"), "customers")
    op.drop_constraint(
        op.f("fk_customers_tenant_id_merged_into_id"), "customers", type_="foreignkey"
    )
    op.drop_column("customers", "merged_into_id")
    op.drop_column("customers", "address")
    op.drop_index("ix_customer_notes_tenant_id_customer_id", table_name="customer_notes")
    op.drop_table("customer_notes")
