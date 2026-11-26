"""JWT-gateway mediated CRUD handlers for scoped saved user memories."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update

from package.app.db import get_sync_session
from package.app.settings import settings
from sharedlib.base import BaseHandler
from sharedlib.db.models import User, UserMemory, UserMemorySetting
from sharedlib.responses import ServiceResponse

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


def _identity(request: dict) -> tuple[str, str] | None:
    tenant_id = str(request.get("tenant_id") or "default").strip()[:64]
    user_id = str(request.get("user_id") or "").strip()[:64]
    return (tenant_id, user_id) if tenant_id and user_id else None


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join("".join(ch for ch in value if ch.isprintable()).split())
    if not cleaned or len(cleaned) > 200 or any(pattern.search(cleaned) for pattern in _SENSITIVE_PATTERNS):
        return None
    return cleaned


def _clean_category(value: Any) -> str | None:
    value = str(value or "").strip().lower()
    return value if value in _ALLOWED_CATEGORIES else None


def _active_user(db, tenant_id: str, user_id: str) -> bool:
    return db.execute(select(User.user_id).where(
        User.tenant_id == tenant_id, User.user_id == user_id, User.is_active.is_(True),
    ).with_for_update()).scalar_one_or_none() is not None


def _payload(row: UserMemory) -> dict:
    return {
        "id": int(row.id), "text": row.text, "category": row.category, "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _make_room(db, tenant_id: str, user_id: str) -> int | None:
    count = int(db.execute(select(func.count(UserMemory.id)).where(
        UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
    )).scalar_one() or 0)
    if count < settings.USER_MEMORY_MAX_ACTIVE:
        return None
    oldest_auto = db.execute(select(UserMemory).where(
        UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
        UserMemory.is_active.is_(True), UserMemory.source == "auto",
    ).order_by(func.coalesce(UserMemory.last_used_at, UserMemory.created_at).asc()).limit(1)).scalars().first()
    if oldest_auto is None:
        return -1
    oldest_auto.is_active = False
    oldest_auto.updated_at = datetime.now(timezone.utc)
    db.add(oldest_auto)
    return int(oldest_auto.id)


class UserMemoryGetHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_get"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        if not identity:
            return ServiceResponse(400, "Missing user identity")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            enabled = db.execute(select(UserMemorySetting.memory_enabled).where(
                UserMemorySetting.tenant_id == tenant_id, UserMemorySetting.user_id == user_id,
            )).scalar_one_or_none()
            rows = db.execute(select(UserMemory).where(
                UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
            ).order_by(UserMemory.last_used_at.desc().nullslast(), UserMemory.created_at.desc()).limit(settings.USER_MEMORY_MAX_ACTIVE)).scalars().all()
            return ServiceResponse(200, {
                "memory_enabled": settings.USER_MEMORY_ENABLED_DEFAULT if enabled is None else bool(enabled),
                "memories": [_payload(row) for row in rows],
            })


class UserMemoryAddHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_add"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        text = _clean_text(request.get("text"))
        category = _clean_category(request.get("category"))
        if not identity or not text or not category:
            return ServiceResponse(400, "A valid memory text and category are required")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            duplicate = db.execute(select(UserMemory.id).where(
                UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
                UserMemory.is_active.is_(True), func.lower(UserMemory.text) == text.casefold(),
            )).scalar_one_or_none()
            if duplicate is not None:
                return ServiceResponse(409, "That memory already exists")
            evicted_id = _make_room(db, tenant_id, user_id)
            if evicted_id == -1:
                return ServiceResponse(409, "Memory limit reached; remove a saved memory before adding another")
            now = datetime.now(timezone.utc)
            row = UserMemory(
                tenant_id=tenant_id, user_id=user_id, text=text, category=category, source="user",
                created_at=now, updated_at=now, is_active=True,
            )
            db.add(row)
            db.flush()
            payload = _payload(row)
            db.commit()
            logger.info("user_memory_created tenant=%s user=%s memory_id=%s replaced_auto=%s", tenant_id, user_id, row.id, bool(evicted_id))
            return ServiceResponse(201, payload)


class UserMemoryUpdateHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_update"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        text = _clean_text(request.get("text"))
        category = _clean_category(request.get("category"))
        try:
            memory_id = int(request.get("memory_id"))
        except (TypeError, ValueError):
            memory_id = 0
        if not identity or not memory_id or not text or not category:
            return ServiceResponse(400, "A valid memory id, text and category are required")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            row = db.execute(select(UserMemory).where(
                UserMemory.id == memory_id, UserMemory.tenant_id == tenant_id,
                UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
            )).scalars().first()
            if row is None:
                return ServiceResponse(404, "Memory not found")
            duplicate = db.execute(select(UserMemory.id).where(
                UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id,
                UserMemory.is_active.is_(True), UserMemory.id != memory_id,
                func.lower(UserMemory.text) == text.casefold(),
            )).scalar_one_or_none()
            if duplicate is not None:
                return ServiceResponse(409, "That memory already exists")
            row.text = text
            row.category = category
            row.source = "user"
            row.updated_at = datetime.now(timezone.utc)
            db.add(row)
            payload = _payload(row)
            db.commit()
            logger.info("user_memory_updated tenant=%s user=%s memory_id=%s", tenant_id, user_id, memory_id)
            return ServiceResponse(200, payload)


class UserMemoryDeleteHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_delete"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        try:
            memory_id = int(request.get("memory_id"))
        except (TypeError, ValueError):
            memory_id = 0
        if not identity or not memory_id:
            return ServiceResponse(400, "Missing memory id")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            row = db.execute(select(UserMemory).where(
                UserMemory.id == memory_id, UserMemory.tenant_id == tenant_id,
                UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
            )).scalars().first()
            if row is None:
                return ServiceResponse(404, "Memory not found")
            row.is_active = False
            row.updated_at = datetime.now(timezone.utc)
            db.add(row)
            db.commit()
            logger.info("user_memory_deleted tenant=%s user=%s memory_id=%s", tenant_id, user_id, memory_id)
            return ServiceResponse(200, {"deleted_id": memory_id})


class UserMemoryClearHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_clear"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        if not identity:
            return ServiceResponse(400, "Missing user identity")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            result = db.execute(update(UserMemory).where(
                UserMemory.tenant_id == tenant_id, UserMemory.user_id == user_id, UserMemory.is_active.is_(True),
            ).values(is_active=False, updated_at=datetime.now(timezone.utc)))
            deleted_count = int(result.rowcount or 0)
            db.commit()
            logger.info("user_memory_cleared tenant=%s user=%s count=%d", tenant_id, user_id, deleted_count)
            return ServiceResponse(200, {"deleted_count": deleted_count})


class UserMemorySetEnabledHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_memory_set_enabled"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        identity = _identity(request)
        enabled = request.get("enabled")
        if not identity or not isinstance(enabled, bool):
            return ServiceResponse(400, "A valid enabled flag is required")
        tenant_id, user_id = identity
        with get_sync_session() as db:
            if not _active_user(db, tenant_id, user_id):
                return ServiceResponse(404, "User not found")
            row = db.execute(select(UserMemorySetting).where(
                UserMemorySetting.tenant_id == tenant_id, UserMemorySetting.user_id == user_id,
            )).scalars().first()
            now = datetime.now(timezone.utc)
            if row is None:
                row = UserMemorySetting(tenant_id=tenant_id, user_id=user_id, memory_enabled=enabled, updated_at=now)
            else:
                row.memory_enabled = enabled
                row.updated_at = now
            db.add(row)
            db.commit()
            logger.info("user_memory_setting_updated tenant=%s user=%s enabled=%s", tenant_id, user_id, enabled)
            return ServiceResponse(200, {"memory_enabled": enabled})
