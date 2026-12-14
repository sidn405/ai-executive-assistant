"""Row-level security for migrations.

Applied migrations call these functions, so do not change what they produce. Write a new
function and a new migration instead.
"""

from alembic import op

TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
USER = "NULLIF(current_setting('app.user_id', true), '')::uuid"


def protect_tenant_table(
    table: str,
    *,
    tenant_column: str = "tenant_id",
    grants: str = "SELECT, INSERT, UPDATE, DELETE",
) -> None:
    """Limit every row to the current tenant and give the application role only `grants`."""
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING ({tenant_column} = {TENANT}) WITH CHECK ({tenant_column} = {TENANT})"
    )
    op.execute(f"GRANT {grants} ON {table} TO vea_app")
