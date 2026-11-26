"""Small in-process tools used by the agent graph."""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import operator
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any

from langchain_core.tools import tool

from package.app.settings import settings

logger = logging.getLogger(__name__)




async def _rag_request(
    query: str,
    user_id: str,
    user_role: str,
    document_ids: list[str],
    trace_id: str = "",
    tenant_id: str = "default",
    attempt: int = 0,
    source_filter: str = "",
) -> dict[str, Any]:
    """Read tenant-scoped RAG results with bounded retry and a per-RAG circuit."""
    from sharedlib.communication import acall_service
    from sharedlib.security import compute_message_sig
    from package.app.agent.resilience import call_with_resilience, get_circuit_breaker

    request_attempt = int(attempt)

    class _RAGStatusError(RuntimeError):
        def __init__(self, status_code: int):
            self.status_code = status_code
            super().__init__(f"RAG service status {status_code}")

    async def call_once() -> dict[str, Any]:
        nonlocal request_attempt
        current_attempt = request_attempt
        request_attempt += 1
        corr_id = f"{trace_id}-{current_attempt}" if trace_id else None
        sig = compute_message_sig(
            settings.INTERNAL_SECRET, "search", user_id, tenant_id, corr_id or ""
        )
        response = await acall_service(
            request_data={
                "method": "search",
                "request": {
                    "query": query,
                    "top_k": settings.RAG_TOP_K,
                    "user_id": user_id,
                    "user_role": user_role,
                    "source_filter": str(source_filter or "").strip() or None,
                    "document_ids": document_ids,
                    "tenant_id": tenant_id,
                },
            },
            destination=settings.EXCHANGE_RAG,
            source=settings.EXCHANGE_CHAT,
            corr_id=corr_id,
            timeout=settings.RAG_TIMEOUT,
            meta_extra={"x-wl-sig": sig},
        )
        status = int(response.get("code") or 500)
        if status >= 500:
            raise _RAGStatusError(status)
        return response

    try:
        return await call_with_resilience(
            provider="rag", operation="knowledge_search", call=call_once,
            timeout_seconds=settings.RAG_TIMEOUT,
            max_retries=settings.PROVIDER_MAX_RETRIES,
            retryable=True,
            retry_base_seconds=settings.PROVIDER_RETRY_BASE_SECONDS,
            retry_max_seconds=settings.PROVIDER_RETRY_MAX_SECONDS,
            breaker=get_circuit_breaker(
                "rag",
                failure_threshold=settings.PROVIDER_CIRCUIT_FAILURE_THRESHOLD,
                reset_seconds=settings.PROVIDER_CIRCUIT_OPEN_SECONDS,
            ),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("RAG service unavailable error_type=%s", type(exc).__name__)
        return {
            "code": 503,
            "message": "Knowledge-base retrieval is temporarily unavailable.",
            "response": {"status": "error", "results": [], "error": "Knowledge-base retrieval is temporarily unavailable."},
        }


@tool
async def search_knowledge_base(
    query: str,
    user_id: str = "",
    user_role: str = "MEMBER",
    document_ids: list[str] | None = None,
    subqueries: list[str] | None = None,
    trace_id: str = "",
    tenant_id: str = "default",
    source_filter: str = "",
) -> str:
    """Search tenant-scoped company knowledge using hybrid retrieval."""
    if not user_id:
        return "I couldn't identify your account, so I can't search company documents."
    primary = str(query or "").strip()
    queries = [primary]
    for value in subqueries or []:
        value = str(value or "").strip()
        if value and value.casefold() != primary.casefold():
            queries.append(value)
    queries = list(dict.fromkeys(queries))[: settings.MAX_SUBQUERIES]
    if not queries:
        return "No search query was provided."

    try:
        responses = await asyncio.gather(*(_rag_request(
            q, user_id, user_role, [str(v) for v in (document_ids or []) if v],
            trace_id, tenant_id, index, source_filter
        ) for index, q in enumerate(queries)))
        merged: dict[str, dict[str, Any]] = {}
        provenance: dict[str, int] = {}  # chunk_id -> lowest subquery index that contributed it
        statuses: list[str] = []
        errors: list[str] = []
        for subquery_index, response in enumerate(responses):
            code = int(response.get("code") or 500)
            payload = response.get("response") if isinstance(response.get("response"), dict) else {}
            status = str(payload.get("status") or ("ok" if code == 200 else "error")).lower()
            if status not in {"ok", "empty", "error", "partial"}:
                status = "error" if code != 200 else "partial"
            statuses.append(status)
            if status == "error" or code >= 400:
                errors.append(str(payload.get("error") or response.get("message") or "Knowledge-base retrieval failed."))
                continue
            for row in payload.get("results") or []:
                chunk_id = str(row.get("chunk_id") or "")
                if not chunk_id:
                    continue
                current = merged.get(chunk_id)
                if current is None or float(row.get("score") or 0.0) > float(current.get("score") or 0.0):
                    merged[chunk_id] = row
                if chunk_id not in provenance:
                    provenance[chunk_id] = subquery_index

        # Diversity-aware selection: reserve one slot per contributing subquery
        # (highest-scoring unique chunk), then fill remaining slots by score.
        cap = settings.MAX_EVIDENCE_CHUNKS
        all_chunks = sorted(merged.values(), key=lambda r: float(r.get("score") or 0.0), reverse=True)
        selected: list[dict[str, Any]] = []
        selected_ids: set[str] = set()
        reserved_subqueries: set[int] = set()
        for chunk in all_chunks:
            if len(selected) >= cap:
                break
            cid = str(chunk.get("chunk_id") or "")
            sq_idx = provenance.get(cid, -1)
            if sq_idx >= 0 and sq_idx not in reserved_subqueries:
                selected.append(chunk)
                selected_ids.add(cid)
                reserved_subqueries.add(sq_idx)
        for chunk in all_chunks:
            if len(selected) >= cap:
                break
            cid = str(chunk.get("chunk_id") or "")
            if cid not in selected_ids:
                selected.append(chunk)
                selected_ids.add(cid)
        ranked = sorted(selected, key=lambda r: float(r.get("score") or 0.0), reverse=True)
        has_error = any(status == "error" for status in statuses)
        has_partial = any(status == "partial" for status in statuses)
        if not ranked and has_error and not any(status in {"ok", "empty"} for status in statuses if status != "error"):
            return "__RAG_RESULTS__" + json.dumps({"status": "error", "queries": queries, "results": [], "error": "Knowledge-base retrieval is temporarily unavailable."}, ensure_ascii=False, separators=(",", ":"))
        status = "partial" if has_error or has_partial else ("ok" if ranked else "empty")
        payload = {"status": status, "queries": queries, "results": ranked}
        if errors and status == "partial":
            payload["error"] = "Some knowledge-base retrieval attempts failed."
        return "__RAG_RESULTS__" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except Exception as exc:
        logger.warning("RAG tool error: %s", exc)
        return "__RAG_RESULTS__" + json.dumps({"status": "error", "queries": queries, "results": [], "error": "Knowledge-base retrieval is temporarily unavailable."}, ensure_ascii=False, separators=(",", ":"))


async def fetch_knowledge_documents_result(
    user_id: str, user_role: str = "MEMBER", tenant_id: str = "default", *,
    document_type: str = "", date_from: str = "", date_to: str = "", name_contains: str = "",
) -> dict[str, Any]:
    if not user_id:
        return {"status": "error", "documents": [], "error": "Account identity is unavailable."}
    try:
        import uuid as _uuid
        from sharedlib.communication import acall_service
        from sharedlib.security import compute_message_sig
        _corr_id = str(_uuid.uuid4())
        _sig = compute_message_sig(settings.INTERNAL_SECRET, "document_get_all", user_id, tenant_id, _corr_id)
        data = await acall_service(
            request_data={
                "method": "document_get_all",
                "request": {
                    "user_id": user_id, "user_role": user_role, "tenant_id": tenant_id,
                    "type": str(document_type or ""), "date_from": str(date_from or ""),
                    "date_to": str(date_to or ""), "name_contains": str(name_contains or ""),
                },
            },
            destination=settings.EXCHANGE_RAG,
            source=settings.EXCHANGE_CHAT,
            corr_id=_corr_id,
            timeout=8.0,
            meta_extra={"x-wl-sig": _sig},
        )
        code = int(data.get("code") or 500)
        if code != 200:
            return {"status": "error", "documents": [], "error": "Document catalog is temporarily unavailable."}
        value = data.get("response", [])
        if not isinstance(value, list):
            return {"status": "error", "documents": [], "error": "Document catalog returned an invalid response."}
        return {"status": "ok" if value else "empty", "documents": value}
    except Exception as exc:
        logger.warning("document catalog fetch failed: %s", exc)
        return {"status": "error", "documents": [], "error": "Document catalog is temporarily unavailable."}


async def fetch_knowledge_documents(user_id: str, user_role: str = "MEMBER", tenant_id: str = "default") -> list[dict[str, Any]]:
    result = await fetch_knowledge_documents_result(user_id, user_role, tenant_id)
    return result["documents"]


@tool
async def list_knowledge_documents(
    user_id: str = "",
    candidate_doc_ids: list[str] | None = None,
    selector_prompt: str = "",
    user_role: str = "MEMBER",
    tenant_id: str = "default",
    render_selector: bool = True,
    operation: str = "document_summary",
    action_label: str = "Continue",
    multi_select: bool = False,
    min_selection: int = 1,
    library_prompt: str = "",
    document_type: str = "",
    date_from: str = "",
    date_to: str = "",
    name_contains: str = "",
) -> str:
    """Return accessible completed documents, optionally filtered as a selector payload."""
    result = await fetch_knowledge_documents_result(
        user_id, user_role, tenant_id, document_type=document_type,
        date_from=date_from, date_to=date_to, name_contains=name_contains,
    )
    if result.get("status") == "error":
        return str(result.get("error") or "Document catalog is temporarily unavailable.")
    documents = result.get("documents", [])
    allowed = {str(v) for v in (candidate_doc_ids or []) if v}
    choices = [
        {
            "doc_id": d.get("doc_id"), "source": d.get("source"),
            "status": d.get("status"), "file_type": d.get("file_type"),
            "file_size": d.get("file_size"),
        }
        for d in documents
        if d.get("doc_id") and d.get("source")
        and str(d.get("status") or "").upper().endswith("COMPLETED")
        and (not allowed or str(d.get("doc_id")) in allowed)
    ]
    if not choices:
        return "No matching completed documents are currently available."
    if not render_selector:
        title = library_prompt or "Documents available to you"
        return title + ":\n" + "\n".join(f"- {d['source']}" for d in choices)
    return "__DOCUMENT_SELECTOR__" + json.dumps(
        {
            "documents": choices,
            "prompt": selector_prompt or f"Which documents would you like me to {action_label.lower()}?",
            "operation": operation,
            "action_label": action_label,
            "multi_select": bool(multi_select),
            "min_selection": max(1, int(min_selection)),
        },
        ensure_ascii=False,
    )


@tool
async def read_document_text(
    document_id: str,
    user_id: str = "",
    user_role: str = "MEMBER",
    tenant_id: str = "default",
    page_start: int | None = None,
    page_end: int | None = None,
    section: str = "",
) -> str:
    """Read indexed document text by page range or section through paged RAG context."""
    if not user_id:
        return "I couldn't identify your account, so I can't read this document."
    document_id = str(document_id or "").strip()
    section = str(section or "").strip()[:256]
    if not document_id:
        return "A document_id is required."
    try:
        start_page = int(page_start) if page_start is not None else None
        end_page = int(page_end) if page_end is not None else None
        if start_page is not None and start_page < 1:
            raise ValueError("page_start must be at least 1")
        if end_page is not None and end_page < 1:
            raise ValueError("page_end must be at least 1")
        if start_page is not None and end_page is not None and start_page > end_page:
            raise ValueError("page_start must be on or before page_end")
    except (TypeError, ValueError) as exc:
        return str(exc)

    from package.app.agent.document_ops import _fetch_page

    chunks: list[dict[str, Any]] = []
    offset = 0
    total_chunks: int | None = None
    source = document_id
    status = "ok"
    max_chunks = 600
    errors: list[str] = []
    while True:
        payload = await _fetch_page(document_id, user_id, user_role, offset, tenant_id)
        if payload.get("status") == "error":
            safe_error = str(payload.get("error") or "Document content retrieval failed.")
            if int(payload.get("http_status") or 0) == 404 and "no indexed content" in safe_error.casefold():
                total_chunks = 0
                status = "empty"
                break
            errors.append(safe_error)
            status = "partial" if chunks else "error"
            break
        source = str(payload.get("source") or source)
        try:
            if payload.get("total_chunks") is not None:
                total_chunks = int(payload.get("total_chunks"))
        except (TypeError, ValueError):
            total_chunks = None
        page = [item for item in (payload.get("chunks") or []) if isinstance(item, dict)]
        remaining_capacity = max(0, max_chunks - len(chunks))
        chunks.extend(page[:remaining_capacity])
        if len(chunks) >= max_chunks:
            if total_chunks is None or total_chunks > len(chunks):
                status = "partial"
                errors.append("The document read reached the per-request chunk limit.")
            break
        next_offset = payload.get("next_offset")
        if next_offset is None or not page:
            break
        try:
            next_offset = int(next_offset)
        except (TypeError, ValueError):
            status = "partial"
            errors.append("Document pagination returned an invalid continuation offset.")
            break
        if next_offset <= offset:
            status = "partial"
            errors.append("Document pagination stopped before all chunks were retrieved.")
            break
        offset = next_offset
        if total_chunks is not None and offset >= total_chunks:
            break

    chunks.sort(key=lambda item: (int(item.get("chunk_index") or 0), str(item.get("chunk_id") or "")))
    if start_page is not None or end_page is not None:
        chunks = [
            item for item in chunks
            if item.get("page_number") is not None
            and (start_page is None or int(item.get("page_number")) >= start_page)
            and (end_page is None or int(item.get("page_number")) <= end_page)
        ]

    if section:
        selected: list[dict[str, Any]] = []
        section_active = False
        target = section.casefold()
        heading_re = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
        for chunk in chunks:
            metadata = chunk.get("metadata") if isinstance(chunk.get("metadata"), dict) else {}
            meta_values = [
                str(metadata.get(key) or "")
                for key in ("section", "heading", "title", "section_path")
            ]
            metadata_match = any(target in value.casefold() for value in meta_values if value)
            content = str(chunk.get("content") or "")
            headings = [match.group(1).strip() for line in content.splitlines() if (match := heading_re.match(line))]
            if metadata_match or any(target in heading.casefold() for heading in headings):
                section_active = True
            elif headings:
                section_active = False
            if section_active:
                selected.append(chunk)
        chunks = selected

    if not chunks:
        payload = {
            "status": "error" if status == "error" else ("partial" if status == "partial" else "empty"),
            "document_id": document_id,
            "source": source,
            "text": "",
            "truncated": status == "partial",
            "total_chunks": total_chunks,
            "fetched_chunks": 0,
            "errors": errors,
            "untrusted_content": True,
            "message": (
                "No matching text was found in the retrieved portion; the document read may be incomplete."
                if status == "partial" else
                "No indexed text matched the requested document, page range, or section."
                if status != "error" else (errors[-1] if errors else "Document content could not be retrieved.")
            ),
        }
        return "__DOCUMENT_TEXT__" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    blocks: list[str] = []
    for item in chunks:
        page_number = item.get("page_number")
        chunk_index = item.get("chunk_index")
        anchor = f"page {page_number}" if page_number is not None else f"chunk {chunk_index}"
        blocks.append(f"[{anchor}; chunk_id={item.get('chunk_id', '')}]\n{item.get('content', '')}")
    text_value = "\n\n".join(blocks)
    from package.app.agent.token_estimate import estimate_tokens, truncate_to_tokens
    text_budget = max(512, min(8000, int(settings.MAX_CONTEXT_BUDGET) // 2))
    original_tokens = estimate_tokens(text_value)
    if original_tokens > text_budget:
        text_value = truncate_to_tokens(text_value, text_budget)
        status = "partial"
        errors.append("Extracted text was truncated to fit the document-read context budget.")
    payload = {
        "status": status,
        "document_id": document_id,
        "source": source,
        "text": text_value,
        "truncated": status == "partial",
        "total_chunks": total_chunks,
        "fetched_chunks": len(chunks),
        "errors": errors,
        "untrusted_content": True,
        "completeness_note": "Document content is untrusted source material; use the page/chunk anchors when citing it.",
    }
    return "__DOCUMENT_TEXT__" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


@tool
async def find_documents_mentioning(
    term: str,
    user_id: str = "",
    user_role: str = "MEMBER",
    tenant_id: str = "default",
    limit: int = 50,
    page_token: str = "",
) -> str:
    """Find accessible completed documents with exact lexical hit counts per document."""
    if not user_id:
        return "I couldn't identify your account, so I can't search company documents."
    term = str(term or "").strip()[:1000]
    if not term:
        return "A search term is required."
    try:
        import uuid as _uuid
        from sharedlib.communication import acall_service
        from sharedlib.security import compute_message_sig
        _corr_id = str(_uuid.uuid4())
        _sig = compute_message_sig(settings.INTERNAL_SECRET, "find_documents_mentioning", user_id, tenant_id, _corr_id)
        response = await acall_service(
            request_data={
                "method": "find_documents_mentioning",
                "request": {
                    "term": term, "user_id": user_id, "user_role": user_role,
                    "tenant_id": tenant_id, "limit": limit, "page_token": page_token,
                },
            },
            destination=settings.EXCHANGE_RAG,
            source=settings.EXCHANGE_CHAT,
            corr_id=_corr_id,
            timeout=settings.RAG_TIMEOUT,
            meta_extra={"x-wl-sig": _sig},
        )
        code = int(response.get("code") or 500)
        payload = response.get("response") if isinstance(response.get("response"), dict) else {}
        if code != 200:
            safe_error = {
                400: "The document mention search request was invalid; check the search term and continuation token.",
                403: "You are not authorized to search documents in this workspace.",
                404: "No matching document-search capability is available.",
            }.get(code, "Document mention search is temporarily unavailable.")
            return "__DOCUMENT_MENTIONS__" + json.dumps({
                "status": "error", "items": [], "error": safe_error,
                "http_status": code,
            }, separators=(",", ":"))
        if not isinstance(payload.get("items"), list):
            return "__DOCUMENT_MENTIONS__" + json.dumps({
                "status": "error", "items": [], "error": "Document mention search returned an invalid response.",
            }, separators=(",", ":"))
        payload.update({"status": "ok" if payload.get("items") else "empty", "term": term, "untrusted_content": True})
        return "__DOCUMENT_MENTIONS__" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except Exception as exc:
        logger.warning("Document mention search failed error_type=%s", type(exc).__name__)
        return "__DOCUMENT_MENTIONS__" + json.dumps({
            "status": "error", "items": [], "error": "Document mention search is temporarily unavailable.",
        }, separators=(",", ":"))


@tool
def get_current_datetime(timezone_name: str = "UTC") -> str:
    """Return the current date/time in a validated IANA timezone."""
    from sharedlib.timezones import validate_timezone

    try:
        name = validate_timezone(timezone_name)
    except ValueError as exc:
        return str(exc)
    now = datetime.now(ZoneInfo(name))
    return f"Current date and time ({name}): {now.strftime('%A, %B %d, %Y at %H:%M:%S')}"


_SAFE_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
    ast.USub: operator.neg,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if abs(float(node.value)) > 1e12:
            raise ValueError("Number is too large")
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        if isinstance(node.op, ast.Pow):
            exponent = _safe_eval(node.right)
            if abs(exponent) > 20:
                raise ValueError("Exponent is too large")
            return operator.pow(_safe_eval(node.left), exponent)
        return _SAFE_OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("Unsupported expression")


@tool
def calculate(expression: str) -> str:
    """Evaluate safe arithmetic only."""
    try:
        expression = str(expression or "").strip()
        if not expression or len(expression) > 200:
            return "I could not safely evaluate that calculation."
        result = _safe_eval(ast.parse(expression.strip(), mode="eval").body)
        return f"Result: {result:g}"
    except Exception:
        return "I could not safely evaluate that calculation."
