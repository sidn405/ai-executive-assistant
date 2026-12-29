"""Which version of the terms each person agreed to

Revision ID: 0042
Revises: 0041
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "terms_agreements",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_terms_agreements_user_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_terms_agreements")),
        sa.UniqueConstraint("user_id", "version", name=op.f("uq_terms_agreements_user_id_version")),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON terms_agreements TO vea_app")


def downgrade() -> None:
    op.drop_table("terms_agreements")
