"""
rag/handlers/rag_document_delete.py
method: document_delete
Verifies user_id ownership before deleting — prevents cross-tenant deletion.
"""
from __future__ import annotations
import logging
from typing import TypedDict, Optional

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from sharedlib.db.models import Document
from package.app.db import get_sync_session
from package.app.managers.ingest import delete_document
from package.app.managers.vector_store import run_on_vector_loop
from package.app.managers.retriever import invalidate_search_cache
from package.app.s3 import delete_file as s3_delete_file

logger = logging.getLogger(__name__)


class Request(TypedDict):
    doc_id: str
    user_id: Optional[str]
    user_role: Optional[str]
    tenant_id: Optional[str]


class DocumentDeleteHandler(BaseHandler):
    @staticmethod
    def name():
        return "document_delete"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {})
        if not request or not request.get("doc_id"):
            return ServiceResponse(400, "Missing request data")

        tenant_id, tenant_error = require_tenant(request)
        if tenant_error is not None:
            return tenant_error
        doc_id = request["doc_id"]
        user_id = request.get("user_id")
        user_role = str(request.get("user_role") or "MEMBER").upper()

        with get_sync_session() as db:
            doc = db.execute(
                select(Document).where(
                    Document.doc_id == doc_id,
                    Document.tenant_id == tenant_id,
                )
            ).scalars().first()

            if not doc:
                # Idempotent: already gone is a success.
                return ServiceResponse(200, {"deleted": doc_id, "chunks_removed": 0})

            # Ownership check — deny by default when ownership cannot be established.
            if user_role != "ADMIN":
                if not user_id or not doc.user_id or doc.user_id != user_id:
                    logger.warning(
                        "Unauthorized delete attempt doc_id=%s owner=%s requester=%s",
                        doc_id, doc.user_id, user_id,
                    )
                    return ServiceResponse(403, "Not authorized to delete this document")

            try:
                deleted_chunks = run_on_vector_loop(delete_document(doc_id, tenant_id), timeout=60)
            except Exception as e:
                logger.error("PgVector delete failed doc_id=%s: %s", doc_id, e)
                return ServiceResponse(500, "Failed to remove document vectors")

            # Delete original file from S3 (no-op if s3_key is None or S3 not configured)
            s3_delete_file(doc.s3_key)

            db.delete(doc)
            db.commit()
            invalidate_search_cache()
            logger.info("Document deleted: %s chunks_removed=%s", doc_id, deleted_chunks)
            return ServiceResponse(200, {"deleted": doc_id, "chunks_removed": deleted_chunks})
