"""Return documents visible to the requesting user.

Owners always see their own documents. Company-visible documents are visible to
all authenticated members. Admins also see all documents so they can publish or
unpublish them.
"""
from __future__ import annotations
import logging

from datetime import date, datetime, time, timezone

from sqlalchemy import func, or_, select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from sharedlib.db.models import Document
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class DocumentGetAllHandler(BaseHandler):
    @staticmethod
    def name():
        return "document_get_all"

    @staticmethod
    def _parse_date(value, *, upper: bool):
        if value in (None, ""):
            return None
        raw = str(value).strip()
        try:
            if len(raw) == 10:
                parsed_date = date.fromisoformat(raw)
                parsed = datetime.combine(
                    parsed_date, time.max if upper else time.min, tzinfo=timezone.utc,
                )
            else:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ValueError("date filters must be ISO dates or datetimes") from exc
        return parsed

    def process(self, data: dict, corr_id: str):
        req = data.get("request", {}) or {}
        tenant_id, tenant_error = require_tenant(req)
        if tenant_error is not None:
            return tenant_error
        user_id = req.get("user_id")
        user_role = str(req.get("user_role") or "MEMBER").upper()
        if not user_id:
            return ServiceResponse(400, "user_id is required")
        try:
            limit = max(1, min(int(req.get("limit") or 200), 1000))
            offset = max(0, int(req.get("offset") or 0))
            type_filter = str(req.get("type") or "").strip().casefold().lstrip(".")[:50]
            if type_filter and not all(ch.isalnum() or ch in {"+", "-", ".", "/"} for ch in type_filter):
                raise ValueError("type filter contains unsupported characters")
            date_from = self._parse_date(req.get("date_from"), upper=False)
            date_to = self._parse_date(req.get("date_to"), upper=True)
            name_contains = str(req.get("name_contains") or "").strip()[:255]
            if date_from and date_to and date_from > date_to:
                return ServiceResponse(400, "date_from must be on or before date_to")
        except (TypeError, ValueError):
            return ServiceResponse(400, "Invalid document filters or pagination values")

        with get_sync_session() as db:
            query = select(Document).where(Document.tenant_id == tenant_id).order_by(Document.created_at.desc())
            if user_role != "ADMIN":
                query = query.where(or_(Document.user_id == user_id, Document.company_visible.is_(True)))
            if type_filter:
                query = query.where(or_(
                    func.lower(func.replace(func.coalesce(Document.file_type, ""), ".", "")) == type_filter,
                    func.lower(func.coalesce(Document.mime_type, "")) == type_filter,
                    func.lower(func.coalesce(Document.mime_type, "")).like(f"%/{type_filter}"),
                    func.lower(Document.source).like(f"%.{type_filter}"),
                ))
            if date_from is not None:
                query = query.where(Document.created_at >= date_from)
            if date_to is not None:
                query = query.where(Document.created_at <= date_to)
            if name_contains:
                query = query.where(Document.source.contains(name_contains, autoescape=True))
            query = query.offset(offset).limit(limit)

            docs = db.execute(query).scalars().all()
            return ServiceResponse(200, [
                {
                    "doc_id": d.doc_id,
                    "source": d.source,
                    "chunk_count": d.chunk_count,
                    "status": d.status.value if hasattr(d.status, "value") else d.status,
                    "file_type": d.file_type,
                    "mime_type": d.mime_type,
                    "file_size": d.file_size,
                    "user_id": d.user_id,
                    "tenant_id": d.tenant_id,
                    "company_visible": bool(d.company_visible),
                    "created_at": d.created_at.isoformat() if d.created_at else None,
                    "updated_at": d.updated_at.isoformat() if d.updated_at else None,
                }
                for d in docs
            ])
