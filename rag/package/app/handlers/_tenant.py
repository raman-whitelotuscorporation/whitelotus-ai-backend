"""Fail-closed tenant resolution for internal RAG handlers."""
from __future__ import annotations

from sharedlib.responses import ServiceResponse
from package.app.settings import settings


def require_tenant(request: dict) -> tuple[str, ServiceResponse | None]:
    tenant_id = str((request or {}).get("tenant_id") or "").strip()
    if tenant_id:
        if len(tenant_id) > 64:
            return "", ServiceResponse(400, "tenant_id is invalid")
        return tenant_id, None
    if bool(settings.ALLOW_DEFAULT_TENANT_FALLBACK):
        return "default", None
    return "", ServiceResponse(400, "tenant_id is required")
