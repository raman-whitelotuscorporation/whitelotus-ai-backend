"""Backfill tenant_id on plugin data after the user migration chain has run.

Run from the repository root with the same DATABASE_URL used by the services:
    python session/scripts/backfill_plugin_tenants.py
The script does not print connection strings or token values.
"""
from __future__ import annotations

import os
import sys

from sqlalchemy import create_engine, inspect, text


def backfill_connection(connection) -> dict[str, int]:
    """Backfill tenant IDs through a SQLAlchemy connection (also used by tests)."""
    inspector = inspect(connection)
    if not inspector.has_table("users"):
        raise RuntimeError("users table is absent; run the user migration chain first.")
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if not {"user_id", "tenant_id"}.issubset(user_columns):
        raise RuntimeError("users table lacks user_id or tenant_id; user migrations are incomplete.")
    counts: dict[str, int] = {}
    for table in ("plugin_connections", "plugin_permissions", "tool_audit_log"):
        if not inspector.has_table(table):
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if not {"tenant_id", "user_id"}.issubset(columns):
            continue
        result = connection.execute(text(
            f"UPDATE {table} AS scoped SET tenant_id = users.tenant_id "
            "FROM users WHERE users.user_id = scoped.user_id"
        ))
        counts[table] = result.rowcount if result.rowcount is not None else 0
    return counts


def main() -> int:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        print("DATABASE_URL must be set; no database connection was attempted.", file=sys.stderr)
        return 2
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            counts = backfill_connection(connection)
        for table, count in counts.items():
            print(f"{table}: backfilled {count} rows")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
