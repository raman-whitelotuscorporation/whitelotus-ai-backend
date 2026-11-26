"""Tenant-scoped lexical document mention aggregation."""
from __future__ import annotations

import base64
import logging

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.handlers._tenant import require_tenant
from package.app.managers.retriever import find_documents_mentioning_rows
from package.app.managers.vector_store import run_on_vector_loop

logger = logging.getLogger(__name__)


def _clamp_limit(value, default: int = 50, maximum: int = 100) -> int:
    try:
        result = int(default if value in (None, "") else value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if result < 1:
        raise ValueError("limit must be at least 1")
    return min(result, maximum)


def _page_result(items, *, total_known: int, next_page_token: str | None, limit: int) -> dict:
    return {
        "items": list(items), "total_known": max(0, int(total_known)),
        "next_page_token": next_page_token, "truncated": bool(next_page_token),
        "limits_applied": {"limit": limit},
        "completeness_note": "Hit counts are complete for each returned document within the tenant-visible, completed-document corpus.",
        "match_unit": "matching_chunks", "untrusted_content": True,
    }


def _decode_offset(token: str) -> int:
    if not token:
        return 0
    if len(token) > 128:
        raise ValueError("page_token is invalid")
    try:
        value = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("ascii")
        offset = int(value)
    except Exception as exc:
        raise ValueError("page_token is invalid") from exc
    if offset < 0:
        raise ValueError("page_token is invalid")
    return offset


def _encode_offset(offset: int) -> str | None:
    if offset <= 0:
        return None
    return base64.urlsafe_b64encode(str(offset).encode("ascii")).decode("ascii").rstrip("=")


class FindDocumentsMentioningHandler(BaseHandler):
    @staticmethod
    def name():
        return "find_documents_mentioning"

    def process(self, data: dict, corr_id: str):
        req = data.get("request", {}) or {}
        tenant_id, tenant_error = require_tenant(req)
        if tenant_error is not None:
            return tenant_error
        user_id = str(req.get("user_id") or "")
        user_role = str(req.get("user_role") or "MEMBER").upper()
        term = str(req.get("term") or "").strip()[:1000]
        if not user_id:
            return ServiceResponse(400, "user_id is required")
        if not term:
            return ServiceResponse(400, "term is required")
        try:
            limit = _clamp_limit(req.get("limit"), default=50, maximum=100)
            offset = _decode_offset(str(req.get("page_token") or ""))
            rows, total = run_on_vector_loop(
                find_documents_mentioning_rows(term, user_id, user_role, tenant_id, limit, offset),
                timeout=60,
            )
        except ValueError as exc:
            return ServiceResponse(400, str(exc))
        except Exception as exc:
            logger.warning("Document mention retrieval failed error_type=%s", type(exc).__name__)
            return ServiceResponse(502, "Document mention search is temporarily unavailable")

        next_offset = offset + len(rows)
        next_token = _encode_offset(next_offset) if next_offset < total else None
        return ServiceResponse(200, _page_result(
            rows, total_known=total, next_page_token=next_token, limit=limit,
        ))
