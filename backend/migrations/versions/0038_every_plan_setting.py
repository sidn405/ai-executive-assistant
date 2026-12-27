"""The operator can change everything a plan includes, not only its price and allowances

Revision ID: 0038
Revises: 0037
"""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

# As in 0026: it works only for an unlocked session and writes the log itself.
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
ADDED = {
    "newsletter_emails": "integer",
    "more_businesses": "boolean",
    "automations": "boolean",
    "supplies": "boolean",
    "quickbooks": "boolean",
    "zapier": "boolean",
    "outbound_calls": "boolean",
}
BEFORE = "uuid, text, integer, integer, integer, integer, bigint, "


def replace(old: dict[str, str], new: dict[str, str]) -> None:
    def signature(added: dict[str, str]) -> str:
        return f"platform_change_plan({BEFORE}{''.join(f'{t}, ' for t in added.values())}text)"

    op.execute(f"DROP FUNCTION {signature(old)}")
    op.execute(
        FUNCTION.format(
            arguments="".join(f"p_{name} {kind}, " for name, kind in new.items()),
            values="".join(f"{name} = p_{name}, " for name in new),
        )
    )
    op.execute(f"REVOKE ALL ON FUNCTION {signature(new)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature(new)} TO vea_app")


def upgrade() -> None:
    replace({}, ADDED)


def downgrade() -> None:
    replace(ADDED, {})
