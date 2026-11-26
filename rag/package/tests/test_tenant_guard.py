from __future__ import annotations

from package.app.handlers._tenant import require_tenant
from package.app.settings import settings


def test_missing_tenant_rejected_by_default(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DEFAULT_TENANT_FALLBACK", False)
    tenant_id, error = require_tenant({})
    assert tenant_id == ""
    assert error == {"code": 400, "response": {"message": "tenant_id is required"}}


def test_empty_tenant_rejected_by_default(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DEFAULT_TENANT_FALLBACK", False)
    tenant_id, error = require_tenant({"tenant_id": "  "})
    assert tenant_id == ""
    assert error["code"] == 400


def test_legacy_default_tenant_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DEFAULT_TENANT_FALLBACK", True)
    tenant_id, error = require_tenant({})
    assert tenant_id == "default"
    assert error is None


def test_explicit_tenant_is_preserved(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DEFAULT_TENANT_FALLBACK", False)
    tenant_id, error = require_tenant({"tenant_id": "tenant-A"})
    assert tenant_id == "tenant-A"
    assert error is None
