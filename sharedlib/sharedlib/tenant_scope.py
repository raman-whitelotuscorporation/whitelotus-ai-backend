"""Small, dependency-free helpers for consistent tenant identity scoping."""
from __future__ import annotations


def normalize_tenant_id(value: object, default: str = "default") -> str:
    """Return a bounded tenant identifier with the configured fallback."""
    normalized = str(value or default).strip()[:64]
    return normalized or str(default or "default")[:64]


def tenant_matches(requested: object | None, canonical: object | None) -> bool:
    """Allow an omitted tenant hint; reject a supplied value not owned by the user."""
    owner = normalize_tenant_id(canonical, default="")
    if not owner:
        return False
    if requested is None or not str(requested).strip():
        return True
    return normalize_tenant_id(requested, default="") == owner


def scoped_resource_key(
    prefix: str,
    tenant_id: object,
    user_id: object,
    resource_id: object,
    *,
    default_tenant: str = "default",
) -> str:
    """Build a stable tenant/user/resource key for cache and memory data."""
    safe_prefix = str(prefix or "resource").strip(":")[:80] or "resource"
    tenant = normalize_tenant_id(tenant_id, default_tenant)
    user = str(user_id or "_legacy").strip()[:64] or "_legacy"
    resource = str(resource_id or "").strip()[:128]
    return f"{safe_prefix}:{tenant}:{user}:{resource}"
