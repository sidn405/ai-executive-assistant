"""Every business has exactly one assistant

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ("assistants", "business_profiles")


def upgrade() -> None:
    # Businesses created before this step have no assistant. The owner role is bound by row-level
    # security too, so it is lifted for the owner alone while these rows are added. The lock this
    # takes lasts until the migration commits, so nobody can use the tables in between.
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "INSERT INTO assistants (tenant_id, name, greeting) "
        "SELECT p.tenant_id, 'Ava', t.content ->> 'greeting' FROM business_profiles p "
        "LEFT JOIN industry_templates t ON t.key = p.industry_key "
        "WHERE NOT EXISTS (SELECT 1 FROM assistants a WHERE a.tenant_id = p.tenant_id)"
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.create_unique_constraint(op.f("uq_assistants_tenant_id"), "assistants", ["tenant_id"])


def downgrade() -> None:
    # The added assistants stay: by now their owners may have edited them.
    op.drop_constraint(op.f("uq_assistants_tenant_id"), "assistants", type_="unique")
