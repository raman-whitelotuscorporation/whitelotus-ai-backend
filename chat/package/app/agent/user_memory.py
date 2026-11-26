"""Small, scoped long-term user memory helpers (no embeddings or vector store)."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select, update

from package.app.db import get_sync_session
from package.app.settings import settings
from sharedlib.db.models import User, UserMemory, UserMemorySetting

logger = logging.getLogger(__name__)
_ALLOWED_CATEGORIES = {"preference", "profile", "project", "other"}
_SENSITIVE_PATTERNS = (
    re.compile(r"\b(?:password|passcode|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret[_ -]?key)\b", re.I),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.I),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}\b", re.I),
    re.compile(r"(?<!\d)(?:\d[ -]?){8,18}\d(?!\d)"),
    re.compile(r"\b\d{12}\b"),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I),
    re.compile(r"\b[A-Z]{1,2}\d{6,9}\b", re.I),
)


def _normalise_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join("".join(ch for ch in value if ch.isprintable()).split())
    if not cleaned or len(cleaned) > 200:
        return None
    if any(pattern.search(cleaned) for pattern in _SENSITIVE_PATTERNS):
        return None
    return cleaned


def _category(value: Any) -> str | None:
    category = str(value or "").strip().lower()
    return category if category in _ALLOWED_CATEGORIES else None


def _memory_payload(row: UserMemory) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "text": row.text,
        "category": row.category,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def load_user_memory_context_sync(tenant_id: str, user_id: str, *, touch: bool = True) -> dict[str, Any]:
    """Read enabled state and the newest 20 facts in one indexed SELECT."""
    if not tenant_id or not user_id:
        return {"enabled": False, "memories": [], "text": ""}
    now = datetime.now(timezone.utc)
    try:
        with get_sync_session() as db:
            stmt = (
                select(UserMemorySetting.memory_enabled, UserMemory)
                .select_from(User)
                .outerjoin(
                    UserMemorySetting,
                    and_(UserMemorySetting.tenant_id == User.tenant_id, UserMemorySetting.user_id == User.user_id),
                )
                .outerjoin(
                    UserMemory,
                    and_(
                        UserMemory.tenant_id == User.tenant_id, UserMemory.user_id == User.user_id,
                        UserMemory.is_active.is_(True),
                        (or_(UserMemorySetting.memory_enabled.is_(True), UserMemorySetting.memory_enabled.is_(None))
                         if settings.USER_MEMORY_ENABLED_DEFAULT else UserMemorySetting.memory_enabled.is_(True)),
                    ),
                )
                .where(User.tenant_id == tenant_id, User.user_id == user_id, User.is_active.is_(True))
                .order_by(UserMemory.last_used_at.desc().nullslast(), UserMemory.created_at.desc())
                .limit(settings.USER_MEMORY_CONTEXT_MAX_ITEMS)
            )
            rows = db.execute(stmt).all()
            if not rows:
                return {"enabled": False, "memories": [], "text": ""}
            enabled_value = rows[0][0]
            enabled = settings.USER_MEMORY_ENABLED_DEFAULT if enabled_value is None else bool(enabled_value)
            memories = [row[1] for row in rows if row[1] is not None] if enabled else []
            payload = [_memory_payload(row) for row in memories]
            if touch and payload:
                threshold = now - timedelta(hours=1)
                db.execute(
                    update(UserMemory)
                    .where(
                        UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
                        UserMemory.id.in_([item["id"] for item in payload]), UserMemory.is_active.is_(True),
                        or_(UserMemory.last_used_at.is_(None), UserMemory.last_used_at < threshold),
                    )
                    .values(last_used_at=now)
                )
                db.commit()
            text = "\n".join(f"- [{item['category']}] {item['text']}" for item in payload)
            return {"enabled": enabled, "memories": payload, "text": text[:settings.USER_MEMORY_CONTEXT_MAX_CHARS]}
    except Exception as exc:
        logger.warning("user_memory_context_load_failed error_type=%s", type(exc).__name__)
        return {"enabled": False, "memories": [], "text": ""}


def _apply_auto_operation(db, tenant_id: str, user_id: str, operation: dict[str, Any]) -> bool:
    op = str(operation.get("operation") or "").strip().lower()
    category = _category(operation.get("category"))
    text = _normalise_text(operation.get("text"))
    if op not in {"add", "update", "delete"}:
        return False

    if op == "delete":
        if operation.get("explicit_user_request") is not True:
            return False
        try:
            memory_id = int(operation.get("memory_id"))
        except (TypeError, ValueError):
            return False
        row = db.execute(select(UserMemory).where(
            UserMemory.id == memory_id, UserMemory.tenant_id == tenant_id,
            UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
        )).scalars().first()
        if row is None:
            return False
        row.is_active = False
        row.updated_at = datetime.now(timezone.utc)
        db.add(row)
        return True

    if not text or not category:
        return False

    if op == "update":
        try:
            memory_id = int(operation.get("memory_id"))
        except (TypeError, ValueError):
            return False
        row = db.execute(select(UserMemory).where(
            UserMemory.id == memory_id, UserMemory.tenant_id == tenant_id,
            UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
            UserMemory.source == "auto",
        )).scalars().first()
        if row is None:
            return False
        row.text = text
        row.category = category
        row.updated_at = datetime.now(timezone.utc)
        db.add(row)
        return True

    duplicate = db.execute(select(UserMemory.id).where(
        UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
        UserMemory.is_active.is_(True), func.lower(UserMemory.text) == text.casefold(),
    )).scalar_one_or_none()
    if duplicate is not None:
        return False

    count = int(db.execute(select(func.count(UserMemory.id)).where(
        UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
    )).scalar_one() or 0)
    if count >= settings.USER_MEMORY_MAX_ACTIVE:
        oldest_auto = db.execute(select(UserMemory).where(
            UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
            UserMemory.is_active.is_(True), UserMemory.source == "auto",
        ).order_by(func.coalesce(UserMemory.last_used_at, UserMemory.created_at).asc()).limit(1)).scalars().first()
        if oldest_auto is None:
            return False
        oldest_auto.is_active = False
        oldest_auto.updated_at = datetime.now(timezone.utc)
        db.add(oldest_auto)

    db.add(UserMemory(
        tenant_id=tenant_id, user_id=user_id, text=text, category=category,
        source="auto", created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
        is_active=True,
    ))
    return True


def apply_memory_operations_sync(tenant_id: str, user_id: str, operations: Any) -> int:
    """Validate and apply at most six model-proposed operations under user scope."""
    if not tenant_id or not user_id or not isinstance(operations, list):
        return 0
    applied = 0
    try:
        with get_sync_session() as db:
            owner = db.execute(select(User.user_id).where(
                User.tenant_id == tenant_id, User.user_id == user_id, User.is_active.is_(True),
            ).with_for_update()).scalar_one_or_none()
            if owner is None:
                return 0
            setting = db.execute(select(UserMemorySetting.memory_enabled).where(
                UserMemorySetting.tenant_id == tenant_id, UserMemorySetting.user_id == user_id,
            )).scalar_one_or_none()
            enabled = settings.USER_MEMORY_ENABLED_DEFAULT if setting is None else bool(setting)
            if not enabled:
                return 0
            for operation in operations[:6]:
                if isinstance(operation, dict) and _apply_auto_operation(db, tenant_id, user_id, operation):
                    applied += 1
            if applied:
                db.commit()
            else:
                db.rollback()
        if applied:
            logger.info("user_memory_auto_mutations tenant=%s user=%s count=%d", tenant_id, user_id, applied)
        return applied
    except Exception as exc:
        logger.warning("user_memory_auto_mutation_failed error_type=%s", type(exc).__name__)
        return 0
