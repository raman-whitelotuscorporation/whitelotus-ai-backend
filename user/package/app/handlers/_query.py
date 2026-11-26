"""Tenant-aware user query helpers used by internal service handlers."""
from __future__ import annotations

from sqlalchemy import false
from sqlalchemy.sql import Select
from sharedlib.db.models import User


def scope_user_query(statement: Select, request: dict) -> Select:
    """Apply tenant scope when supplied; older internal callers remain compatible."""
    request_data = request or {}
    tenant_id = str(request_data.get("tenant_id") or "").strip()
    if "tenant_id" in request_data:
        # Presence of the tenant field means the caller requested scoped access.
        # An absent/empty claim must fail closed, while legacy internal callers
        # that entirely omit this optional field keep their old behavior.
        if not tenant_id:
            return statement.where(false())
        return statement.where(User.tenant_id == tenant_id[:64])
    return statement
