"""Unified pending-state structure for follow-up resolution.

Only ``next_page`` pending states are written by this module.
The ``write_confirmation`` kind is managed by confirmation_engine and
preserved across turns but not written here. Offer acceptance is resolved from
the immediately preceding assistant turn, not inferred from a generic memory flag.

A pending state expires after ``expires_after_turns`` turns.

D6 FIX: Added detail_tool_for_item() to map (source, item) to the catalog's
READ detail tool, driven by tool metadata not per-plugin if/else.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def build_pending_next_page(
    *,
    source: str,
    tool_id: str,
    ledger_call_id: str,
    turn_id: int,
    expires_after_turns: int = 2,
) -> dict[str, Any]:
    """Build a next_page pending entry for a single continuable source."""
    return {
        "kind": "next_page",
        "source": source,
        "tool_id": tool_id,
        "ledger_call_id": ledger_call_id,
        "created_turn": turn_id,
        "expires_after_turns": expires_after_turns,
    }


def is_expired(pending: dict[str, Any], current_turn: int) -> bool:
    created = int(pending.get("created_turn") or 0)
    ttl = int(pending.get("expires_after_turns") or 2)
    return (current_turn - created) > ttl


def pending_from_memory(memory: dict[str, Any], current_turn: int) -> dict[str, Any] | None:
    """Load active pending state, enforcing turn expiry for pagination.

    Write confirmations have their own TTL and authoritative store, so this
    conversation-turn expiry applies only to next-page state.
    """
    raw = memory.get("pending")
    if not isinstance(raw, dict):
        return None
    if raw.get("kind") == "next_page" and is_expired(raw, current_turn):
        return None
    return raw


def continuable_ledger_entries(
    memory: dict[str, Any], current_turn: int | None = None,
) -> list[dict[str, Any]]:
    """Return only ledger rows explicitly referenced by the active page state.

    A historical ledger row is not, by itself, permission to continue a query.
    This prevents a vague follow-up from unexpectedly paging an unrelated older
    search after the original pagination offer has expired or been replaced.
    """
    if current_turn is None:
        current_turn = int(memory.get("turn_id") or 0) + 1
    pending = pending_from_memory(memory, current_turn)
    if not isinstance(pending, dict) or pending.get("kind") != "next_page":
        return []

    references: list[tuple[str, str]] = []
    if pending.get("multi"):
        for item in pending.get("entries") or []:
            if isinstance(item, dict) and item.get("ledger_call_id"):
                references.append((str(item.get("ledger_call_id")), str(item.get("tool_id") or "")))
    elif pending.get("ledger_call_id"):
        references.append((str(pending.get("ledger_call_id")), str(pending.get("tool_id") or "")))

    if not references:
        return []
    by_call_id = {call_id: tool_id for call_id, tool_id in references}
    ledger: list[dict] = memory.get("call_ledger") or []
    matches = [
        entry for entry in ledger
        if isinstance(entry, dict)
        and str(entry.get("call_id") or "") in by_call_id
        and (not by_call_id[str(entry.get("call_id") or "")] or str(entry.get("tool_id") or "") == by_call_id[str(entry.get("call_id") or "")])
        and entry.get("has_more")
        and entry.get("next_page_token")
        and not entry.get("superseded")
    ]
    # Preserve the order in the pending state (newest-first for a single page,
    # and the explicitly recorded order for multi-source pagination).
    order = {call_id: index for index, (call_id, _) in enumerate(references)}
    matches.sort(key=lambda entry: order.get(str(entry.get("call_id") or ""), 999))
    return matches


def ledger_summary_for_planner(
    memory: dict[str, Any], current_turn: int | None = None,
) -> list[dict[str, Any]]:
    """Compact list of currently pending pages; stale ledger rows are excluded."""
    entries = continuable_ledger_entries(memory, current_turn)
    result = []
    for i, e in enumerate(entries[:10], start=1):
        result.append({
            "index": i,
            "call_id": e.get("call_id", ""),
            "source": e.get("plugin", ""),
            "tool_id": e.get("tool_id", ""),
            "label": e.get("target", "") or e.get("operation", ""),
            "shown_so_far": e.get("shown_so_far", 0),
            "has_more": True,
        })
    return result


# ------------------------------------------------------------------ #
# D6 FIX: Detail tool resolution from catalog metadata.              #
# Maps (source, list_tool_id) to the READ detail tool for that item. #
# Driven by tool metadata (READ category + entity id parameter),     #
# not per-plugin if/else on user text.                               #
# ------------------------------------------------------------------ #

# Operations that require detail retrieval (not answerable from stored fields).
_DETAIL_OPERATIONS = frozenset({
    "read", "summarize", "analyze", "extract", "attachments",
})

# Mapping: (source, list_tool_name) -> detail_tool_name
# Derived from the capability catalog's READ tools with entity id parameters.
# This is the authoritative mapping per D6 spec.
_LIST_TO_DETAIL_TOOL: dict[tuple[str, str], str] = {
    # email
    ("email", "gmail_query"): "get_email",
    ("email", "read_inbox"): "get_email",
    ("email", "read_drafts"): "get_email",
    ("email", "list_attachments"): "read_attachment_text",
    # jira
    ("jira", "search_issues"): "get_issue",
    ("jira", "list_sprint_issues"): "get_issue",
    ("jira", "list_epic_children"): "get_issue",
    ("jira", "list_boards"): "get_issue",
    # slack
    ("slack", "search_messages"): "get_thread_replies",
    ("slack", "get_channel_history"): "get_thread_replies",
    ("slack", "list_channels"): "get_channel_history",
    # teams
    ("teams", "list_teams"): "list_channels",
    ("teams", "list_channels"): "get_messages",
    ("teams", "get_messages"): "get_message_replies",
    ("teams", "list_members"): "get_user_info",
    ("teams", "search_messages"): "get_message_replies",
    # google_drive
    ("google_drive", "list_files"): "get_file",
    ("google_drive", "search_files"): "get_file",
    ("google_drive", "search_by_type"): "get_file",
    ("google_drive", "search_by_date"): "get_file",
    ("google_drive", "search_shared_files"): "get_file",
    ("google_drive", "search_starred_files"): "get_file",
    ("google_drive", "list_folders"): "get_file",
    # google_cal
    ("google_cal", "list_events"): "get_event",
    ("google_cal", "list_calendars"): "list_events",
    # knowledge_base
    ("knowledge_base", "knowledge_base.document_operation"): "read_document_text",
}

# ID parameter name for each detail tool (the field to pass the item id to).
_DETAIL_TOOL_ID_PARAM: dict[tuple[str, str], str] = {
    ("email", "get_email"): "message_id",
    ("email", "get_thread"): "thread_id",
    ("email", "list_attachments"): "message_id",
    ("email", "read_attachment_text"): "message_id",
    ("jira", "get_issue"): "ticket",
    ("jira", "get_issue_changelog"): "ticket",
    ("jira", "get_issue_links"): "ticket",
    ("slack", "get_thread_replies"): "channel",  # also needs thread_ts
    ("slack", "get_channel_history"): "channel",
    ("slack", "get_channel_info"): "channel",
    ("teams", "list_channels"): "team_id",
    ("teams", "get_messages"): "channel_id",
    ("teams", "get_message_replies"): "message_id",
    ("teams", "get_user_info"): "user_id",
    ("google_drive", "get_file"): "file_id",
    ("google_drive", "read_file_content"): "file_id",
    ("google_drive", "list_permissions"): "file_id",
    ("google_drive", "read_spreadsheet_range"): "file_id",
    ("google_cal", "get_event"): "event_id",
    ("google_cal", "list_events"): "calendar_id",
}


def detail_tool_for_item(
    source: str,
    list_tool_id: str,
    operation: str,
    item: dict[str, Any],
) -> tuple[str, str, dict[str, Any]] | None:
    """D6 FIX: Return (detail_tool_name, id_param_name, base_args) for a detail request.

    Driven by catalog metadata (_LIST_TO_DETAIL_TOOL), not per-plugin if/else.
    Returns None when no detail tool is available or the operation is answerable
    from stored fields.

    Args:
        source: plugin name (e.g. "email", "jira")
        list_tool_id: full tool_id of the list tool (e.g. "email.gmail_query")
        operation: the requested operation (e.g. "read", "summarize")
        item: the stored item dict from the ledger

    Returns:
        (detail_tool_name, id_param_name, base_args) or None
    """
    if operation not in _DETAIL_OPERATIONS:
        return None

    # Extract the tool name from the full tool_id
    list_tool_name = list_tool_id.split(".", 1)[-1] if "." in list_tool_id else list_tool_id

    detail_tool = _LIST_TO_DETAIL_TOOL.get((source, list_tool_name))
    if not detail_tool:
        return None

    id_param = _DETAIL_TOOL_ID_PARAM.get((source, detail_tool))
    if not id_param:
        return None

    # Try to find the item id from common id fields
    item_id = (
        item.get("id") or item.get("key") or item.get("message_id")
        or item.get("thread_id") or item.get("file_id") or item.get("event_id")
        or item.get("channel_id") or item.get("channel") or item.get("team_id")
        or item.get("doc_id") or item.get("ticket") or item.get("issue_key")
        or ""
    )
    if not item_id:
        return None

    base_args: dict[str, Any] = {id_param: str(item_id)}

    # For slack thread replies, also need thread_ts
    if source == "slack" and detail_tool == "get_thread_replies":
        thread_ts = item.get("ts") or item.get("thread_ts") or ""
        if thread_ts:
            base_args["thread_ts"] = str(thread_ts)
        channel = item.get("channel") or item.get("channel_id") or ""
        if channel:
            base_args["channel"] = str(channel)

    # For teams get_messages, also need team_id
    if source == "teams" and detail_tool == "get_messages":
        team_id = item.get("team_id") or ""
        if team_id:
            base_args["team_id"] = str(team_id)

    return detail_tool, id_param, base_args
