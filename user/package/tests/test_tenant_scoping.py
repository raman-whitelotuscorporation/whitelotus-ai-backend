"""Real SQLAlchemy SQLite tests for tenant-scoped administrative user access."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
import sys
import types

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

# The handlers receive their session through this module. The local development
# environment may not have the PostgreSQL driver installed; tests replace only
# the session factory with a real SQLite session, never the handler/queries.
if importlib.util.find_spec("psycopg2") is None:
    db_stub = types.ModuleType("package.app.db")
    db_stub.get_sync_session = lambda: None
    sys.modules.setdefault("package.app.db", db_stub)
if importlib.util.find_spec("bcrypt") is None:
    security_stub = types.ModuleType("package.app.security")
    security_stub.hash_password = lambda value: str(value)
    security_stub.verify_password = lambda raw, hashed: str(raw) == str(hashed)
    sys.modules.setdefault("package.app.security", security_stub)

from sharedlib.db.models import User
from sharedlib.enum.role import UserRole
from package.app.handlers import user_get_all, user_delete, user_update


@pytest.fixture

def admin_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def get_session():
        session = factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    for module in (user_get_all, user_delete, user_update):
        monkeypatch.setattr(module, "get_sync_session", get_session)

    with factory() as session:
        session.add_all([
            User(
                user_id="tenant-a-user", email="same-a@example.test",
                display_name="Tenant A", hashed_password="x", role=UserRole.ADMIN,
                is_active=True, tenant_id="tenant-A", timezone="Asia/Kolkata",
                timezone_source="profile", timezone_confirmed=True,
                created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
            ),
            User(
                user_id="tenant-b-user", email="same-b@example.test",
                display_name="Tenant B", hashed_password="x", role=UserRole.MEMBER,
                is_active=True, tenant_id="tenant-B", timezone="UTC",
                timezone_source="unknown", timezone_confirmed=False,
                created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
            ),
        ])
        session.commit()

    yield factory
    engine.dispose()


def test_tenant_admin_only_lists_users_in_own_tenant(admin_db):
    result = user_get_all.GetAllHandler().process(
        {"method": "get_all", "request": {"tenant_id": "tenant-A"}}, "test"
    )
    assert result["code"] == 200
    assert [row["user_id"] for row in result["response"]] == ["tenant-a-user"]


def test_tenant_admin_cannot_change_or_deactivate_cross_tenant_user(admin_db):
    update_result = user_update.UpdateRoleHandler().process(
        {"method": "update_role", "request": {
            "user_id": "tenant-b-user", "tenant_id": "tenant-A", "role": "ADMIN",
        }}, "test"
    )
    delete_result = user_delete.UserDeleteHandler().process(
        {"method": "user_delete", "request": {
            "user_id": "tenant-b-user", "tenant_id": "tenant-A",
        }}, "test"
    )
    assert update_result["code"] == 404
    assert delete_result["code"] == 404
    with admin_db() as session:
        user = session.execute(select(User).where(User.user_id == "tenant-b-user")).scalar_one()
        assert user.role == UserRole.MEMBER
        assert user.is_active is True


def test_same_tenant_admin_can_update_and_deactivate_user(admin_db):
    update_result = user_update.UpdateRoleHandler().process(
        {"method": "update_role", "request": {
            "user_id": "tenant-a-user", "tenant_id": "tenant-A", "role": "VIEWER",
        }}, "test"
    )
    delete_result = user_delete.UserDeleteHandler().process(
        {"method": "user_delete", "request": {
            "user_id": "tenant-a-user", "tenant_id": "tenant-A",
        }}, "test"
    )
    assert update_result["code"] == 200
    assert delete_result["code"] == 204
    with admin_db() as session:
        user = session.execute(select(User).where(User.user_id == "tenant-a-user")).scalar_one()
        assert user.role == UserRole.VIEWER
        assert user.is_active is False
