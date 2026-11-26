"""Exercise session tenant migrations on a real SQLite database in both orders.

SQLite does not provide a complete substitute for production PostgreSQL, but it
can prove the session-owned DDL is independent from creation of the users table,
and that the deferred backfill is idempotent.
"""
from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "session" / "package" / "app" / "alembic" / "versions"


def _load_migration(filename: str):
    spec = importlib.util.spec_from_file_location(f"test_migration_{filename[:-3]}", VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


MIGRATIONS = [
    _load_migration("0005_add_plugin_connections.py"),
    _load_migration("0006_add_plugin_permissions.py"),
    _load_migration("0013_add_tenant_id_to_sessions.py"),
    _load_migration("0014_add_tenant_scope_to_plugin_data.py"),
]


def _run(engine, migration, direction: str) -> None:
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            getattr(migration, direction)()


def _create_user_table(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, user_id VARCHAR(64), tenant_id VARCHAR(64))"
        ))
        connection.execute(text("INSERT INTO users(user_id, tenant_id) VALUES ('user-1', 'tenant-a')"))


def _exercise_order(user_first: bool) -> None:
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            # Represents the table created by an earlier session revision.
            connection.execute(text(
                "CREATE TABLE chat_sessions (id INTEGER PRIMARY KEY, session_id VARCHAR(64), user_id VARCHAR(64), title VARCHAR(100))"
            ))
        if user_first:
            _create_user_table(engine)
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            for migration in MIGRATIONS:
                _run(engine, migration, "upgrade")
        assert inspect(engine).has_table("plugin_connections")
        assert inspect(engine).has_table("plugin_permissions")
        assert inspect(engine).has_table("tool_audit_log")
        assert "tenant_id" in {c["name"] for c in inspect(engine).get_columns("chat_sessions")}
        if not user_first:
            assert any("deferred" in str(item.message).casefold() or "users" in str(item.message).casefold() for item in captured)
            _create_user_table(engine)
        with engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO plugin_connections(user_id, plugin_name, tenant_id) VALUES ('user-1', 'teams', 'default')"
            ))
        import importlib.util as util
        backfill_spec = util.spec_from_file_location("session_tenant_backfill_test", ROOT / "session" / "scripts" / "backfill_plugin_tenants.py")
        backfill_module = util.module_from_spec(backfill_spec)
        assert backfill_spec.loader is not None
        backfill_spec.loader.exec_module(backfill_module)
        with engine.begin() as connection:
            first = backfill_module.backfill_connection(connection)
        with engine.begin() as connection:
            second = backfill_module.backfill_connection(connection)
        with engine.connect() as connection:
            assert connection.execute(text(
                "SELECT tenant_id FROM plugin_connections WHERE user_id='user-1' AND plugin_name='teams'"
            )).scalar_one() == "tenant-a"
        assert first["plugin_connections"] == 1
        assert second["plugin_connections"] == 1
        # Every downgrade in reverse order succeeds on SQLite as well.
        for migration in reversed(MIGRATIONS):
            _run(engine, migration, "downgrade")
    finally:
        engine.dispose()


@pytest.mark.parametrize("user_first", [False, True], ids=["session-before-user", "user-before-session"])
def test_session_tenant_migrations_are_order_independent_and_downgradeable(user_first):
    _exercise_order(user_first)
