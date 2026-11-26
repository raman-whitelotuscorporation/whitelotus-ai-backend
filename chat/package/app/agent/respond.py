"""Respond step: the tool-less model writes the answer from the evidence packet.

The LangGraph node is registered under the name ``llm`` so the SSE layer keeps
streaming tokens only from that node.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from package.app.agent.envelopes import SourceType
from package.app.agent.evidence import clean_citations, evidence_packet, sanitize_verifier_text, verify_grounded_answer
from package.app.agent.history_context import build_conversation_context
from package.app.agent.ledger_digest import chain_items
from package.app.agent.llm_factory import get_respond_llm
from package.app.agent.memory import save_memory
from package.app.agent.observability import log_event, now
from package.app.agent.prompts import RESPOND_SYSTEM_PROMPT
from package.app.agent.state import AgentState
from package.app.agent.trust import structured_untrusted_block
from package.app.settings import settings

logger = logging.getLogger(__name__)

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think>.*\Z", re.DOTALL | re.IGNORECASE)
_EVIDENCE_PER_ENVELOPE = 6000
_FAILED = "I wasn't able to put an answer together from the results. Please try again."


def strip_think(text: str) -> str:
    """Remove model reasoning that leaked into visible content (model output, not user text)."""
    cleaned = _THINK_BLOCK.sub("", str(text or ""))
    return _THINK_OPEN.sub("", cleaned).strip()


def sanitize_response_text(text: str) -> str:
    """Remove planner-only envelopes and labels from customer-facing prose."""
    cleaned = strip_think(text)
    candidate = cleaned.strip()
    # Some OpenAI-compatible routes return the planner's structured envelope
    # verbatim instead of natural-language prose. Unwrap only this known internal
    # shape; arbitrary JSON requested by a user must remain untouched.
    json_candidate = candidate
    if json_candidate.startswith("```"):
        json_candidate = re.sub(r"^```(?:json)?\s*", "", json_candidate, flags=re.I)
        json_candidate = re.sub(r"\s*```$", "", json_candidate)
    try:
        payload = json.loads(json_candidate)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("response_brief"), str):
        allowed_keys = {"response_brief", "sources", "citations"}
        if set(payload).issubset(allowed_keys):
            cleaned = payload["response_brief"].strip()
    # Models may also echo the planner-only label as plain text or Markdown.
    # Strip only a leading label; do not rewrite occurrences inside user content.
    # Support both Markdown forms: **Response Brief:** and **Response Brief**:.
    cleaned = re.sub(
        r"(?im)^\s*\*\*\s*response[ _]brief\s*:\s*\*\*\s*",
        "", cleaned,
    )
    cleaned = re.sub(
        r"(?im)^\s*\*\*\s*response[ _]brief\s*\*\*\s*:\s*",
        "", cleaned,
    )
    cleaned = re.sub(r"(?im)^\s*response[ _]brief\s*:\s*", "", cleaned)
    return cleaned.strip()


def _content_to_str(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
            if not (isinstance(part, dict) and part.get("type") in {"thinking", "reasoning"})
        )
    return str(content or "")


def _source_label(envelope: dict[str, Any]) -> str:
    if envelope.get("source_type") == SourceType.DOCUMENT.value:
        return "Knowledge Base"
    plugin = str((envelope.get("metadata") or {}).get("plugin") or envelope.get("source_id") or "")
    try:
        from package.app.plugins.registry import plugin_registry
        found = plugin_registry.get_plugin(plugin)
        if found is not None:
            return str(found.display_name)
    except Exception:  # label lookup is cosmetic
        pass
    return plugin.replace("_", " ").title() or "Tool"


def _category(envelope: dict[str, Any]) -> str:
    meta = envelope.get("metadata") or {}
    try:
        from package.app.plugins.registry import plugin_registry
        _, tool_def = plugin_registry.find_tool_by_composite(str(meta.get("plugin") or ""), str(envelope.get("tool") or ""))
        if tool_def is not None:
            return str(tool_def.category.value).lower()
    except Exception:
        pass
    return "read"


_HISTORICAL_RESULT_FIELDS = frozenset({
    "id", "key", "event_id", "issue_key", "file_id", "message_id", "thread_id",
    "channel_id", "team_id", "calendar_id", "summary", "subject", "title", "name",
    "filename", "status", "priority", "type", "start", "end", "created", "updated",
    "modified", "date", "due", "assignee", "organizer", "mime_type", "webViewLink",
    "htmlLink", "url", "accountId", "account_id", "pos",
})


def _historical_result_evidence(memory: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Compact same-session result rows for continuity, explicitly marked historical.

    Only identifiers and descriptive metadata are included; message/document bodies,
    previews, tokens, and arbitrary provider fields are intentionally excluded.
    """
    ledger = [entry for entry in ((memory or {}).get("call_ledger") or []) if isinstance(entry, dict)]
    result: list[dict[str, Any]] = []
    for entry in reversed(ledger):
        if entry.get("superseded"):
            continue
        rows = chain_items(ledger, entry)
        safe_rows: list[dict[str, Any]] = []
        for row in rows[-8:]:
            safe: dict[str, Any] = {}
            for key, value in row.items():
                if key not in _HISTORICAL_RESULT_FIELDS or value in (None, ""):
                    continue
                if isinstance(value, dict) and key in {"start", "end"}:
                    safe[key] = {
                        str(k): str(v)[:100]
                        for k, v in value.items()
                        if k in {"date", "dateTime", "timeZone"} and v not in (None, "")
                    }
                elif isinstance(value, (str, int, float, bool)):
                    safe[key] = value if not isinstance(value, str) else value[:240]
            if safe:
                safe_rows.append(safe)
        if not safe_rows and not entry.get("result_summary"):
            continue
        plugin = str(entry.get("plugin") or "")
        result.append({
            "source": plugin.replace("_", " ").title() or "Connected service",
            "tool_id": str(entry.get("tool_id") or ""),
            "status": "historical",
            "retrieved_at": str(entry.get("updated_at") or "")[:40],
            "turn_id": entry.get("turn_id"),
            "resource_types": list(entry.get("entity_types") or []),
            "returned_item_count": len(safe_rows),
            "items": safe_rows,
            "note": "Earlier result from this conversation. It can identify a resource, but does not prove its current state or a new change.",
        })
        if len(result) >= 4:
            break
    return result


def build_evidence(state: AgentState) -> tuple[str, list[dict[str, Any]], str]:
    """Return (evidence JSON text, document citations, document evidence text)."""
    items: list[dict[str, Any]] = []
    rows = [r for r in (state.get("evidence") or []) if isinstance(r, dict)]
    doc_text, citations = evidence_packet(rows) if rows else ("", [])
    doc_added = False
    for envelope in state.get("envelopes") or []:
        if not isinstance(envelope, dict):
            continue
        status = str(envelope.get("status") or "")
        data = envelope.get("data")
        entry: dict[str, Any] = {"source": _source_label(envelope), "kind": _category(envelope)}
        display_text = str(envelope.get("display_text") or "").strip()
        if display_text:
            entry["display_text"] = display_text[:1600]
        if status == "confirmation_required":
            params = data.get("params") if isinstance(data, dict) else {}
            entry.update({
                "status": "awaiting_user_confirmation",
                "target": (data or {}).get("target") if isinstance(data, dict) else "",
                "content": params,
            })
        elif status == "unknown" and envelope.get("_execution_outcome") == "in_progress":
            entry.update({
                "status": "in_progress",
                "note": "Another request is currently processing this approved action. This request did not start a duplicate provider call. Do not claim completion; use a READ capability to reconcile after the active operation settles.",
            })
        elif status == "unknown":
            entry.update({
                "status": "outcome_unknown",
                "note": "The provider outcome could not be established. The operation may have completed. Do not claim success or failure, and do not recommend blindly retrying the write. If possible, reconcile with a read-only lookup.",
            })
        elif status == "error":
            entry.update({"status": "failed", "note": "The operation failed or was refused; do not claim it happened."})
        elif envelope.get("source_type") == SourceType.DOCUMENT.value and isinstance(data, dict) and "rows" in data:
            if not doc_added:
                entry.update({"status": "ok" if rows else "empty", "passages": doc_text[:settings.MAX_EVIDENCE_CHARS]})
                doc_added = True
            else:
                continue
        else:
            text = json.dumps(data, ensure_ascii=False, default=str)
            declared_fields = envelope.get("_provenance_result_collection_fields")
            collection_fields = (
                [str(field) for field in declared_fields if isinstance(field, str) and field]
                if isinstance(declared_fields, list) and declared_fields
                else ["items", "rows", "results"]
            )
            returned_count: int | None = None
            for field in collection_fields:
                collection = data.get(field) if isinstance(data, dict) else None
                if isinstance(collection, list):
                    returned_count = len(collection)
                    break
            empty = returned_count == 0
            entry.update({
                "status": "empty" if empty else ("partial" if status == "partial" else "ok"),
                "result": text[:_EVIDENCE_PER_ENVELOPE],
            })
            if returned_count is not None:
                entry["returned_item_count"] = returned_count
            if isinstance(data, dict):
                for total_field in ("total_known", "total_count", "total"):
                    total_value = data.get(total_field)
                    if isinstance(total_value, int) and not isinstance(total_value, bool) and total_value >= 0:
                        entry["reported_total"] = total_value
                        break
                for more_field in ("has_more", "truncated"):
                    if isinstance(data.get(more_field), bool):
                        entry["has_more"] = data[more_field]
                        break
                if data.get("next_page_token"):
                    entry["has_more"] = True
            if len(text) > _EVIDENCE_PER_ENVELOPE:
                entry["note"] = "Result shortened; do not claim it is exhaustive."
        items.append(entry)
    current_turn_tool_count = len(items)
    historical_items = _historical_result_evidence(state.get("memory"))
    items.extend(historical_items)
    for action in state.get("inflight_actions") or []:
        if not isinstance(action, dict):
            continue
        status = str(action.get("status") or "").casefold()
        if status not in {"executing", "unknown", "expired"}:
            continue
        tool_id = str(action.get("tool_id") or "")
        plugin = tool_id.partition(".")[0]
        source_name = _source_label({"metadata": {"plugin": plugin}})
        if status == "expired":
            items.append({
                "source": source_name,
                "kind": "action",
                "status": "expired",
                "note": "The approved or pending action expired before provider execution. It was not executed. A new approval is required if the user still wants this change.",
            })
        elif status == "executing":
            items.append({
                "source": source_name,
                "kind": "action",
                "status": "in_progress",
                "note": "A previously approved operation is recorded as executing. Its completion has not been established. Do not claim success or failure.",
            })
        else:
            items.append({
                "source": source_name,
                "kind": "action",
                "status": "outcome_unknown",
                "note": "A previously approved operation has an unknown provider outcome. Do not claim success or failure and do not repeat the write. Reconcile through an appropriate read if possible.",
            })
    for action in state.get("approved_actions") or []:
        if not isinstance(action, dict):
            continue
        if str(action.get("status") or "").casefold() != "approved":
            continue
        items.append({
            "source": _source_label({"metadata": {"plugin": str(action.get("tool_id") or "").partition(".")[0]}}),
            "kind": "action",
            "status": "approved_not_executed",
            "action_id": str(action.get("action_id") or ""),
            "tool_id": str(action.get("tool_id") or ""),
            "note": "The user approved this exact action, but no provider execution is recorded in this turn. Do not claim it was completed. The agent may decide whether to execute it in a later reasoning step.",
        })

    packet: dict[str, Any] = {"results": items}
    if state.get("limit_notice"):
        packet["limits"] = str(state["limit_notice"])
    if not items:
        packet["note"] = "No current-turn tool result or saved historical result is available."
    elif current_turn_tool_count == 0 and historical_items:
        packet["note"] = (
            "No provider call was made in this turn. Historical results from this same session are attached "
            "for reference resolution only; they do not establish current provider state."
        )
    return json.dumps(packet, ensure_ascii=False), citations, doc_text


def _finish_reason(chunk: Any) -> str:
    """Read common LangChain/LiteLLM finish-reason metadata shapes."""
    for attribute in ("response_metadata", "generation_info", "additional_kwargs"):
        metadata = getattr(chunk, attribute, None)
        if not isinstance(metadata, dict):
            continue
        reason = metadata.get("finish_reason") or metadata.get("stop_reason")
        if reason:
            return str(reason).strip().casefold()
        choices = metadata.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            reason = choices[0].get("finish_reason")
            if reason:
                return str(reason).strip().casefold()
    return ""


async def _stream_response(model: Any, messages: list[Any]) -> tuple[str, str]:
    parts: list[str] = []
    finish_reason = ""
    async for chunk in model.astream(messages):
        content = _content_to_str(getattr(chunk, "content", ""))
        if content:
            parts.append(content)
        observed_reason = _finish_reason(chunk)
        if observed_reason:
            finish_reason = observed_reason
    return "".join(parts), finish_reason


async def _generate(messages: list[Any]) -> str:
    """Stream the answer and retry once with a larger budget when it is truncated."""
    text, finish_reason = await _stream_response(get_respond_llm(), messages)
    length_reasons = {"length", "max_tokens", "token_limit", "max_output_tokens"}
    if finish_reason not in length_reasons:
        return text

    base_budget = max(1, int(settings.MAX_TOKENS))
    context_cap = max(1, int(settings.CONTEXT_WINDOW) - 1024)
    retry_budget = min(max(base_budget + 1, int(settings.LLM_LENGTH_RETRY_MAX_TOKENS)), context_cap)
    if retry_budget <= base_budget:
        logger.warning("respond_output_truncated retry_skipped base_tokens=%d", base_budget)
        return text.rstrip() + "\n\n_The response may be incomplete because it reached the configured output limit._"

    logger.warning(
        "respond_output_truncated retrying base_tokens=%d retry_tokens=%d",
        base_budget, retry_budget,
    )
    retry_model = get_respond_llm().bind(max_tokens=retry_budget)
    retried_text, retry_reason = await _stream_response(retry_model, messages)
    if retry_reason in length_reasons:
        logger.warning("respond_output_truncated_after_retry retry_tokens=%d", retry_budget)
        return retried_text.rstrip() + "\n\n_The response may be incomplete because it reached the configured output limit._"
    return retried_text or text


def _ensure_targets_shown(text: str, awaiting: list[dict[str, Any]]) -> str:
    """A confirmation prompt must always name the item it acts on, whatever the model wrote.

    The label comes from a prior read result (title, subject or name), so appending it needs
    no language of its own. A model failure still yields a prompt that names each target.
    """
    labels = [str(a.get("target") or "").strip() for a in awaiting if isinstance(a, dict)]
    missing = [label for label in dict.fromkeys(labels) if label and label.casefold() not in text.casefold()]
    if not awaiting:
        return text
    if text == _FAILED:
        text = "Confirmation needed before anything is changed. Reply to confirm or cancel."
    if missing:
        text = text.rstrip() + "\n\n" + "\n".join(f"\u2022 {label}" for label in missing)
    return text


async def llm_node(state: AgentState) -> dict[str, Any]:
    """Write the final answer; never raises."""
    started = now()
    try:
        update = await _respond(state)
    except Exception:
        logger.exception("respond step failed")
        update = {"messages": [AIMessage(content=_FAILED)]}
    update["generation_time"] = now() - started
    merged = {**state, **update}
    try:
        log_event(
            str(state.get("trace_id") or "unknown"), "completed", intent=merged.get("intent"),
            sources=merged.get("sources"), stop=merged.get("loop_stop_reason"),
            chunks=len(merged.get("evidence") or []),
        )
        await save_memory(str(state.get("session_id") or ""), merged)
    except Exception as exc:  # memory persistence is best-effort
        logger.warning("save_memory failed session=%s error_type=%s message=%s", state.get("session_id"), type(exc).__name__, str(exc)[:200])
    return update


def _fallback_from_current_results(state: AgentState) -> str:
    """Produce a factual answer from current tool envelopes if the answer model fails."""
    lines: list[str] = []
    awaiting = state.get("awaiting_confirmation") or []
    if awaiting:
        targets = [str(row.get("target") or "the selected item") for row in awaiting if isinstance(row, dict)]
        lines.append("I prepared the requested action and it is awaiting your confirmation: " + ", ".join(dict.fromkeys(targets)) + ".")
    for envelope in state.get("envelopes") or []:
        if not isinstance(envelope, dict):
            continue
        status = str(envelope.get("status") or "").casefold()
        source = _source_label(envelope)
        display = str(envelope.get("display_text") or "").strip()
        if status in {"success", "partial"}:
            if display:
                lines.append(f"{source}: {display[:1400]}")
        elif status in {"error", "not_connected", "capability_not_available", "timeout", "rate_limited"}:
            safe_message = str(envelope.get("user_message") or envelope.get("error") or display).strip()
            lines.append(f"{source}: {safe_message[:500] or 'The operation could not be completed.'}")
        elif status == "unknown":
            lines.append(f"{source}: The provider outcome is not yet known. I will not repeat the operation automatically.")
    if lines:
        return "\n\n".join(lines)
    return sanitize_response_text(str(state.get("response_brief") or ""))


async def _respond(state: AgentState) -> dict[str, Any]:
    if state.get("direct_response") and str(state.get("tool_output") or "").strip():
        return {"messages": [AIMessage(content=sanitize_verifier_text(str(state["tool_output"])))]}
    if state.get("selection_payload"):
        return {"messages": [AIMessage(content=str(state["selection_payload"]))]}

    packet, citations, doc_text = build_evidence(state)
    context = build_conversation_context(
        state.get("messages") or [], memory=None, rolling_summary=state.get("rolling_summary"),
        user_memory_text=str(state.get("user_memory_text") or ""), max_chars=3000,
    )
    human = (
        f"User question:\n{state.get('original_question') or ''}\n\n"
        f"Response brief from the planning step (guidance only, may be empty):\n{state.get('response_brief') or '(none)'}\n\n"
        + (context + "\n\n" if context else "")
        + "Evidence packet:\n"
        + structured_untrusted_block("evidence", packet, max_chars=settings.MAX_EVIDENCE_CHARS + 6000)
    )
    messages = [SystemMessage(content=RESPOND_SYSTEM_PROMPT), HumanMessage(content=human)]
    try:
        text = sanitize_response_text(await _generate(messages))
    except Exception as exc:
        logger.warning(
            "respond_model_unavailable_using_evidence_fallback error_type=%s",
            type(exc).__name__,
        )
        text = sanitize_response_text(_fallback_from_current_results(state))
    if not text:
        text = sanitize_response_text(_fallback_from_current_results(state)) or _FAILED

    verification: dict[str, Any] = {}
    if settings.ANSWER_VERIFICATION_ENABLED and doc_text and text != _FAILED:
        verification = await verify_grounded_answer(text, doc_text)
        if verification.get("verdict") == "fail" and str(verification.get("answer") or "").strip():
            text = str(verification["answer"]).strip()
    text = sanitize_verifier_text(clean_citations(text, citations)) if citations else sanitize_verifier_text(text)
    text = _ensure_targets_shown(text, state.get("awaiting_confirmation") or [])
    return {
        "messages": [AIMessage(content=text)], "tool_output": text,
        "citations": citations, "verification": verification,
    }
