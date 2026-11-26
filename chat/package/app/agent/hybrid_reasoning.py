"""Source-attributed context for hybrid document/integration synthesis.

This module contains no provider access or LLM calls so its source mapping can be
unit-tested deterministically. All external payloads must still be wrapped by the
caller with ``structured_untrusted_block`` before being sent to a model.
"""
from __future__ import annotations

import json
from typing import Any, Iterable


def _clean_label(value: Any, default: str, limit: int = 160) -> str:
    text = " ".join(str(value or default).split())
    return text[:limit] or default


def _json_payload(value: Any, max_chars: int = 7_000) -> str:
    # For paginated provider results, serialize completeness metadata before the
    # potentially large item list. Otherwise a character cap can cut off the
    # continuation/truncation signal and make partial data look exhaustive.
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        priority_keys = (
            "item_count", "total_known", "total_estimate", "total_is_estimate",
            "total", "count", "next_page_token", "nextPageToken", "truncated",
            "completeness_note", "incomplete_reason", "order_incomplete",
            "limits_applied", "pages_fetched",
        )
        ordered: dict[str, Any] = {}
        for key in priority_keys:
            if key in value:
                ordered[key] = value[key]
        for key, item_value in value.items():
            if key not in ordered and key != "items":
                ordered[key] = item_value
        ordered["items"] = value["items"]
        value = ordered
    try:
        rendered = json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        rendered = json.dumps(str(value), ensure_ascii=False)
    if len(rendered) > max_chars:
        rendered = rendered[:max(1, max_chars - 35)] + "…[result content bounded]"
    return rendered



def single_document_comparison_notice(operation: str, document_count: int) -> str:
    """Return an explicit scope note for intra-document comparisons."""
    if str(operation or "").casefold() == "compare" and int(document_count or 0) == 1:
        return (
            " Only one usable document is available for the document-side analysis. Treat this as an intra-document comparison: "
            "compare sections, criteria, versions, or statements within that document only where the evidence supports it. "
            "Do not claim cross-document differences or similarities. If the enclosing plan supplies a non-document source, "
            "that source may be compared separately by the final synthesis with its own source label."
        )
    return ""

def required_document_selection_count(
    operation: str, scope: str, has_non_document_source: bool,
) -> int:
    """A hybrid comparison needs one document plus its other source, not two docs."""
    if has_non_document_source:
        return 1
    if str(operation or "").casefold() == "compare" or str(scope or "").casefold() == "multiple":
        return 2
    return 1


def contains_document_operation(envelopes: Iterable[Any] | None) -> bool:
    """Whether an execution contains a successful document-operation result.

    This is independent of the first or selected tool: hybrid plans may list a
    provider read before the document operation and still require one synthesis.
    """
    for envelope in envelopes or []:
        if isinstance(envelope, dict):
            source_type = envelope.get("source_type")
            tool = envelope.get("tool")
            status = envelope.get("status", "success")
        else:
            source_type = getattr(envelope, "source_type", None)
            source_type = getattr(source_type, "value", source_type)
            tool = getattr(envelope, "tool", None)
            status = getattr(envelope, "status", "success")
            status = getattr(status, "value", status)
        if source_type == "DOCUMENT" and tool == "document_operation" and status in {"success", "partial"}:
            return True
    return False


def build_hybrid_comparison_packet(
    *,
    question: str,
    document_analysis: str,
    document_citations: Iterable[dict[str, Any]] | None,
    plugin_results: Iterable[Any] | None,
) -> dict[str, Any]:
    """Build explicit, auditable D/P source labels without trusting source text.

    ``document_citations`` accepts the citation metadata emitted by document_ops.
    ``plugin_results`` accepts serialized result envelopes or lightweight mappings
    exposing ``source_id``, ``tool``, ``data`` and ``status``.
    """
    documents: list[dict[str, Any]] = []
    seen_doc_ids: set[str] = set()
    for citation in document_citations or []:
        if not isinstance(citation, dict) or not citation.get("citation_eligible", True):
            continue
        doc_id = str(citation.get("doc_id") or "").strip()
        identity = doc_id or str(citation.get("source") or "unknown").casefold()
        if identity in seen_doc_ids:
            continue
        seen_doc_ids.add(identity)
        label = f"D{len(documents) + 1}"
        source = _clean_label(citation.get("source"), "Unknown document")
        pages = citation.get("pages") or []
        sheets = citation.get("sheets") or []
        slides = citation.get("slides") or []
        locations: list[str] = []
        if pages:
            locations.append("pages " + ", ".join(str(p) for p in pages[:30]))
        if sheets:
            locations.append("sheets " + ", ".join(str(s) for s in sheets[:20]))
        if slides:
            locations.append("slides " + ", ".join(str(s) for s in slides[:20]))
        documents.append({
            "label": label,
            "doc_id": doc_id,
            "source": source,
            "locations": locations,
            "chunk_count": len(citation.get("chunk_ids") or []),
        })

    integrations: list[dict[str, Any]] = []
    for result in plugin_results or []:
        if isinstance(result, dict):
            get_value = result.get
        else:
            get_value = lambda key, default=None, item=result: getattr(item, key, default)
        status = get_value("status", "success")
        status = getattr(status, "value", status)
        if status not in ("success", "partial"):
            continue
        tool = _clean_label(get_value("tool", "provider result"), "provider result", 100)
        source = _clean_label(
            get_value("source_id", None) or get_value("plugin", None) or tool,
            "integration",
            100,
        )
        # Existing result envelopes can carry metadata.plugin instead of plugin.
        metadata = get_value("metadata", None)
        if not isinstance(getattr(result, "data", None), dict) and metadata is not None:
            source = _clean_label(getattr(metadata, "plugin", None) or source, source, 100)
        data = get_value("data", {})
        integrations.append({
            "label": f"P{len(integrations) + 1}",
            "source": source,
            "tool": tool,
            "status": str(status),
            "data_json": _json_payload(data),
        })

    source_legend = [
        {
            "label": row["label"],
            "type": "document",
            "source": row["source"],
            "locations": row["locations"],
        }
        for row in documents
    ] + [
        {
            "label": row["label"],
            "type": "integration",
            "source": row["source"],
            "tool": row["tool"],
            "status": row["status"],
        }
        for row in integrations
    ]
    return {
        "question": str(question or ""),
        "document_analysis": str(document_analysis or ""),
        "documents": documents,
        "integrations": integrations,
        "source_legend": source_legend,
        "instructions": (
            "Lead with the answer, then support it with evidence from the labelled sources. "
            "Use natural prose; use a list for multiple items, a table for comparisons. "
            "Cite every material factual claim inline with the exact source labels [D1], [D2], [P1], etc. "
            "Use a label only for a source listed below and only when that source supports the claim. "
            "For comparisons, distinguish document evidence from integration evidence, surface conflicts, "
            "and do not infer missing values or pretend unavailable sources succeeded. If a claim cannot be "
            "supported by a labelled source, say that the available evidence does not establish it."
        ),
    }
