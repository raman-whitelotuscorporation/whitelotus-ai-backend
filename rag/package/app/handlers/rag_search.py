"""RAG hybrid search handler."""
from __future__ import annotations
from typing import TypedDict, Optional

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from package.app.managers.retriever import search_result
from package.app.managers.vector_store import run_on_vector_loop
from package.app.handlers._tenant import require_tenant


class Request(TypedDict):
    query: str
    top_k: Optional[int]
    user_id: Optional[str]
    user_role: Optional[str]
    source_filter: Optional[str]
    document_ids: list[str] | None
    tenant_id: Optional[str]


class SearchHandler(BaseHandler):
    @staticmethod
    def name():
        return "search"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {})
        if not request or not request.get("query"):
            return ServiceResponse(400, "Missing request data")
        user_id = request.get("user_id")
        if not user_id:
            return ServiceResponse(400, "user_id is required")
        tenant_id, tenant_error = require_tenant(request)
        if tenant_error is not None:
            return tenant_error
        user_role = str(request.get("user_role") or "MEMBER").upper()

        result = run_on_vector_loop(
            search_result(
                request["query"],
                request.get("top_k", 8) or 8,
                user_id=user_id,
                user_role=user_role,
                tenant_id=tenant_id,
                source_filter=request.get("source_filter"),
                document_ids=request.get("document_ids") or [],
            ),
            timeout=60,
        )

        if result.status == "error":
            return ServiceResponse(502, {
                "query": request["query"],
                "status": "error",
                "results": [],
                "error": result.error or "Document retrieval failed",
            })
        return ServiceResponse(200, {
            "query": request["query"],
            "status": result.status,
            "results": [r.model_dump() if hasattr(r, "model_dump") else r for r in result.results],
        })
