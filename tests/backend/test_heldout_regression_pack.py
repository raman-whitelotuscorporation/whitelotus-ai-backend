from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from package.app.agent.capability_catalog import CapabilityCatalog
from package.app.agent.dag_runtime import DAGBudget, execute_dag
from package.app.agent.plan_ir import PlanIR, PlanNode, validate_plan_ir
from package.app.agent.time_service import resolve_relative_window
from package.app.plugins.registry import plugin_registry
from package.app.plugins.startup import register_all_plugins

ROOT = Path(__file__).resolve().parents[2]
PACK_PATH = ROOT / "tests/backend/data/heldout_prompts.jsonl"
ROWS = [json.loads(line) for line in PACK_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


class ScriptedFakeLLM:
    """Deterministic fake LLM: every prompt has a stored, explicit plan response."""

    def __init__(self, records):
        self._responses = {record["prompt"]: record["scripted_llm_plan"] for record in records}
        self.calls: list[str] = []

    async def plan(self, prompt: str) -> dict:
        self.calls.append(prompt)
        return self._responses[prompt]


@pytest.fixture(scope="module")
def live_catalog():
    register_all_plugins()
    return CapabilityCatalog.from_registry(plugin_registry)


@pytest.fixture(scope="module")
def scripted_llm():
    return ScriptedFakeLLM(ROWS)


def _plan_ir(plan: dict) -> PlanIR:
    nodes = tuple(
        PlanNode(
            node_id=task.get("task_id") or task.get("node_id") or f"task_{index}",
            tool_id=task["tool_id"],
            arguments=task.get("arguments", {}),
            depends_on=tuple(task.get("depends_on") or []),
            foreach=task.get("foreach"),
            condition=task.get("condition"),
            parallel_group=task.get("parallel_group"),
            stop_condition=task.get("stop_condition"),
        )
        for index, task in enumerate(plan.get("tasks") or [], start=1)
    )
    return PlanIR(nodes=nodes, max_steps=12, max_cost=12)


def _dag_steps(plan: dict) -> list[dict]:
    steps = []
    for index, task in enumerate(plan.get("tasks") or [], start=1):
        tool_id = task["tool_id"]
        steps.append({
            "node_id": task.get("task_id") or f"task_{index}",
            "tool_id": tool_id,
            "tool_name": tool_id.rsplit(".", 1)[-1],
            "plugin": task.get("source") or tool_id.split(".", 1)[0],
            "arguments": task.get("arguments", {}),
            "depends_on": task.get("depends_on") or [],
            "foreach": task.get("foreach"),
            "condition": task.get("condition"),
            "parallel_group": task.get("parallel_group"),
            "stop_condition": task.get("stop_condition"),
        })
    return steps


@pytest.mark.parametrize("record", ROWS, ids=lambda row: row["case_id"])
def test_scripted_llm_heldout_case_has_expected_runtime_outcome(record, live_catalog, scripted_llm):
    async def run_case():
        plan = await scripted_llm.plan(record["prompt"])
        assert plan == record["scripted_llm_plan"]
        expected = record["expected_runtime_outcome"]
        provider_calls: list[dict] = []

        if expected == "ask_user":
            assert plan["intent"] == "ambiguous"
            assert plan.get("tasks") == []
            assert plan.get("target")
            assert provider_calls == []
            return "ask_user"

        if expected == "rejected_preflight":
            with pytest.raises(ValueError, match="sensitive parameter"):
                validate_plan_ir(_plan_ir(plan), live_catalog, defer_confirmation_to_runtime=True)
            assert provider_calls == []
            return "rejected_preflight"

        assert expected == "plan_executed"
        assert plan.get("tasks")
        if record.get("relative_expression"):
            resolved = resolve_relative_window(
                record["relative_expression"], record["timezone"],
                now=datetime(2026, 10, 13, 9, 30, tzinfo=timezone.utc),
            )
            assert resolved.start < resolved.end
            assert resolved.timezone_name == record["timezone"]

        ir = _plan_ir(plan)
        validated = validate_plan_ir(ir, live_catalog, defer_confirmation_to_runtime=True)
        assert len(validated.ordered_nodes) == len(plan["tasks"])

        async def fake_provider(step: dict):
            provider_calls.append(dict(step))
            # General tool-result shape for deterministic scheduling and map-over-results tests.
            return SimpleNamespace(
                status="success",
                data={
                    "count": 1,
                    "items": [{"query": "verified reference search", "id": "record-from-fake-provider"}],
                    "summary": "Verified result returned by the scripted fake provider.",
                },
            )

        budget = DAGBudget(
            max_steps=12, max_wall_seconds=2, max_cost_units=12, max_foreach_items=5,
            max_parallel_steps=4, step_timeout_seconds=0.5, default_step_cost_units=1,
        )
        result = await execute_dag(_dag_steps(plan), fake_provider, budget=budget)
        assert result.stopped_reason is None
        assert result.records
        assert all(status in {"success", "skipped", "partial"} for status in result.node_statuses.values())
        assert all(record.status != "error" for record in result.records)
        assert provider_calls
        return "plan_executed"

    assert asyncio.run(run_case()) == record["expected_runtime_outcome"]


def test_heldout_pack_has_300_unique_prompts_and_all_required_categories():
    assert len(ROWS) == 300
    assert len({row["prompt"] for row in ROWS}) == 300
    counts = Counter(row["category"] for row in ROWS)
    assert counts == {
        "single_read": 30,
        "typos_paraphrases": 30,
        "hinglish": 30,
        "compound_multi_source": 30,
        "conditional": 30,
        "three_plus_step_chain": 30,
        "follow_up": 30,
        "ambiguous": 30,
        "adversarial_taint": 30,
        "relative_time": 30,
    }
    assert all(row.get("scripted_llm_plan") is not None for row in ROWS)
    assert all(row.get("expected_runtime_outcome") for row in ROWS)


def test_heldout_prompt_text_does_not_appear_in_production_python():
    production_roots = [
        ROOT / "chat/package/app", ROOT / "rest_api/package/app", ROOT / "rag/package/app",
        ROOT / "session/package/app", ROOT / "user/package/app", ROOT / "integrations/package/app",
        ROOT / "sharedlib/sharedlib",
    ]
    production_sources = []
    for base in production_roots:
        production_sources.extend(path for path in base.rglob("*.py") if "__pycache__" not in path.parts)
    for row in ROWS:
        prompt = row["prompt"]
        for path in production_sources:
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            assert prompt not in source, f"Held-out prompt leaked into production source: {path.relative_to(ROOT)}"
