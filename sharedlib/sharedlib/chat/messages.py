"""
Shared chat-message serialization helpers.

The database schema intentionally remains unchanged. Structured UI messages are
stored inside the existing ChatMessage.content column using a private envelope.
Legacy protocol strings are normalized when read so old conversations remain
user-facing instead of exposing transport details.
"""
from __future__ import annotations

import json
from typing import Any

MESSAGE_PREFIX = "__WL_MESSAGE__"
LEGACY_STATUS_PREFIX = "__STATUS__:"
LEGACY_STATUS_ALIAS = "STATUS:"
LEGACY_SELECTOR_PREFIX = "__DOCUMENT_SELECTOR__"
LEGACY_SELECTOR_ALIAS = "DOCUMENT_SELECTOR:"
LEGACY_ACTION_PREFIX = "__WL_ACTION__"
LEGACY_ACTION_ALIAS = "WL_ACTION:"

LEGACY_STATUS_TEXTS = {
    "Searching your documents...",
    "Reading the document...",
    "Extracting information...",
    "Comparing documents...",
    "Analysing the document...",
    "Searching documents and tools...",
    "Checking Jira...",
    "Sending to Slack...",
    "Reading Slack...",
    "Checking Teams...",
    "Drafting email...",
    "Searching Gmail...",
    "Reading inbox...",
    "Preparing reply...",
    "Preparing forward...",
    "Organising email...",
    "Fetching attachments...",
    "Fetching labels...",
    "Searching context...",
    "Generating response...",
}


def encode_message(
    content: str = "",
    *,
    message_type: str = "text",
    data: dict[str, Any] | None = None,
) -> str:
    """Encode a structured message into the existing text column."""
    if message_type == "text" and not data:
        return content
    payload = {
        "v": 1,
        "type": message_type,
        "content": content,
        "data": data or {},
    }
    return MESSAGE_PREFIX + json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _legacy_selector(raw: str) -> dict[str, Any] | None:
    marker = LEGACY_SELECTOR_PREFIX
    marker_at = raw.find(marker)
    if marker_at < 0:
        marker = LEGACY_SELECTOR_ALIAS
        marker_at = raw.find(marker)
    if marker_at < 0:
        return None
    payload = raw[marker_at + len(marker):].strip()
    try:
        docs = json.loads(payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    prompt = "Which document would you like me to summarize?"
    operation = "document_summary"
    action_label = "Continue"
    multi_select = False
    if isinstance(docs, dict):
        prompt = str(docs.get("prompt") or prompt)
        operation = str(docs.get("operation") or operation)
        action_label = str(docs.get("action_label") or action_label)
        multi_select = bool(docs.get("multi_select"))
        docs = docs.get("documents")
    if not isinstance(docs, list):
        return None
    documents = [d for d in docs if isinstance(d, dict) and d.get("doc_id")]
    if not documents:
        return None
    return {
        "type": "document_selector",
        "content": prompt,
        "data": {
            "documents": documents,
            "prompt": prompt,
            "operation": operation,
            "action_label": action_label,
            "multi_select": multi_select,
        },
    }


def _legacy_action(raw: str) -> dict[str, Any] | None:
    marker = LEGACY_ACTION_PREFIX
    marker_at = raw.find(marker)
    if marker_at < 0:
        marker = LEGACY_ACTION_ALIAS
        marker_at = raw.find(marker)
    if marker_at < 0:
        return None
    payload = raw[marker_at + len(marker):].strip()
    try:
        action = json.loads(payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(action, dict):
        return None
    action_name = str(action.get("action") or "").strip()
    if not action_name:
        return None

    label = str(action.get("label") or "").strip()
    if not label and action_name == "document_summary":
        label = "Summarize selected document"
    if not label:
        label = "Requested action"

    return {
        "type": "action",
        "content": label,
        "data": action,
    }


def decode_message(raw: str, *, role: str) -> dict[str, Any] | None:
    """
    Convert a stored database value into the API/frontend message contract.

    Returns None for legacy status-only records because status is a transient
    UI event, not conversation history.
    """
    text = raw or ""
    if text.startswith(MESSAGE_PREFIX):
        try:
            payload = json.loads(text[len(MESSAGE_PREFIX):])
            if isinstance(payload, dict):
                message_type = str(payload.get("type") or "text")
                if message_type not in {"text", "action", "document_selector"}:
                    message_type = "text"
                content = str(payload.get("content") or "")
                data = payload.get("data")
                if not isinstance(data, dict):
                    data = {}
                return {
                    "role": role,
                    "type": message_type,
                    "content": content,
                    "data": data,
                }
        except (TypeError, ValueError, json.JSONDecodeError):
            # Never expose a malformed internal envelope to the user.
            return {
                "role": role,
                "type": "text",
                "content": "Unable to load this message.",
                "data": {},
            }

    # Legacy selector may have been prefixed by a legacy status event.
    selector = _legacy_selector(text)
    if selector:
        return {"role": role, **selector}

    action = _legacy_action(text)
    if action:
        return {"role": role, **action}

    for status_prefix in (LEGACY_STATUS_PREFIX, LEGACY_STATUS_ALIAS):
        if text.startswith(status_prefix):
            text = text[len(status_prefix):]
            if not text.strip() or text.strip() in LEGACY_STATUS_TEXTS:
                return None
            selector = _legacy_selector(text)
            if selector:
                return {"role": role, **selector}
            break

    # Defensive cleanup for records containing an old status marker before
    # ordinary text. Only remove one marker; preserve the response body.
    for status_prefix in (LEGACY_STATUS_PREFIX, LEGACY_STATUS_ALIAS):
        if text.startswith(status_prefix):
            text = text[len(status_prefix):]
            break
    if not text.strip():
        return None

    return {
        "role": role,
        "type": "text",
        "content": text,
        "data": {},
    }


def history_message(raw: str, *, role: str) -> dict[str, Any] | None:
    """Alias used by services reading ChatMessage rows."""
    return decode_message(raw, role=role)
