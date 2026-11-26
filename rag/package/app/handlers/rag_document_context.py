"""Return all indexed chunks for one visible document, preserving order."""
from __future__ import annotations

import logging
import re

from sqlalchemy import text

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from package.app.db import get_sync_session
from package.app.settings import settings

logger = logging.getLogger(__name__)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validated_table_name(value: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"Invalid PGVECTOR_TABLE value: {value!r}")
    return value


class DocumentContextHandler(BaseHandler):
    @staticmethod
    def name():
        return "document_get_context"

    def process(self, data: dict, corr_id: str):
        req = data.get("request", {}) or {}
        tenant_id, tenant_error = require_tenant(req)
        if tenant_error is not None:
            return tenant_error
        doc_id = req.get("doc_id")
        user_id = req.get("user_id")
        user_role = str(req.get("user_role") or "MEMBER").upper()
        try:
            offset = max(0, int(req.get("offset") or 0))
            limit = min(50, max(1, int(req.get("limit") or 30)))
        except (TypeError, ValueError):
            return ServiceResponse(400, "offset and limit must be valid integers")
        if not doc_id or not user_id:
            return ServiceResponse(400, "doc_id and user_id are required")

        try:
            table_name = _validated_table_name(settings.PGVECTOR_TABLE)
            with get_sync_session() as db:
                # Authorization is checked against the document metadata first.
                doc_row = db.execute(
                    text("""
                        SELECT doc_id, source, status, company_visible, user_id, tenant_id
                        FROM documents
                        WHERE doc_id = :doc_id AND tenant_id = :tenant_id
                        LIMIT 1
                    """),
                    {"doc_id": doc_id, "tenant_id": tenant_id},
                ).mappings().first()
                if not doc_row:
                    return ServiceResponse(404, "Document not found")

                allowed = (
                    user_role == "ADMIN"
                    or doc_row["user_id"] == user_id
                    or bool(doc_row["company_visible"])
                )
                if not allowed:
                    return ServiceResponse(403, "You are not authorized to access this document")
                if str(doc_row["status"]) not in {"COMPLETED", "DocumentStatus.COMPLETED"} and getattr(doc_row["status"], "value", doc_row["status"]) != "COMPLETED":
                    return ServiceResponse(409, "Document is not ready yet")

                total = db.execute(
                    text(f"""
                        SELECT COUNT(*)
                        FROM {table_name} c
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE c.doc_id = :doc_id AND d.tenant_id = :tenant_id
                          AND (d.user_id = :user_id OR d.company_visible = TRUE OR :is_admin = TRUE)
                    """),
                    {"doc_id": doc_id, "tenant_id": tenant_id, "user_id": user_id, "is_admin": user_role == "ADMIN"},
                ).scalar_one()
                rows = db.execute(
                    text(f"""
                        SELECT c.chunk_id, c.doc_id, c.source, c.chunk_index, c.content, c.page_number, c.metadata
                        FROM {table_name} c
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE c.doc_id = :doc_id AND d.tenant_id = :tenant_id
                          AND (d.user_id = :user_id OR d.company_visible = TRUE OR :is_admin = TRUE)
                        ORDER BY c.chunk_index ASC
                        LIMIT :limit OFFSET :offset
                    """),
                    {"doc_id": doc_id, "tenant_id": tenant_id, "user_id": user_id,
                     "is_admin": user_role == "ADMIN", "limit": limit, "offset": offset},
                ).mappings().all()
        except ValueError:
            return ServiceResponse(500, "Invalid document context configuration")
        except Exception as exc:
            logger.exception("Document context fetch failed doc_id=%s user_id=%s: %s", doc_id, user_id, exc)
            return ServiceResponse(500, "Failed to load document context")

        if not rows and offset == 0:
            return ServiceResponse(404, "Document has no indexed content")
        next_offset = offset + len(rows) if offset + len(rows) < total else None

        return ServiceResponse(200, {
            "doc_id": doc_id,
            "source": rows[0]["source"] if rows else doc_row["source"],
            "offset": offset,
            "limit": limit,
            "total_chunks": total,
            "next_offset": next_offset,
            "chunks": [
                {
                    "chunk_id": row["chunk_id"],
                    "chunk_index": row["chunk_index"],
                    "content": row["content"],
                    "page_number": row["page_number"],
                    "metadata": row["metadata"] or {},
                }
                for row in rows
            ],
        })
