"""Industry templates, and rules that keep services and FAQs unambiguous

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Templates suggest what to fill in. They hold no prices and no answers: those are facts about
# one business, and only its owner can supply them.
TEMPLATES = [
    {
        "key": "general",
        "name": "General business",
        "content": {
            "summary": "A short set of common questions. You add your own services.",
            "greeting": "Thank you for calling {business}. This is {assistant}. How can I help?",
            "services": [],
            "faqs": [
                "What areas do you serve?",
                "How do I book an appointment?",
                "What is your cancellation policy?",
                "Which payment methods do you accept?",
                "How quickly will someone get back to me?",
            ],
        },
    },
    {
        "key": "cleaning",
        "name": "Cleaning services",
        "content": {
            "summary": "Common home and office cleaning services, with questions customers ask.",
            "greeting": "Thank you for calling {business}. This is {assistant}. "
            "Are you calling about a home or an office?",
            "services": [
                {"name": "Standard home clean", "description": "Regular upkeep of a home."},
                {
                    "name": "Deep clean",
                    "description": "A more detailed clean than a regular visit.",
                },
                {
                    "name": "Move-in or move-out clean",
                    "description": "An empty home, start to finish.",
                },
                {"name": "Office cleaning", "description": "Workplaces, once or on a schedule."},
            ],
            "faqs": [
                "Do you bring your own supplies and equipment?",
                "Do I need to be home during the clean?",
                "What is included in a standard clean?",
                "Are you insured?",
                "Do you clean homes with pets?",
                "What is your cancellation policy?",
            ],
        },
    },
]


def upgrade() -> None:
    table = op.create_table(
        "industry_templates",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_industry_templates")),
        sa.UniqueConstraint("key", name=op.f("uq_industry_templates_key")),
    )
    op.bulk_insert(table, TEMPLATES)
    op.execute("GRANT SELECT ON industry_templates TO vea_app")

    # Two services with one name could carry two prices, leaving the assistant to guess.
    op.create_index(
        "uq_services_name", "services", ["tenant_id", sa.literal_column("lower(name)")], unique=True
    )
    op.create_check_constraint(op.f("ck_faqs_answered"), "faqs", "answer <> '' OR NOT active")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_faqs_answered"), "faqs", type_="check")
    op.drop_index("uq_services_name", table_name="services")
    op.drop_table("industry_templates")
