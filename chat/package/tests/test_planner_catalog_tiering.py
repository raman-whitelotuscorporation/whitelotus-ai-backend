"""Planner catalog tiering and JSON-fallback token budget."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from package.app.agent import planner as planner_module
from package.app.plugins.startup import register_all_plugins
from package.app.settings import settings


def _registered_catalog():
    register_all_plugins()
    return planner_module._live_catalog()


def test_unknown_connectivity_returns_full_catalog():
    catalog = _registered_catalog()
    assert planner_module._planner_catalog_text(None) == catalog.prompt_text(max_chars=14000)


def test_connected_subset_is_smaller_but_keeps_every_tool_id():
    catalog = _registered_catalog()
    full = planner_module._planner_catalog_text(None)
    narrowed = planner_module._planner_catalog_text(["email"])
    assert len(narrowed) < len(full)
    for cap in catalog.all():
        assert cap.tool_id in narrowed
    assert isinstance(json.loads(narrowed.split("\nNOT_CONNECTED_TOOL_IDS")[0]), list)


def test_nothing_connected_still_lists_all_tool_ids():
    catalog = _registered_catalog()
    text = planner_module._planner_catalog_text([])
    for cap in catalog.all():
        assert cap.tool_id in text


def test_json_fallback_uses_planner_max_tokens(monkeypatch):
    _registered_catalog()
    seen: dict[str, int] = {}
    plan = {
        "intent": "plugin_query", "operation": "list", "sources": ["email"],
        "tasks": [{"source": "email", "tool_id": "email.gmail_query",
                   "arguments": {"query_text": "x"}, "task_id": "t1"}],
        "confidence": 0.9,
    }

    class FakeLLM:
        def with_structured_output(self, schema):
            raise Exception("unsupported schema additionalProperties")

        def bind(self, **kwargs):
            seen.update(kwargs)

            class Bound:
                async def ainvoke(self, messages):
                    return SimpleNamespace(content=json.dumps(plan), additional_kwargs={}, response_metadata={})

            return Bound()

    monkeypatch.setattr(planner_module, "get_llm", lambda: FakeLLM())
    planner_module._STRUCTURED_UNSUPPORTED.clear()
    monkeypatch.setattr(settings, "PLANNER_MAX_TOKENS", 900)
    result = asyncio.run(planner_module.PLANNER.plan("list emails", "", {"timezone": "UTC"}))
    assert result.tasks[0].tool_id == "email.gmail_query"
    assert seen["max_tokens"] == 900


def _plan_with(tasks, intent="plugin_query"):
    return planner_module.IntentPlan.model_validate({
        "intent": intent, "operation": "list", "sources": ["email"],
        "tasks": tasks, "confidence": 0.9,
    })


def test_plugin_query_without_task_is_rejected_for_repair():
    _registered_catalog()
    error = planner_module._task_plan_validation_error(_plan_with([]))
    assert error and "plugin_query must include at least one task" in error


def test_plugin_query_with_task_and_follow_up_without_task_are_accepted():
    _registered_catalog()
    task = {"source": "email", "tool_id": "email.gmail_query",
            "arguments": {"query_text": "x", "unread": True}, "task_id": "t1"}
    assert planner_module._task_plan_validation_error(_plan_with([task])) is None
    assert planner_module._task_plan_validation_error(_plan_with([], intent="follow_up")) is None


def test_missing_task_triggers_repair_then_succeeds(monkeypatch):
    _registered_catalog()
    bad = {"intent": "plugin_query", "operation": "list", "sources": ["email"], "tasks": [], "confidence": 0.9}
    good = {"intent": "plugin_query", "operation": "list", "sources": ["email"], "confidence": 0.9,
            "tasks": [{"source": "email", "tool_id": "email.gmail_query",
                       "arguments": {"query_text": "x", "unread": True}, "task_id": "t1"}]}
    replies = [bad, good]
    calls = []

    class FakeLLM:
        def with_structured_output(self, schema):
            raise Exception("unsupported schema additionalProperties")

        def bind(self, **kwargs):
            class Bound:
                async def ainvoke(self, messages):
                    calls.append(1)
                    return SimpleNamespace(content=json.dumps(replies[min(len(calls) - 1, 1)]),
                                           additional_kwargs={}, response_metadata={})
            return Bound()

    monkeypatch.setattr(planner_module, "get_llm", lambda: FakeLLM())
    planner_module._STRUCTURED_UNSUPPORTED.clear()
    result = asyncio.run(planner_module.PLANNER.plan("list unread emails", "", {"timezone": "UTC"}))
    assert result.tasks and result.tasks[0].arguments.get("unread") is True
    assert len(calls) == 2


def test_gmail_query_exposes_sort_and_validates_enum():
    catalog = _registered_catalog()
    capability = catalog.get("email.gmail_query")
    assert capability is not None and "sort" in capability.parameters
    ok = {"query_text": "in:inbox", "unread": True, "sort": "oldest", "max_results": 1}
    assert catalog.validate_arguments("email.gmail_query", ok, allow_missing_required=False) == []
    bad = dict(ok, sort="sideways")
    assert catalog.validate_arguments("email.gmail_query", bad, allow_missing_required=False)


def test_oldest_sort_is_forwarded_to_integrations(monkeypatch):
    import httpx
    from package.app.plugins.email import plugin as email_plugin

    seen = {}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, params=None, headers=None):
            seen.update(params or {})
            body = {"items": [{"id": "m1", "from": "a", "subject": "s", "date": "d", "snippet": "x"}],
                    "total_known": 201, "query": "in:inbox is:unread"}
            return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(email_plugin.httpx, "AsyncClient", FakeClient)
    plugin = email_plugin.EmailPlugin()
    out = asyncio.run(plugin.execute("gmail_query", {"query_text": "in:inbox", "unread": True,
                                                      "sort": "oldest", "max_results": 1}, user_id="u1"))
    assert seen.get("sort") == "oldest"
    assert "Order: oldest first" in str(out)


def test_enum_values_survive_compact_catalog():
    catalog = _registered_catalog()
    for names in (None, ["email", "google_cal", "google_drive", "jira"]):
        compact = json.loads(catalog.prompt_text(names, max_chars=1))
        gmail = next(r for r in compact if r["tool_id"] == "email.gmail_query")
        assert gmail["parameters"]["sort"]["enum"] == ["latest", "oldest"]


def test_planner_catalog_shows_sort_enum_for_realistic_connected_set():
    _registered_catalog()
    text = planner_module._planner_catalog_text(["email", "google_cal", "google_drive", "jira"])
    gmail = next(r for r in json.loads(text.split("\nNOT_CONNECTED")[0]) if r["tool_id"] == "email.gmail_query")
    assert gmail["parameters"]["sort"]["enum"] == ["latest", "oldest"]


def test_enum_error_names_allowed_values_and_offending_value():
    catalog = _registered_catalog()
    errors = catalog.validate_arguments(
        "email.gmail_query", {"query_text": "x", "sort": "newest"}, allow_missing_required=False)
    assert errors and "['latest', 'oldest']" in errors[0] and "'newest'" in errors[0]
