from __future__ import annotations
import hashlib
import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile, File, Form

from package.app.api.call_service import acall_service
from package.app.document_extractor import SUPPORTED_EXTENSIONS, extract_document
from package.app.auth.auth_bearer import JWTBearer
from package.app.s3 import upload_file as s3_upload, delete_file as s3_delete
from package.app.schemas import (
    IngestRequestSchema,
    IngestResponseSchema,
    SearchRequestSchema,
    SearchResponseSchema,
    DocumentInfoSchema,
    BaseResponseSchema,
)
from package.app.settings import settings
from package.app.ingest_staging import stage

logger = logging.getLogger(__name__)

rag_router = APIRouter(
    prefix="/rag",
    tags=["rag"],
    dependencies=[Depends(JWTBearer())],
)

MAX_DOCUMENT_SIZE_MB = settings.MAX_DOCUMENT_SIZE_MB
_MAX_FILE_SIZE = MAX_DOCUMENT_SIZE_MB * 1024 * 1024


def _get_user_role(request: Request) -> str:
    creds = getattr(request.state, "credentials", None) or {}
    return str(creds.get("role") or creds.get("user_role") or "MEMBER").upper()


def _get_user_id(request: Request) -> str | None:
    """Extract user_id from JWT payload attached by JWTBearer."""
    creds = getattr(request.state, "credentials", None) or {}
    return creds.get("sub") or creds.get("user_id")


def _get_tenant_id(request: Request) -> str:
    creds = getattr(request.state, "credentials", None) or {}
    return str(creds.get("tenant_id") or creds.get("org_id") or settings.DEFAULT_TENANT_ID)[:64]


def _validate_source_label(source: str) -> str:
    value = str(source or "").strip()
    if not value:
        raise ValueError("Document source cannot be empty.")
    if len(value) > 255:
        raise ValueError("Document source must not exceed 255 characters.")
    return value


@rag_router.post("/ingest")
async def ingest(
    req: IngestRequestSchema,
    request: Request,
    response: Response,
) -> IngestResponseSchema | BaseResponseSchema:
    user_id = _get_user_id(request)
    data = await acall_service(
        request_data={
            "method": "ingest_text",
            "request": {"text": req.text, "source": req.source, "user_id": user_id, "user_role": _get_user_role(request), "tenant_id": _get_tenant_id(request)},
        },
        destination=settings.EXCHANGE_RAG,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = data["code"]
    if data["code"] == 409:
        return {"message": "Document already exists."}
    return data["response"]


@rag_router.post("/ingest/file")
async def ingest_file(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    source: str = Form(default=""),
) -> IngestResponseSchema | BaseResponseSchema:
    user_id = _get_user_id(request)
    if not user_id:
        response.status_code = 401
        return {"message": "Authentication required."}
    original_filename = file.filename or "unknown"
    try:
        filename = _validate_source_label(source or original_filename)
    except ValueError as exc:
        response.status_code = 422
        return {"message": str(exc)}
    ext = Path(original_filename).suffix.casefold()

    if ext not in SUPPORTED_EXTENSIONS:
        response.status_code = 400
        return {
            "message": (
                f"File type '{ext or 'unknown'}' is not supported. "
                f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
            )
        }

    raw = bytearray()
    remaining = _MAX_FILE_SIZE + 1
    while remaining > 0:
        chunk = await file.read(min(1024 * 1024, remaining))
        if not chunk:
            break
        raw.extend(chunk)
        if len(raw) > _MAX_FILE_SIZE:
            response.status_code = 413
            return {"message": f"File too large. Maximum allowed size is {MAX_DOCUMENT_SIZE_MB} MB."}
        remaining = _MAX_FILE_SIZE - len(raw)
    raw = bytes(raw)

    try:
        extracted = extract_document(raw, original_filename)
    except ValueError as exc:
        response.status_code = 422
        return {"message": str(exc)}
    except Exception as exc:
        logger.exception("Document extraction failed filename=%s", original_filename)
        response.status_code = 422
        return {"message": "The document could not be read. Please verify that it is a valid file."}

    if not extracted.text.strip():
        response.status_code = 400
        return {"message": "File has no extractable text."}

    doc_id_pre = str(uuid.uuid4())

    # Upload the original binary so the stored artifact remains the real file,
    # while the RAG service indexes only normalized text.
    s3_key: str | None = None
    try:
        s3_key = s3_upload(raw, f"{user_id}/{doc_id_pre}/{original_filename}", extracted.mime_type)
    except Exception as exc:
        logger.warning("S3 upload failed, continuing without S3: %s", exc)

    staging_path = None
    try:
        staging_path = stage({
            "doc_id": doc_id_pre,
            "text": extracted.text,
            "page_chunks": extracted.page_chunks,
            "segments": extracted.segments,
        })
    except Exception:
        if s3_key:
            s3_delete(s3_key)
        raise

    try:
        data = await acall_service(
            request_data={
                "method": "ingest_file",
                "request": {
                    "doc_id": doc_id_pre,
                    "source": filename,
                    "file_type": extracted.file_type,
                    "mime_type": extracted.mime_type,
                    "file_size": len(raw),
                    "content_hash": hashlib.sha256(raw).hexdigest(),
                    "user_id": user_id,
                    "tenant_id": _get_tenant_id(request),
                    "s3_key": s3_key,
                    "staging_path": staging_path,
                    "user_role": _get_user_role(request),
                },
            },
            destination=settings.EXCHANGE_RAG,
            source=settings.EXCHANGE_REST_API,
        )
    except Exception:
        try:
            Path(staging_path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Unable to remove staging file after broker failure path=%s", staging_path)
        if s3_key:
            s3_delete(s3_key)
        raise

    response.status_code = data["code"]
    if data["code"] == 409:
        try:
            Path(staging_path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Unable to remove duplicate staging file path=%s", staging_path)
        if s3_key:
            s3_delete(s3_key)
        return {"message": "This file is already in the knowledge base."}
    if data["code"] < 200 or data["code"] >= 300:
        try:
            Path(staging_path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Unable to remove staging file after ingest failure path=%s", staging_path)
        if s3_key:
            s3_delete(s3_key)
    return data["response"]


@rag_router.post("/search")
async def search(
    req: SearchRequestSchema,
    request: Request,
    response: Response,
) -> SearchResponseSchema | BaseResponseSchema:
    user_id = _get_user_id(request)
    data = await acall_service(
        request_data={
            "method": "search",
            "request": {"query": req.query, "top_k": req.top_k, "user_id": user_id, "user_role": _get_user_role(request), "tenant_id": _get_tenant_id(request)},
        },
        destination=settings.EXCHANGE_RAG,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = data["code"]
    return data["response"]


@rag_router.get("/documents")
async def list_documents(
    request: Request,
    response: Response,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[DocumentInfoSchema] | BaseResponseSchema:
    user_id = _get_user_id(request)
    data = await acall_service(
        request_data={
            "method": "document_get_all",
            "request": {"user_id": user_id, "user_role": _get_user_role(request), "tenant_id": _get_tenant_id(request), "limit": limit, "offset": offset},
        },
        destination=settings.EXCHANGE_RAG,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = data["code"]
    return data["response"]


@rag_router.delete("/document/{doc_id}")
async def delete_document(
    doc_id: str,
    request: Request,
    response: Response,
) -> BaseResponseSchema:
    user_id = _get_user_id(request)
    data = await acall_service(
        request_data={
            "method": "document_delete",
            "request": {"doc_id": doc_id, "user_id": user_id, "user_role": _get_user_role(request), "tenant_id": _get_tenant_id(request)},
        },
        destination=settings.EXCHANGE_RAG,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = data["code"]
    if data["code"] == 403:
        return {"message": "Not authorized to delete this document."}
    return data["response"]


@rag_router.post("/document/{doc_id}/publish")
async def publish_document(
    doc_id: str,
    request: Request,
    response: Response,
    published: bool = True,
):
    user_id = _get_user_id(request)
    data = await acall_service(
        request_data={
            "method": "document_publish",
            "request": {
                "doc_id": doc_id,
                "user_id": user_id,
                "user_role": _get_user_role(request),
                "tenant_id": _get_tenant_id(request),
                "company_visible": published,
            },
        },
        destination=settings.EXCHANGE_RAG,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = data["code"]
    return data["response"]
