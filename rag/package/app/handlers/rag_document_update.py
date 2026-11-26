"""
rag/handlers/rag_document_update.py
method: document_update_text
Replaces the text of a text-ingested document (delete vectors, re-ingest, same doc_id).
Documents created from an uploaded file are refused: their original file is the source of
truth and editing only the extracted text would make the two diverge.
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import Optional, TypedDict

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import Document, DocumentStatus
from package.app.db import get_sync_session
from package.app.handlers._tenant import require_tenant
from package.app.managers.ingest import compute_hash, delete_document, ingest_text_with_id
from package.app.managers.retriever import invalidate_search_cache
from package.app.managers.vector_store import run_on_vector_loop

logger = logging.getLogger(__name__)


class Request(TypedDict):
    doc_id: str
    text: str
    user_id: Optional[str]
    user_role: Optional[str]
    tenant_id: Optional[str]


class DocumentUpdateTextHandler(BaseHandler):
    @staticmethod
    def name():
        return "document_update_text"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {})
        text = str((request or {}).get("text") or "")
        if not request or not request.get("doc_id") or not text.strip():
            return ServiceResponse(400, "doc_id and non-empty text are required")

        tenant_id, tenant_error = require_tenant(request)
        if tenant_error is not None:
            return tenant_error
        doc_id = request["doc_id"]
        user_id = request.get("user_id")
        user_role = str(request.get("user_role") or "MEMBER").upper()

        with get_sync_session() as db:
            doc = db.execute(
                select(Document).where(Document.doc_id == doc_id, Document.tenant_id == tenant_id)
            ).scalars().first()
            if not doc:
                return ServiceResponse(404, "Document not found")
            if user_role != "ADMIN" and (not user_id or not doc.user_id or doc.user_id != user_id):
                logger.warning("Unauthorized update attempt doc_id=%s requester=%s", doc_id, user_id)
                return ServiceResponse(403, "Not authorized to update this document")
            if str(doc.file_type or "") != "text":
                return ServiceResponse(409, "Only documents created from text can be edited; re-upload the file instead")
            source = doc.source or ""
            owner = doc.user_id
            doc.status = DocumentStatus.PROCESSING
            doc.updated_at = datetime.now(timezone.utc)
            db.commit()

        try:
            run_on_vector_loop(delete_document(doc_id, tenant_id), timeout=60)
            _, chunk_count = run_on_vector_loop(
                ingest_text_with_id(text, source, doc_id, user_id=owner), timeout=120,
            )
        except Exception as exc:
            logger.error("Document update failed doc_id=%s: %s", doc_id, exc)
            with get_sync_session() as db:
                failed = db.execute(
                    select(Document).where(Document.doc_id == doc_id, Document.tenant_id == tenant_id)
                ).scalars().first()
                if failed:
                    failed.status = DocumentStatus.FAILED
                    failed.error_message = str(exc)[:500]
                    failed.updated_at = datetime.now(timezone.utc)
                    db.commit()
            return ServiceResponse(422, "Document update failed")

        with get_sync_session() as db:
            done = db.execute(
                select(Document).where(Document.doc_id == doc_id, Document.tenant_id == tenant_id)
            ).scalars().first()
            if done:
                done.chunk_count = chunk_count
                done.content_hash = compute_hash(text)
                done.status = DocumentStatus.COMPLETED
                done.error_message = None
                done.updated_at = datetime.now(timezone.utc)
                db.commit()

        invalidate_search_cache()
        return ServiceResponse(200, {
            "doc_id": doc_id, "source": source, "chunk_count": chunk_count,
            "status": DocumentStatus.COMPLETED.value,
        })
