from __future__ import annotations
import json
import logging

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from sharedlib.db.models import Document, DocumentStatus
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class DocumentPublishHandler(BaseHandler):
    @staticmethod
    def name():
        return "document_publish"

    def process(self, data: dict, corr_id: str):
        req = data.get("request", {}) or {}
        tenant_id, tenant_error = require_tenant(req)
        if tenant_error is not None:
            return tenant_error
        user_id = req.get("user_id")
        user_role = str(req.get("user_role") or "MEMBER").upper()
        doc_id = req.get("doc_id")
        published = bool(req.get("company_visible", True))

        if not user_id or not doc_id:
            return ServiceResponse(400, "user_id and doc_id are required")

        if user_role != "ADMIN":
            return ServiceResponse(
                403,
                "Only administrators can publish company documents",
            )

        with get_sync_session() as db:
            doc = (
                db.query(Document)
                .filter(Document.doc_id == doc_id, Document.tenant_id == tenant_id)
                .first()
            )

            if not doc:
                return ServiceResponse(404, "Document not found")

            if doc.status != DocumentStatus.COMPLETED:
                return ServiceResponse(
                    409,
                    "Only completed documents can be published",
                )

            doc.company_visible = published
            db.commit()

            # Capture values BEFORE the session closes.
            result = {
                "doc_id": doc.doc_id,
                "source": doc.source,
                "company_visible": bool(doc.company_visible),
            }

        # Cache invalidation must not affect the successful publish operation.
        from package.app.managers.retriever import invalidate_search_cache
        invalidate_search_cache()

        return ServiceResponse(200, result)