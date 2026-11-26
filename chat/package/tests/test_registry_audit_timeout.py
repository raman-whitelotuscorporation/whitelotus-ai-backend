from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
import types

import pytest


# The uploaded source archives omit the sibling sharedlib package. These tiny
# import-only stubs let this isolated unit test load the registry; the tests
# replace the audit implementation and never perform database/provider access.
try:
    _sharedlib_spec = importlib.util.find_spec("sharedlib")
except ValueError:  # another isolated test already inserted a stub module
    _sharedlib_spec = None
if _sharedlib_spec is None:
    sharedlib = sys.modules.setdefault("sharedlib", types.ModuleType("sharedlib"))
    sharedlib.__path__ = []
    db = sys.modules.setdefault("sharedlib.db", types.ModuleType("sharedlib.db"))
    db.__path__ = []
    models = sys.modules.setdefault("sharedlib.db.models", types.ModuleType("sharedlib.db.models"))
    models.PluginPermission = type("PluginPermission", (), {})
    models.User = type("User", (), {})
    tenant_scope = sys.modules.setdefault("sharedlib.tenant_scope", types.ModuleType("sharedlib.tenant_scope"))
    tenant_scope.normalize_tenant_id = lambda value: value
    tenant_scope.tenant_matches = lambda expected, actual: expected == actual
    exception = sys.modules.setdefault("sharedlib.exception", types.ModuleType("sharedlib.exception"))
    exception.DataUnavailableError = RuntimeError


@pytest.mark.asyncio
async def test_audit_database_stall_is_bounded_and_does_not_raise(monkeypatch) -> None:
    from package.app.plugins.registry import PluginRegistry

    registry = PluginRegistry()
    monkeypatch.setattr("package.app.plugins.registry.AUDIT_WRITE_TIMEOUT_SECONDS", 0.02)

    async def never_finishes(**kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(registry, "_write_audit_impl", never_finishes)
    started = time.monotonic()
    await registry._write_audit(
        user_id="u1", plugin_name="email", tool_name="gmail_query",
        arguments={"query_text": "show unread emails"}, status="success",
        result_preview="Found emails", duration_ms=100, tenant_id="default",
    )

    assert time.monotonic() - started < 0.5


@pytest.mark.asyncio
async def test_audit_exception_is_best_effort_and_does_not_raise(monkeypatch) -> None:
    from package.app.plugins.registry import PluginRegistry

    registry = PluginRegistry()

    async def fails(**kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(registry, "_write_audit_impl", fails)
    await registry._write_audit(
        user_id="u1", plugin_name="email", tool_name="gmail_query",
        arguments={}, status="error", result_preview=None, duration_ms=100,
    )
