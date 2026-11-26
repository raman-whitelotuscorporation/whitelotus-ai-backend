"""
rag/handlers/rag_ingest.py
method: ingest_text
Stores user_id on document and chunks for tenant isolation.
"""
from __future__ import annotations
import uuid
import logging
from datetime import datetime, timezone
from typing import TypedDict, Optional

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from sharedlib.db.models import Document, DocumentStatus
from package.app.db import get_sync_session
from package.app.managers.ingest import ingest_text_with_id, compute_hash
from package.app.managers.retriever import invalidate_search_cache
from package.app.managers.vector_store import run_on_vector_loop

logger = logging.getLogger(__name__)


class Request(TypedDict):
    text: str
    source: Optional[str]
    user_id: Optional[str]
    tenant_id: Optional[str]


class IngestTextHandler(BaseHandler):
    @staticmethod
    def name():
        return "ingest_text"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {})
        if not request or not request.get("text") or not request["text"].strip():
            return ServiceResponse(400, "Missing request data")

        tenant_id, tenant_error = require_tenant(request)
        if tenant_error is not None:
            return tenant_error
        user_id = request.get("user_id")
        content_hash = compute_hash(request["text"])

        with get_sync_session() as db:
            # Duplicate check scoped to user — same content for different users is allowed
            existing = db.execute(
                select(Document).where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status != DocumentStatus.FAILED,
                )
            ).scalars().first()
            if existing:
                return ServiceResponse(409, f"Duplicate document: '{existing.source}'")

            # Clean up any prior FAILED attempt for the same content
            db.execute(
                Document.__table__.delete().where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status == DocumentStatus.FAILED,
                )
            )

            doc_id = str(uuid.uuid4())
            doc = Document(
                doc_id=doc_id,
                user_id=user_id,
                tenant_id=tenant_id,
                source=request.get("source", ""),
                chunk_count=0,
                status=DocumentStatus.PROCESSING,
                file_type="text",
                mime_type="text/plain",
                content_hash=content_hash,
                updated_at=datetime.now(timezone.utc),
            )
            db.add(doc)
            db.commit()

        try:
            _, chunk_count = run_on_vector_loop(
                ingest_text_with_id(
                    request["text"],
                    request.get("source", ""),
                    doc_id,
                    user_id=user_id,
                ),
                timeout=120,
            )
        except Exception as e:
            logger.error("Ingest failed doc_id=%s: %s", doc_id, e)
            with get_sync_session() as db:
                doc = db.execute(select(Document).where(Document.doc_id == doc_id, Document.tenant_id == tenant_id)).scalars().first()
                if doc:
                    doc.status = DocumentStatus.FAILED
                    doc.error_message = str(e)[:500]
                    doc.updated_at = datetime.now(timezone.utc)
                    db.commit()
            return ServiceResponse(422, "Text ingestion failed")

        with get_sync_session() as db:
            doc = db.execute(select(Document).where(Document.doc_id == doc_id, Document.tenant_id == tenant_id)).scalars().first()
            if doc:
                doc.chunk_count = chunk_count
                doc.status = DocumentStatus.COMPLETED
                doc.updated_at = datetime.now(timezone.utc)
                db.commit()

        invalidate_search_cache()

        return ServiceResponse(201, {
            "doc_id": doc_id,
            "source": request.get("source", ""),
            "chunk_count": chunk_count,
            "status": DocumentStatus.COMPLETED.value,
        })
