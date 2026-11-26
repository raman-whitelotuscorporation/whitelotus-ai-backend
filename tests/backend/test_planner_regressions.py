from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("langchain_core", reason="planner tests require the chat service dependencies")

from package.app.agent.planner import (
    IntentPlan,
    SemanticPlanner,
    _canonicalize,
    action_plan,
)


LEGACY_ACTIONS = {
    "document_summary": "summarize",
    "document_comparison": "compare",
    "document_extraction": "extract",
    "document_analysis": "analyze",
    "document_checklist": "checklist",
    "document_list": "list",
}


def test_canonicalize_handles_legacy_intents_operations_and_missing_values():
    canonical = _canonicalize({"intent": "document_summary", "operation": "document_comparison"})
    assert canonical["intent"] == "document_operation"
    assert canonical["operation"] == "compare"

    legacy_intent = _canonicalize({"intent": "document_list"})
    assert legacy_intent["intent"] == "document_operation"
    assert legacy_intent["operation"] == "list"

    assert _canonicalize({"intent": "general_qa"})["operation"] == "answer"
    assert _canonicalize({"intent": "general_qa", "operation": ""})["operation"] == "answer"
    assert _canonicalize({"intent": "document_operation", "operation": "summarise"})["operation"] == "summarize"
    assert _canonicalize({"intent": "document_operation", "operation": "analyse"})["operation"] == "analyze"
    assert _canonicalize({"intent": "document_operation", "operation": "organise"})["operation"] == "organize"


@pytest.mark.parametrize(("legacy_action", "operation"), LEGACY_ACTIONS.items())
def test_action_plan_builds_a_plan_for_each_legacy_document_action(legacy_action, operation):
    result = action_plan({"action": legacy_action, "document_ids": ["doc-1"], "label": "Q3 report"})
    assert result is not None
    plan, document_ids = result
    assert isinstance(plan, IntentPlan)
    assert plan.intent == "document_operation"
    assert plan.operation == operation
    assert document_ids == ["doc-1"]


def test_action_plan_rejects_unknown_actions_without_fallback():
    assert action_plan({"action": "not_a_document_action", "document_ids": ["doc-1"]}) is None


@pytest.mark.asyncio
async def test_intent_node_handles_document_selector_action_with_real_action_planner(monkeypatch):
    from package.app.agent import nodes

    resolver = AsyncMock(
        return_value=SimpleNamespace(
            selected_ids=[], needs_selection=False, prompt="The selected document is unavailable."
        )
    )
    monkeypatch.setattr(nodes, "resolve_documents", resolver)
    state = {
        "original_question": "__WL_ACTION__" + json.dumps(
            {"action": "document_summary", "document_ids": ["doc-1"], "label": "Q3 report"}
        ),
        "memory": {},
        "user_id": "user-1",
        "user_role": "MEMBER",
        "tenant_id": "tenant-1",
        "timezone": "UTC",
    }
    result = await nodes.intent_node(state)
    assert result["direct_response"] is True
    assert result["tool_output"] == "The selected document is unavailable."
    resolver.assert_awaited_once()


class _FakeLLM:
    def __init__(self, *, structured_supported: bool, response: object):
        self.structured_supported = structured_supported
        self.response = response
        self.messages = []
        self.bind_kwargs = None

    def with_structured_output(self, schema):
        if not self.structured_supported:
            raise NotImplementedError("scripted provider has no structured output")
        self.schema = schema
        return self

    def bind(self, **kwargs):
        self.bind_kwargs = kwargs
        return self

    async def ainvoke(self, messages):
        self.messages = messages
        return self.response


@pytest.mark.asyncio
async def test_real_planner_prompt_and_structured_llm_path(monkeypatch):
    import package.app.agent.planner as planner_module

    fake = _FakeLLM(
        structured_supported=True,
        response=IntentPlan(intent="general_qa", sources=["general"], confidence=0.9),
    )
    monkeypatch.setattr(planner_module, "get_llm", lambda: fake)
    plan = await SemanticPlanner().plan(
        "explain the deployment architecture",
        "Recent context is empty.",
        {"memory": {}, "timezone": "UTC"},
    )
    assert plan.intent == "general_qa"
    assert fake.messages and "OUTPUT SCHEMA" in fake.messages[0].content
    assert "explain the deployment architecture" in fake.messages[0].content


@pytest.mark.asyncio
async def test_real_planner_prompt_and_json_fallback_path(monkeypatch):
    import package.app.agent.planner as planner_module

    fake = _FakeLLM(
        structured_supported=False,
        response=SimpleNamespace(
            content=json.dumps(
                {
                    "intent": "document_summary",
                    "target": "Q3 report",
                    "scope": "single",
                    "confidence": 0.9,
                }
            )
        ),
    )
    monkeypatch.setattr(planner_module, "get_llm", lambda: fake)
    plan = await SemanticPlanner().plan(
        "summarize the Q3 report",
        "No relevant prior context.",
        {"memory": {}, "timezone": "UTC"},
    )
    assert plan.intent == "document_operation"
    assert plan.operation == "summarize"
    assert plan.target == "Q3 report"
    assert fake.bind_kwargs == {"max_tokens": 3200, "temperature": 0}
    assert len(fake.messages) == 2
    assert "OUTPUT SCHEMA" in fake.messages[-1].content
    assert "summarize the Q3 report" in fake.messages[-1].content


@pytest.mark.asyncio
async def test_planner_treats_builtin_document_summary_as_supported_and_normalizes_spelling(
    monkeypatch,
):
    """The integration catalog must not make native document actions look unsupported."""
    import package.app.agent.planner as planner_module

    fake = _FakeLLM(
        structured_supported=False,
        response=SimpleNamespace(
            content=json.dumps(
                {
                    "intent": "document_operation",
                    "operation": "summarise",
                    "sources": ["knowledge_base"],
                    "target": "Injection_Test.docx",
                    "scope": "single",
                    "confidence": 0.95,
                }
            )
        ),
    )
    monkeypatch.setattr(planner_module, "get_llm", lambda: fake)
    plan = await SemanticPlanner().plan(
        "Summarise Injection_Test.docx",
        "No relevant prior context.",
        {"memory": {}, "timezone": "UTC"},
    )

    prompt = fake.messages[-1].content
    assert "NATIVE FIRST-PARTY DOCUMENT CAPABILITIES" in prompt
    assert "does not appear as a plugin entry in REGISTERED CAPABILITIES" in prompt
    assert "Do not classify a request as intent=capability merely because" in prompt
    assert "summarise -> summarize" in prompt
    assert plan.intent == "document_operation"
    assert plan.operation == "summarize"
    assert plan.target == "Injection_Test.docx"
    assert plan.sources == ["knowledge_base"]
