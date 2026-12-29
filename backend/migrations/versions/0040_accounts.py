"""Second sign-in step, change of email, and colleagues

Revision ID: 0040
Revises: 0039
"""

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.tenancy import protect_tenant_table

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

# As in 0038, with one more setting.
FUNCTION = """
CREATE FUNCTION platform_change_plan(
  p_session uuid, p_key text, p_price_cents integer, p_call_minutes integer, p_chats integer,
  p_extra_minute_cents integer, p_daily_ai_limit_micros bigint, {arguments}p_reason text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  operator uuid;
  before public.plans;
  after public.plans;
BEGIN
  SELECT s.user_id INTO operator FROM public.user_sessions s
  WHERE s.id = p_session AND s.admin_until > now()
    AND s.revoked_at IS NULL AND s.expires_at > now();
  IF operator IS NULL THEN
    RAISE EXCEPTION 'the admin page is locked' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT * INTO before FROM public.plans WHERE key = p_key FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE public.plans SET price_cents = p_price_cents, call_minutes = p_call_minutes,
    chats = p_chats, extra_minute_cents = p_extra_minute_cents,
    daily_ai_limit_micros = p_daily_ai_limit_micros, {values}updated_at = now()
  WHERE key = p_key RETURNING * INTO after;
  INSERT INTO public.platform_access_log (user_id, action, reason, changes)
  VALUES (operator, 'change_plan', p_reason, jsonb_build_object('plan', p_key,
    'from', to_jsonb(before) - ARRAY['id', 'key', 'created_at', 'updated_at', 'position', 'name'],
    'to', to_jsonb(after) - ARRAY['id', 'key', 'created_at', 'updated_at', 'position', 'name']));
  RETURN true;
END
$$
"""
BEFORE = {
    "newsletter_emails": "integer",
    "more_businesses": "boolean",
    "automations": "boolean",
    "supplies": "boolean",
    "quickbooks": "boolean",
    "zapier": "boolean",
    "outbound_calls": "boolean",
}
AFTER = BEFORE | {"colleagues": "boolean"}
FIRST = "uuid, text, integer, integer, integer, integer, bigint, "


def replace(old: dict[str, str], new: dict[str, str]) -> None:
    def signature(added: dict[str, str]) -> str:
        return f"platform_change_plan({FIRST}{''.join(f'{t}, ' for t in added.values())}text)"

    op.execute(f"DROP FUNCTION {signature(old)}")
    op.execute(
        FUNCTION.format(
            arguments="".join(f"p_{name} {kind}, " for name, kind in new.items()),
            values="".join(f"{name} = p_{name}, " for name in new),
        )
    )
    op.execute(f"REVOKE ALL ON FUNCTION {signature(new)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature(new)} TO vea_app")


def stamps() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "second_steps",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("sealed_key", sa.LargeBinary(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_step", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        *stamps(),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_second_steps_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_second_steps")),
        sa.UniqueConstraint("user_id", name=op.f("uq_second_steps_user_id")),
    )
    op.create_table(
        "recovery_codes",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        *stamps(),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_recovery_codes_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recovery_codes")),
        sa.UniqueConstraint(
            "user_id", "code_hash", name=op.f("uq_recovery_codes_user_id_code_hash")
        ),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON second_steps, recovery_codes TO vea_app")

    op.add_column("email_tokens", sa.Column("new_email", postgresql.CITEXT(), nullable=True))
    op.drop_constraint(op.f("ck_email_tokens_purpose"), "email_tokens", type_="check")
    op.create_check_constraint(
        op.f("ck_email_tokens_purpose"), "email_tokens", "purpose IN ('verify', 'reset', 'change')"
    )
    op.create_check_constraint(
        op.f("ck_email_tokens_new_email"),
        "email_tokens",
        "(purpose = 'change') = (new_email IS NOT NULL)",
    )

    op.create_table(
        "invitations",
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invited_by", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *stamps(),
        sa.CheckConstraint("role IN ('admin', 'member')", name=op.f("ck_invitations_role")),
        sa.ForeignKeyConstraint(
            ["invited_by"], ["users.id"], name=op.f("fk_invitations_invited_by")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_invitations_tenant_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint("tenant_id", "email", name=op.f("uq_invitations_tenant_id_email")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invitations_token_hash")),
    )
    protect_tenant_table("invitations")

    op.add_column(
        "plans", sa.Column("colleagues", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.execute(
        "UPDATE plans SET colleagues = true WHERE key IN ('professional', 'executive', 'premier')"
    )
    replace(BEFORE, AFTER)


def downgrade() -> None:
    replace(AFTER, BEFORE)
    op.drop_column("plans", "colleagues")
    op.drop_table("invitations")
    op.execute("DELETE FROM email_tokens WHERE purpose = 'change'")
    op.drop_constraint(op.f("ck_email_tokens_new_email"), "email_tokens", type_="check")
    op.drop_constraint(op.f("ck_email_tokens_purpose"), "email_tokens", type_="check")
    op.create_check_constraint(
        op.f("ck_email_tokens_purpose"), "email_tokens", "purpose IN ('verify', 'reset')"
    )
    op.drop_column("email_tokens", "new_email")
    op.drop_table("recovery_codes")
    op.drop_table("second_steps")
