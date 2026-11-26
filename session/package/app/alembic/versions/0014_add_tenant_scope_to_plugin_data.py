"""Scope plugin data by tenant without assuming the users table already exists.

Revision ID: 0014
Revises: 0013
If users is not present when this service chain runs, existing plugin records
remain in the safe ``default`` tenant. After the user chain creates users, run
``scripts/backfill_plugin_tenants.py`` (documented in session/README.md) to
complete the deferred owner-to-tenant backfill.
"""
from __future__ import annotations

import warnings

from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _table_exists(name: str) -> bool:
    return _inspector().has_table(name)


def _column_exists(table: str, column: str) -> bool:
    return _table_exists(table) and any(
        item["name"] == column for item in _inspector().get_columns(table)
    )


def _index_exists(table: str, index: str) -> bool:
    return _table_exists(table) and any(
        item["name"] == index for item in _inspector().get_indexes(table)
    )


def _unique_exists(table: str, name: str) -> bool:
    return _table_exists(table) and any(
        item.get("name") == name for item in _inspector().get_unique_constraints(table)
    )


def _add_and_backfill(table: str) -> None:
    if not _table_exists(table):
        warnings.warn(
            f"Skipping tenant migration for absent table {table}; rerun after its owning migration.",
            RuntimeWarning,
        )
        return
    added_column = not _column_exists(table, "tenant_id")
    if added_column:
        op.add_column(
            table,
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
        )
    if _table_exists("users") and _column_exists("users", "tenant_id") and _column_exists(table, "user_id"):
        op.execute(
            sa.text(
                f"UPDATE {table} AS scoped SET tenant_id = users.tenant_id "
                "FROM users WHERE users.user_id = scoped.user_id"
            )
        )
    else:
        warnings.warn(
            f"Tenant backfill for {table} deferred because users.user_id/tenant_id is absent; "
            "run scripts/backfill_plugin_tenants.py after the user migrations.",
            RuntimeWarning,
        )
    index_name = f"ix_{table}_tenant_id"
    if not _index_exists(table, index_name):
        op.create_index(index_name, table, ["tenant_id"])
    if added_column:
        if op.get_bind().dialect.name == "sqlite":
            with op.batch_alter_table(table) as batch:
                batch.alter_column("tenant_id", existing_type=sa.String(64), server_default=None)
        else:
            op.alter_column(table, "tenant_id", server_default=None)


def _replace_unique(table: str, old_name: str, new_name: str, columns: list[str]) -> None:
    if not _table_exists(table):
        return
    old_exists = _unique_exists(table, old_name)
    new_exists = _unique_exists(table, new_name)
    if not old_exists and new_exists:
        return
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch:
            if old_exists:
                batch.drop_constraint(old_name, type_="unique")
            if not new_exists:
                batch.create_unique_constraint(new_name, columns)
    else:
        if old_exists:
            op.drop_constraint(old_name, table, type_="unique")
        if not new_exists:
            op.create_unique_constraint(new_name, table, columns)


def upgrade() -> None:
    for table in ("plugin_connections", "plugin_permissions", "tool_audit_log"):
        _add_and_backfill(table)
    _replace_unique(
        "plugin_connections", "uq_plugin_connection",
        "uq_plugin_connection_tenant_user", ["tenant_id", "user_id", "plugin_name"],
    )
    _replace_unique(
        "plugin_permissions", "uq_plugin_permission",
        "uq_plugin_permission_tenant_user_tool",
        ["tenant_id", "user_id", "plugin_name", "tool_name"],
    )


def _restore_unique(table: str, current_name: str, old_name: str, columns: list[str]) -> None:
    if not _table_exists(table):
        return
    current_exists = _unique_exists(table, current_name)
    old_exists = _unique_exists(table, old_name)
    if not current_exists and old_exists:
        return
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch:
            if current_exists:
                batch.drop_constraint(current_name, type_="unique")
            if not old_exists:
                batch.create_unique_constraint(old_name, columns)
    else:
        if current_exists:
            op.drop_constraint(current_name, table, type_="unique")
        if not old_exists:
            op.create_unique_constraint(old_name, table, columns)


def downgrade() -> None:
    _restore_unique(
        "plugin_permissions", "uq_plugin_permission_tenant_user_tool",
        "uq_plugin_permission", ["user_id", "plugin_name", "tool_name"],
    )
    _restore_unique(
        "plugin_connections", "uq_plugin_connection_tenant_user",
        "uq_plugin_connection", ["user_id", "plugin_name"],
    )
    for table in ("tool_audit_log", "plugin_permissions", "plugin_connections"):
        if not _table_exists(table):
            continue
        index_name = f"ix_{table}_tenant_id"
        if _index_exists(table, index_name):
            op.drop_index(index_name, table_name=table)
        if _column_exists(table, "tenant_id"):
            if op.get_bind().dialect.name == "sqlite":
                with op.batch_alter_table(table) as batch:
                    batch.drop_column("tenant_id")
            else:
                op.drop_column(table, "tenant_id")
