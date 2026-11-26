"""Idempotent document-ingestion handler.

Large extracted payloads are staged on a shared disk volume; RabbitMQ carries
only a small reference. Inline payloads remain supported for compatibility.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, TypedDict

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from sharedlib.base import BaseHandler
from sharedlib.db.models import Document, DocumentStatus
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from package.app.db import get_sync_session
from package.app.managers.ingest import compute_hash, ingest_text_with_id, delete_document
from package.app.managers.retriever import invalidate_search_cache
from package.app.settings import settings
from package.app.managers.vector_store import run_on_vector_loop

logger = logging.getLogger(__name__)

_STALE_PROCESSING_MINUTES = 30


class Request(TypedDict, total=False):
    text: str
    source: Optional[str]
    file_type: Optional[str]
    file_size: Optional[int]
    mime_type: Optional[str]
    user_id: Optional[str]
    doc_id: Optional[str]
    s3_key: Optional[str]
    page_chunks: Optional[list]
    segments: Optional[list[dict]]
    staging_path: Optional[str]
    tenant_id: Optional[str]
    content_hash: Optional[str]


class IngestFileHandler(BaseHandler):
    @staticmethod
    def name():
        return "ingest_file"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {}) or {}
        tenant_id, tenant_error = require_tenant(request)
        if tenant_error is not None:
            return tenant_error
        staging_path = request.get("staging_path")
        try:
            staged = self._load_staged(staging_path)
            text = str(staged.get("text") or request.get("text") or "")
            if not text.strip():
                return ServiceResponse(400, "Missing or empty text content")

            source = str(request.get("source") or "unknown").strip()
            if not source or len(source) > 255:
                return ServiceResponse(422, "Document source must be between 1 and 255 characters")
            file_type = str(request.get("file_type") or "txt")
            file_size = request.get("file_size")
            if file_size is not None and int(file_size) > settings.MAX_DOCUMENT_SIZE_BYTES:
                return ServiceResponse(413, "File exceeds the configured document size limit")
            mime_type = str(request.get("mime_type") or "application/octet-stream")
            user_id = request.get("user_id")
            s3_key = request.get("s3_key")
            raw_page_chunks = staged.get("page_chunks") or request.get("page_chunks") or []
            page_chunks = [
                (row[0], row[1])
                for row in raw_page_chunks
                if isinstance(row, (list, tuple)) and len(row) >= 2 and str(row[0]).strip()
            ]
            segments = staged.get("segments") or request.get("segments") or None
            content_hash = str(request.get("content_hash") or compute_hash(text))[:64]

            doc_id = self._create_document(
                request=request,
                source=source,
                file_type=file_type,
                file_size=file_size,
                mime_type=mime_type,
                user_id=user_id,
                s3_key=s3_key,
                content_hash=content_hash,
                tenant_id=tenant_id,
            )
            if not doc_id:
                existing = self._find_existing(content_hash, user_id, tenant_id)
                return ServiceResponse(409, f"Duplicate document: '{existing}'")

            try:
                _, chunk_count = run_on_vector_loop(
                    ingest_text_with_id(
                        text,
                        source,
                        doc_id,
                        user_id=user_id,
                        page_chunks=page_chunks or None,
                        segments=segments,
                    ),
                    timeout=120,
                )
            except Exception as exc:
                logger.error("File ingest failed doc_id=%s: %s", doc_id, exc)
                self._mark_failed(doc_id, tenant_id, exc)
                # Best-effort: remove any partial vectors written before the failure.
                try:
                    run_on_vector_loop(delete_document(doc_id, tenant_id), timeout=30)
                except Exception as vec_exc:
                    logger.warning("Vector cleanup after ingest failure doc_id=%s: %s", doc_id, vec_exc)
                return ServiceResponse(422, "File ingestion failed")

            with get_sync_session() as db:
                doc = db.execute(select(Document).where(
                    Document.doc_id == doc_id, Document.tenant_id == tenant_id,
                )).scalars().first()
                if doc:
                    doc.chunk_count = chunk_count
                    doc.status = DocumentStatus.COMPLETED
                    doc.updated_at = datetime.now(timezone.utc)
                    db.commit()
            invalidate_search_cache()

            return ServiceResponse(201, {
                "doc_id": doc_id,
                "source": source,
                "chunk_count": chunk_count,
                "status": DocumentStatus.COMPLETED.value,
            })
        except ValueError as exc:
            return ServiceResponse(422, str(exc))
        except Exception as exc:
            logger.exception("Unhandled file-ingest error corr_id=%s: %s", corr_id, exc)
            return ServiceResponse(500, "File ingestion failed")
        finally:
            self._remove_staged(staging_path)

    @staticmethod
    def _find_existing(content_hash: str, user_id: str | None, tenant_id: str) -> str:
        with get_sync_session() as db:
            existing = db.execute(
                select(Document.source).where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status != DocumentStatus.FAILED,
                )
            ).scalar_one_or_none()
        return str(existing or "an existing document")

    @staticmethod
    def _remove_vectors_best_effort(doc_id: str, tenant_id: str) -> None:
        """Delete vectors for doc_id; log but never raise."""
        try:
            run_on_vector_loop(delete_document(doc_id, tenant_id), timeout=30)
        except Exception as exc:
            logger.warning("Vector removal failed doc_id=%s: %s", doc_id, exc)

    @staticmethod
    def _create_document(
        *,
        request: Request,
        source: str,
        file_type: str,
        file_size: int | None,
        mime_type: str,
        user_id: str | None,
        s3_key: str | None,
        content_hash: str,
        tenant_id: str,
    ) -> str | None:
        stale_cutoff = datetime.now(timezone.utc) - timedelta(minutes=_STALE_PROCESSING_MINUTES)
        with get_sync_session() as db:
            existing = db.execute(
                select(Document).where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status != DocumentStatus.FAILED,
                )
            ).scalars().first()

            if existing:
                # A PROCESSING row older than the stale threshold is treated as
                # abandoned: remove its vectors then let the new upload replace it.
                if (
                    existing.status == DocumentStatus.PROCESSING
                    and existing.updated_at is not None
                    and existing.updated_at.replace(tzinfo=timezone.utc
                        if existing.updated_at.tzinfo is None else existing.updated_at.tzinfo)
                    < stale_cutoff
                ):
                    stale_id = existing.doc_id
                    db.delete(existing)
                    db.commit()
                    IngestFileHandler._remove_vectors_best_effort(stale_id, tenant_id)
                    # Fall through to create a fresh row below.
                else:
                    return None

            # Remove any FAILED row for the same hash so the new upload can proceed.
            failed_rows = db.execute(
                select(Document).where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status == DocumentStatus.FAILED,
                )
            ).scalars().all()
            for failed_doc in failed_rows:
                IngestFileHandler._remove_vectors_best_effort(failed_doc.doc_id, tenant_id)
            db.execute(
                Document.__table__.delete().where(
                    Document.content_hash == content_hash,
                    Document.user_id == user_id,
                    Document.tenant_id == tenant_id,
                    Document.status == DocumentStatus.FAILED,
                )
            )

            doc_id = str(request.get("doc_id") or uuid.uuid4())
            db.add(Document(
                doc_id=doc_id,
                user_id=user_id,
                tenant_id=tenant_id,
                source=source,
                chunk_count=0,
                status=DocumentStatus.PROCESSING,
                file_type=file_type,
                mime_type=mime_type,
                file_size=file_size,
                content_hash=content_hash,
                s3_key=s3_key,
                updated_at=datetime.now(timezone.utc),
            ))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                return None
            return doc_id

    @staticmethod
    def _mark_failed(doc_id: str, tenant_id: str, exc: Exception) -> None:
        with get_sync_session() as db:
            doc = db.execute(select(Document).where(
                Document.doc_id == doc_id, Document.tenant_id == tenant_id,
            )).scalars().first()
            if doc:
                doc.status = DocumentStatus.FAILED
                doc.error_message = str(exc)[:500]
                doc.updated_at = datetime.now(timezone.utc)
                db.commit()

    @staticmethod
    def _load_staged(path_value: str | None) -> dict:
        if not path_value:
            return {}
        root = Path(settings.INGEST_STAGING_ROOT).resolve()
        path = Path(path_value).resolve()
        if root not in path.parents:
            raise ValueError("Invalid ingestion staging path")
        try:
            with path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except FileNotFoundError as exc:
            raise ValueError("Staged document content is no longer available") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Staged document content is invalid") from exc
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _remove_staged(path_value: str | None) -> None:
        if not path_value:
            return
        root = Path(settings.INGEST_STAGING_ROOT).resolve()
        path = Path(path_value).resolve()
        if root not in path.parents:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Unable to remove staging file path=%s", path)
