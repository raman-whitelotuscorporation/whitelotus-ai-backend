"""add tenant_id to plugin_permissions and tool_audit_log

Revision ID: 0015
Revises: 0014
Create Date: 2025-01-01 00:00:00.000000

Adds the tenant_id column that registry._write_audit_impl and
permissions._get_override require. Also renames the unique constraint on
plugin_permissions to match the name referenced in registry.py:
  uq_plugin_permission  →  uq_plugin_permission_tenant_user_tool
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_DEFAULT_TENANT = "default"


def upgrade() -> None:
    conn = op.get_bind()

    # ── plugin_permissions ────────────────────────────────────────────────────
    conn.execute(sa.text(
        "ALTER TABLE plugin_permissions ADD COLUMN IF NOT EXISTS "
        f"tenant_id VARCHAR(64) NOT NULL DEFAULT '{_DEFAULT_TENANT}'"
    ))
    # Drop old constraint only if it still exists under the original name
    conn.execute(sa.text(
        "DO $$ BEGIN "
        "  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_plugin_permission') THEN "
        "    ALTER TABLE plugin_permissions DROP CONSTRAINT uq_plugin_permission; "
        "  END IF; "
        "END $$;"
    ))
    conn.execute(sa.text(
        "DO $$ BEGIN "
        "  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_plugin_permission_tenant_user_tool') THEN "
        "    ALTER TABLE plugin_permissions ADD CONSTRAINT uq_plugin_permission_tenant_user_tool "
        "    UNIQUE (tenant_id, user_id, plugin_name, tool_name); "
        "  END IF; "
        "END $$;"
    ))

    # ── tool_audit_log ────────────────────────────────────────────────────────
    conn.execute(sa.text(
        "ALTER TABLE tool_audit_log ADD COLUMN IF NOT EXISTS "
        f"tenant_id VARCHAR(64) NOT NULL DEFAULT '{_DEFAULT_TENANT}'"
    ))
    conn.execute(sa.text(
        "DO $$ BEGIN "
        "  IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'ix_tool_audit_log_tenant_user') THEN "
        "    CREATE INDEX ix_tool_audit_log_tenant_user ON tool_audit_log (tenant_id, user_id); "
        "  END IF; "
        "END $$;"
    ))


def downgrade() -> None:
    op.drop_index("ix_tool_audit_log_tenant_user", table_name="tool_audit_log")
    op.drop_column("tool_audit_log", "tenant_id")

    op.drop_constraint("uq_plugin_permission_tenant_user_tool", "plugin_permissions", type_="unique")
    op.create_unique_constraint(
        "uq_plugin_permission",
        "plugin_permissions",
        ["user_id", "plugin_name", "tool_name"],
    )
    op.drop_column("plugin_permissions", "tenant_id")
