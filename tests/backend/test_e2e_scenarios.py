"""End-to-end regressions through real agent nodes and the real plugin registry.

These require the service's declared LangChain and fakeredis/Lua dependencies. On
minimal source-audit workers, the whole module skips rather than substituting fake
nodes or fake registries.
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio

pytest.importorskip("langchain_core")
pytest.importorskip("fakeredis")
pytest.importorskip("lupa")

from package.app.agent.planner import IntentPlan, PlanTask
from package.app.agent import nodes
from package.app.agent.confirmation_engine import PendingActionStore
from package.app.plugins.registry import plugin_registry
from package.app.plugins.tool_result import ToolResult
from tests.backend import e2e_harness as h


@pytest_asyncio.fixture(autouse=True)
async def install_e2e_seams(monkeypatch):
    await h.reset_harness()
    h.install_harness(monkeypatch)
    yield
    await h.reset_harness()


def _email_plan():
    return h.tasks_plan(PlanTask(
        task_id="email-write", source="email", tool_id="email.send_email",
        operation="send", arguments={
            "to": "alice@example.test", "subject": "Deployment report", "body": "Ready for review.",
        },
    ))


def _calendar_plan():
    return h.tasks_plan(PlanTask(
        task_id="calendar-write", source="google_cal", tool_id="google_cal.create_event",
        operation="create", arguments={
            "summary": "Release review", "start": "2026-10-16T15:00:00",
            "end": "2026-10-16T16:00:00", "timezone": "Asia/Kolkata",
        },
    ))


async def _approve_existing(pending: list[dict], *, question: str = "yes please"):
    await h.approve_reply([item["action_id"] for item in pending])
    return await h.turn(question, pending=pending)


@pytest.mark.asyncio
async def test_write_gate_draft_approval_and_replay_execute_provider_once():
    h.PLAN["p"] = _email_plan()
    draft = await h.turn("Send an email to alice@example.test with the deployment report.")
    assert draft.get("pending_actions")
    assert h.CALLS == []
    pending = await h.pending_for()
    assert len(pending) == 1

    first = await _approve_existing(pending)
    assert len(h.CALLS) == 1
    assert h.CALLS[0][1] == "send_email"
    assert first["envelopes"][0]["status"] == "success"

    replay = await _approve_existing(pending)
    assert len(h.CALLS) == 1
    assert replay.get("execution_steps") == [] or replay.get("direct_response") is True


@pytest.mark.asyncio
async def test_failed_calendar_write_is_error_and_same_request_can_retry_once():
    h.PLAN["p"] = _calendar_plan()
    h.PROVIDER[("google_cal", "create_event")] = ToolResult.from_http_status(
        503, "Failed to create event: 503"
    )
    first_draft = await h.turn("Schedule the release review tomorrow at 3pm.")
    pending = await h.pending_for()
    assert len(pending) == 1
    first = await _approve_existing(pending)
    assert first["envelopes"][0]["status"] == "error"
    assert "Failed to create event" in " ".join(first.get("source_notes", []))
    failed_action = await PendingActionStore(h.fake_redis(), 900).get(
        pending[0]["action_id"], tenant_id="T1", user_id="U1", session_id="S1"
    )
    assert failed_action.status == "failed"
    failed_key = h.CALLS[0][4]

    h.PROVIDER[("google_cal", "create_event")] = ToolResult.success(
        "Event created: Release review", data={"id": "event-1"}
    )
    retry_draft = await h.turn("Schedule the release review tomorrow at 3pm.")
    retry_pending = await h.pending_for()
    assert len(retry_pending) == 1
    retry_action = await PendingActionStore(h.fake_redis(), 900).get(
        retry_pending[0]["action_id"], tenant_id="T1", user_id="U1", session_id="S1"
    )
    assert retry_action.idempotency_key == failed_key
    retried = await _approve_existing(retry_pending)
    assert retried["envelopes"][0]["status"] == "success"
    assert len(h.CALLS) == 2
    assert h.CALLS[0][4] == h.CALLS[1][4]


@pytest.mark.asyncio
async def test_read_failure_does_not_discard_independent_healthy_source():
    h.PROVIDER[("jira", "search_issues")] = ToolResult.from_http_status(
        503, "Jira API returned 503 Service Unavailable"
    )
    h.PROVIDER[("slack", "search_messages")] = ToolResult.success(
        "Slack result retained", data={"items": [{"id": "m1", "text": "Slack result retained"}], "total_known": 1}
    )
    h.PLAN["p"] = h.tasks_plan(
        PlanTask(task_id="jira-read", source="jira", tool_id="jira.search_issues", arguments={"status": "In Progress"}),
        PlanTask(task_id="slack-read", source="slack", tool_id="slack.search_messages", arguments={"query": "release"}),
    )
    result = await h.turn("Search Jira and Slack for release updates.")
    by_tool = {envelope["tool"]: envelope for envelope in result["envelopes"]}
    assert by_tool["search_issues"]["status"] == "error"
    assert by_tool["search_messages"]["status"] == "success"
    assert "Slack result retained" in result["tool_output"]
    assert any("Jira" in note or "jira" in note for note in result["source_notes"])


@pytest.mark.asyncio
async def test_real_registry_catalog_has_typed_read_capabilities():
    catalog = plugin_registry.get_all_tools()
    read_tools = [tool for tool in catalog if tool.category.value == "READ"]
    assert read_tools
    catalog_ids = {f"{plugin.name}.{tool.name}" for plugin in plugin_registry.all_plugins for tool in plugin.get_tools()}
    assert catalog_ids
    assert all(tool.name for tool in read_tools)


@pytest.mark.asyncio
async def test_user_typed_recipient_is_accepted_but_lookalike_is_rejected():
    from package.app.agent.trust import classify_provenance, ProvenanceClass

    typed = "Please email alice@corp.com.au the report"
    exact = classify_provenance("alice@corp.com.au", user_text=typed)
    lookalike = classify_provenance("alice@corp.com", user_text=typed)
    assert exact.provenance == ProvenanceClass.USER_TEXT
    assert lookalike.provenance != ProvenanceClass.USER_TEXT


def _argument_sample(name, schema):
    """Provide schema-valid placeholders; entity IDs are resolved by real adapters."""
    entity_values = {
        "team_id": "t-999", "channel_id": "c-100", "channel": "general",
        "ticket": "KAN-1", "project": "PLAT", "file_id": "file-9",
        "file_ids": ["file-9"], "folder_id": "folder-1", "parent_id": "folder-1",
        "new_folder_id": "folder-1", "query": "release", "q": "release",
        "text": "release", "email": "alice@example.test", "user_id": "user-1",
        "message_id": "message-1", "event_id": "event-1", "id": "item-1",
        "summary": "Audit smoke test", "start": "2026-10-16T15:00:00+05:30",
        "end": "2026-10-16T16:00:00+05:30", "timezone": "Asia/Kolkata",
    }
    if name in entity_values:
        return entity_values[name]
    if isinstance(schema, dict):
        if "default" in schema:
            return schema["default"]
        kind = schema.get("type", "string")
        if isinstance(kind, list):
            kind = next((value for value in kind if value != "null"), "string")
        if kind == "integer":
            return max(1, int(schema.get("minimum", 1)))
        if kind == "number":
            return max(1.0, float(schema.get("minimum", 1)))
        if kind == "boolean":
            return False
        if kind == "array":
            return []
        if kind == "object":
            return {}
        if isinstance(schema.get("enum"), list) and schema["enum"]:
            return schema["enum"][0]
    return "example"


def _resolver_payloads():
    return {
        ("teams", "list_teams"): ToolResult.success("Showing 1 results.\nPlatform Team (ID: t-999)", data={"items": [{"id": "t-999", "displayName": "Platform Team"}], "total_known": 1}),
        ("teams", "list_channels"): ToolResult.success("Showing 1 results.\nRelease Channel (ID: c-100)", data={"items": [{"id": "c-100", "displayName": "Release Channel", "name": "Release Channel"}], "total_known": 1}),
        ("teams", "list_members"): ToolResult.success("Showing 1 results.\nAlex Rivera (ID: u-17)", data={"items": [{"id": "u-17", "displayName": "Alex Rivera", "mail": "alex@example.test"}], "total_known": 1}),
        ("slack", "list_channels"): ToolResult.success("Slack channels: #general", data={"items": [{"id": "C123", "name": "general"}], "total_known": 1}),
        ("jira", "list_projects"): ToolResult.success("Showing 1 results.\nPLAT — Platform (software)", data={"items": [{"key": "PLAT", "name": "Platform", "type": "software"}], "total_known": 1}),
        ("jira", "search_issues"): ToolResult.success("Showing 1 results.\nKAN-1 [In Progress] Fix login — Alice", data={"items": [{"key": "KAN-1", "status": "In Progress", "summary": "Fix login", "assignee": "Alice"}], "total_known": 1}),
        ("google_drive", "search_files"): ToolResult.success("Google Drive: Showing 1 results.\n**Injection_Test.docx** `File` `id:file-9`", data={"items": [{"id": "file-9", "name": "Injection_Test.docx"}], "total_known": 1}),
        ("google_drive", "list_folders"): ToolResult.success("Google Drive folders: Showing 1 results.\n**Platform** `Folder` `id:folder-1`", data={"items": [{"id": "folder-1", "name": "Platform", "mimeType": "application/vnd.google-apps.folder"}], "total_known": 1}),
        ("email", "list_labels"): ToolResult.success("Gmail labels: Project Alpha [id:LBL-9]", data={"items": [{"id": "LBL-9", "name": "Project Alpha", "type": "user"}], "total_known": 1}),
    }


@pytest.mark.asyncio
async def test_every_live_read_capability_preserves_peer_source_for_failure_matrix(monkeypatch):
    """Real dispatch nodes + all live catalog READ tools across 8 result classes."""
    from package.app.agent.capability_catalog import CapabilityCatalog

    monkeypatch.setattr(nodes.settings, "PROVIDER_MAX_RETRIES", 0)
    monkeypatch.setattr(nodes.settings, "PROVIDER_RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(nodes.settings, "PROVIDER_RETRY_MAX_SECONDS", 0.0)
    catalog = CapabilityCatalog.from_registry(plugin_registry)
    read_caps = [cap for cap in catalog.all() if cap.category == "READ"]
    assert read_caps
    outcomes = ("ok", "4xx", "401", "403", "5xx", "timeout", "empty", "not_connected")

    for cap in read_caps:
        for outcome in outcomes:
            await h.reset_harness()
            for key, value in _resolver_payloads().items():
                h.PROVIDER[key] = value
            args = {
                name: _argument_sample(name, schema)
                for name, schema in cap.parameters.items()
                if name in cap.required
            }
            if outcome == "ok":
                result_value = ToolResult.success(
                    f"{cap.tool_id} read successfully",
                    data={"items": [{"id": "read-1", "name": "Read item"}], "total_known": 1},
                )
            elif outcome == "4xx":
                result_value = ToolResult.from_http_status(400, "Provider rejected request (HTTP 400).")
            elif outcome == "401":
                result_value = ToolResult.from_http_status(401, "Integration token expired; reconnect required.")
            elif outcome == "403":
                result_value = ToolResult.from_http_status(
                    403, "Provider scope is insufficient.",
                    capability_message="This operation requires an additional provider scope.",
                )
            elif outcome == "5xx":
                result_value = ToolResult.from_http_status(503, "Provider unavailable (HTTP 503).")
            elif outcome == "timeout":
                result_value = ToolResult.timed_out("Provider request timed out.")
            elif outcome == "empty":
                result_value = ToolResult.success("", data={"items": [], "total_known": 0})
            else:
                result_value = ToolResult("not_connected", "Integration is not connected.", error_code="not_connected", user_message="Integration is not connected.")
            h.PROVIDER[(cap.plugin, cap.name)] = result_value
            peer_tool = "list_events" if cap.plugin == "email" else "get_inbox_stats"
            peer_plugin = "google_cal" if cap.plugin == "email" else "email"
            peer_result = ToolResult.success(
                "HEALTHY_PEER_RESULT", data={"items": [{"id": "peer-1", "name": "Healthy peer"}], "total_known": 1},
            )
            h.PROVIDER[(peer_plugin, peer_tool)] = peer_result
            peer_args = {}
            h.PLAN["p"] = h.tasks_plan(
                PlanTask(task_id="target-read", source=cap.plugin, tool_id=cap.tool_id, arguments=args),
                PlanTask(task_id="healthy-peer", source=peer_plugin, tool_id=f"{peer_plugin}.{peer_tool}", arguments=peer_args),
            )
            result = await h.turn(f"Read using {cap.tool_id} and preserve independent results.")
            by_tool = {envelope["tool"]: envelope for envelope in result.get("envelopes", [])}
            assert cap.name in by_tool, (cap.tool_id, outcome, result.get("plan_trace"))
            assert "HEALTHY_PEER_RESULT" in result.get("tool_output", ""), (cap.tool_id, outcome, result.get("tool_output"))
            if outcome in {"ok", "empty"}:
                assert by_tool[cap.name]["status"] == "success", (cap.tool_id, outcome, by_tool[cap.name])
            else:
                assert by_tool[cap.name]["status"] == "error", (cap.tool_id, outcome, by_tool[cap.name])
                assert any(cap.plugin in str(note) or cap.name in str(note) for note in result.get("source_notes", [])), (cap.tool_id, outcome, result.get("source_notes"))
