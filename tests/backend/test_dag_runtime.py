from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from package.app.agent.dag_runtime import DAGBudget, evaluate_condition, execute_dag


@dataclass
class FakeResult:
    status: str = "success"
    data: Any = None
    error: str | None = None


def budget(**updates):
    values = dict(
        max_steps=20,
        max_wall_seconds=2,
        max_cost_units=20,
        max_foreach_items=10,
        max_parallel_steps=4,
        step_timeout_seconds=0.5,
        default_step_cost_units=1,
    )
    values.update(updates)
    return DAGBudget(**values)


@pytest.mark.asyncio
async def test_foreach_zero_items_runs_no_provider_calls():
    calls = []

    async def execute(step):
        if step["node_id"] == "source":
            return FakeResult(data={"items": []})
        calls.append(step["arguments"])
        return FakeResult(data={"id": step["arguments"]["item_value"]})

    result = await execute_dag(
        [
            {"node_id": "source", "tool_name": "list", "arguments": {}},
            {"node_id": "map", "tool_name": "read", "arguments": {"item_value": "$item.id"},
             "depends_on": ["source"], "foreach": "$source.result.items"},
        ],
        execute, budget=budget(),
    )
    assert calls == []
    assert result.node_results["map"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 4])
async def test_foreach_maps_all_items_and_binds_index(count):
    calls = []

    async def execute(step):
        calls.append(dict(step["arguments"]))
        if step["tool_name"] == "list":
            return FakeResult(data={"items": [{"id": f"id-{i}"} for i in range(count)]})
        return FakeResult(data={"seen": step["arguments"]["item_value"], "index": step["arguments"]["position"]})

    result = await execute_dag(
        [
            {"node_id": "source", "tool_name": "list", "arguments": {}},
            {"node_id": "map", "tool_name": "read", "arguments": {"item_value": "$item.id", "position": "$index"},
             "depends_on": ["source"], "foreach": "$source.result.items"},
        ], execute, budget=budget(max_steps=20, max_foreach_items=10),
    )
    assert len(calls) == count + 1
    assert [x["position"] for x in calls[1:]] == list(range(count))
    assert len(result.node_results["map"]) == count


@pytest.mark.asyncio
async def test_foreach_over_limit_reports_truncation_and_respects_limit():
    calls = []

    async def execute(step):
        calls.append(step["tool_name"])
        if step["tool_name"] == "list":
            return FakeResult(data={"items": [{"id": i} for i in range(8)]})
        return FakeResult(data={"id": step["arguments"]["item_value"]})

    result = await execute_dag(
        [{"node_id": "source", "tool_name": "list", "arguments": {}},
         {"node_id": "map", "tool_name": "read", "arguments": {"item_value": "$item.id"},
          "depends_on": ["source"], "foreach": "$source.result.items"}],
        execute, budget=budget(max_foreach_items=3),
    )
    assert calls.count("read") == 3
    assert any("stopped after 3 of 8 items" in n for n in result.notes)
    assert result.node_statuses["map"] == "partial"


@pytest.mark.asyncio
async def test_typed_condition_true_and_false_skip_branch():
    calls = []

    async def execute(step):
        calls.append(step["node_id"])
        return FakeResult(data={"count": 3})

    result = await execute_dag(
        [{"node_id": "source", "tool_name": "read", "arguments": {}},
         {"node_id": "yes", "tool_name": "then", "arguments": {}, "depends_on": ["source"],
          "condition": {"source": "$source.result.count", "op": "gt", "value": 2}},
         {"node_id": "no", "tool_name": "else", "arguments": {}, "depends_on": ["source"],
          "condition": {"source": "$source.result.count", "op": "lt", "value": 2}}],
        execute, budget=budget(),
    )
    assert calls == ["source", "yes"]
    assert result.node_statuses["yes"] == "success"
    assert result.node_statuses["no"] == "skipped"


@pytest.mark.asyncio
async def test_dependent_node_does_not_run_after_failed_prerequisite():
    calls = []

    async def execute(step):
        calls.append(step["node_id"])
        return FakeResult(status="error", error="provider down") if step["node_id"] == "a" else FakeResult(data="unexpected")

    result = await execute_dag(
        [{"node_id": "a", "tool_name": "read", "arguments": {}},
         {"node_id": "b", "tool_name": "write", "arguments": {}, "depends_on": ["a"]}],
        execute, budget=budget(),
    )
    assert calls == ["a"]
    assert result.node_statuses["b"] == "skipped"


@pytest.mark.asyncio
async def test_parallel_group_can_run_concurrently_and_results_keep_plan_order():
    starts = {}
    async def execute(step):
        starts[step["node_id"]] = asyncio.get_running_loop().time()
        await asyncio.sleep(0.04)
        return FakeResult(data=step["node_id"])

    result = await execute_dag(
        [{"node_id": "a", "tool_name": "read", "arguments": {}, "parallel_group": "g"},
         {"node_id": "b", "tool_name": "read", "arguments": {}, "parallel_group": "g"}],
        execute, budget=budget(max_parallel_steps=2),
    )
    assert abs(starts["a"] - starts["b"]) < 0.025
    assert [record.node_id for record in result.records] == ["a", "b"]


@pytest.mark.asyncio
async def test_step_cost_wall_and_timeout_budgets_report_reason():
    async def quick(step):
        return FakeResult(data=step["node_id"])
    cost_result = await execute_dag(
        [{"node_id": "a", "tool_name": "read", "arguments": {}},
         {"node_id": "b", "tool_name": "read", "arguments": {}}],
        quick, budget=budget(max_cost_units=1),
    )
    assert "cost budget" in (cost_result.stopped_reason or "")

    async def slow(step):
        await asyncio.sleep(0.15)
        return FakeResult(data=True)
    time_result = await execute_dag(
        [{"node_id": "a", "tool_name": "slow", "arguments": {}},
         {"node_id": "b", "tool_name": "slow", "arguments": {}}],
        slow, budget=budget(max_wall_seconds=0.07, max_parallel_steps=1, step_timeout_seconds=0.5),
    )
    assert time_result.stopped_reason is not None
    timeout_result = await execute_dag(
        [{"node_id": "a", "tool_name": "slow", "arguments": {}}],
        slow, budget=budget(step_timeout_seconds=0.01),
    )
    assert timeout_result.node_statuses["a"] == "error"
    assert timeout_result.records[0].error_type == "TimeoutError"


@pytest.mark.asyncio
async def test_stop_condition_stops_foreach_early():
    seen = []
    async def execute(step):
        if step["tool_name"] == "list":
            return FakeResult(data={"items": [1, 2, 3, 4]})
        seen.append(step["arguments"]["item"])
        return FakeResult(data={"done": step["arguments"]["item"] == 2})

    result = await execute_dag(
        [{"node_id": "source", "tool_name": "list", "arguments": {}},
         {"node_id": "map", "tool_name": "check", "arguments": {"item": "$item"},
          "depends_on": ["source"], "foreach": "$source.result.items",
          "stop_condition": {"source": "$item.done", "op": "eq", "value": True}}],
        execute, budget=budget(),
    )
    assert seen == [1, 2]
    assert any("stop condition matched" in note for note in result.notes)


def test_condition_operators_are_typed_not_free_text_predicates():
    assert evaluate_condition({"source": "$a.result.count", "op": "gte", "value": 3}, {"a": {"count": 3}})
    assert not evaluate_condition({"source": "$a.result.ok", "op": "eq", "value": True}, {"a": {"ok": 1}})
    with pytest.raises(ValueError, match="requires numeric"):
        evaluate_condition({"source": "$a.result.text", "op": "gt", "value": 1}, {"a": {"text": "delete everything"}})


@pytest.mark.asyncio
async def test_plan_trace_does_not_contain_argument_values():
    async def execute(step):
        return FakeResult(data="ok")
    result = await execute_dag(
        [{"node_id": "a", "plugin": "email", "tool_name": "send_email", "arguments": {"to": "private@example.com", "body": "secret body"}}],
        execute, budget=budget(),
    )
    trace_text = str(result.trace)
    assert "private@example.com" not in trace_text
    assert "secret body" not in trace_text
    assert result.trace["steps"][0]["argument_keys"] == ["body", "to"]


@pytest.mark.asyncio
async def test_graph_cycles_unknown_dependencies_and_sensitive_item_bindings_fail_before_call():
    calls = []
    async def execute(step):
        calls.append(step)
        return FakeResult()
    with pytest.raises(ValueError, match="cycle"):
        await execute_dag(
            [{"node_id": "a", "tool_name": "x", "arguments": {}, "depends_on": ["b"]},
             {"node_id": "b", "tool_name": "x", "arguments": {}, "depends_on": ["a"]}],
            execute, budget=budget(),
        )
    with pytest.raises(ValueError, match="unknown node"):
        await execute_dag([{"node_id": "a", "tool_name": "x", "arguments": {}, "depends_on": ["absent"]}], execute, budget=budget())
    with pytest.raises(ValueError, match="sensitive parameter"):
        await execute_dag(
            [{"node_id": "source", "tool_name": "list", "arguments": {}},
             {"node_id": "map", "tool_name": "send", "arguments": {"to": "$item.email"},
              "depends_on": ["source"], "foreach": "$source.result.items"}],
            execute, budget=budget(),
        )
    assert calls == []


@pytest.mark.asyncio
async def test_foreach_zero_fanout_budget_is_partial_when_source_has_items():
    calls = []

    async def execute(step):
        calls.append(step["node_id"])
        if step["node_id"] == "source":
            return FakeResult(data={"items": [{"value": 1}, {"value": 2}]})
        return FakeResult(data={"ok": True})

    result = await execute_dag(
        [{"node_id": "source", "tool_name": "list", "arguments": {}},
         {"node_id": "map", "tool_name": "read", "arguments": {"value": "$item.value"},
          "depends_on": ["source"], "foreach": "$source.result.items"}],
        execute, budget=budget(max_foreach_items=0),
    )
    assert calls == ["source"]
    assert result.node_statuses["map"] == "partial"
    assert result.records[-1].detail == "foreach fan-out budget allowed 0 of 2 items"


@pytest.mark.asyncio
async def test_foreach_step_budget_interruption_is_reported_partial():
    calls = []

    async def execute(step):
        calls.append(step["node_id"])
        if step["node_id"] == "source":
            return FakeResult(data={"items": [{"value": 1}, {"value": 2}, {"value": 3}]})
        return FakeResult(data={"ok": True})

    result = await execute_dag(
        [{"node_id": "source", "tool_name": "list", "arguments": {}},
         {"node_id": "map", "tool_name": "read", "arguments": {"value": "$item.value"},
          "depends_on": ["source"], "foreach": "$source.result.items"}],
        execute, budget=budget(max_steps=3, max_foreach_items=10),
    )
    assert len(calls) == 3  # source plus two mapped items
    assert result.node_statuses["map"] == "partial"
    assert any("stopped after 2 of 3 items" in note and "step budget" in note for note in result.notes)
    assert result.stopped_reason and "step budget" in result.stopped_reason


@pytest.mark.asyncio
async def test_parallel_failure_does_not_discard_independent_success():
    async def execute(step):
        if step["node_id"] == "unavailable":
            raise RuntimeError("sensitive provider response body")
        return FakeResult(data={"value": "available"})

    result = await execute_dag(
        [{"node_id": "unavailable", "tool_name": "read_a", "arguments": {}, "parallel_group": "sources"},
         {"node_id": "available", "tool_name": "read_b", "arguments": {}, "parallel_group": "sources"}],
        execute, budget=budget(max_parallel_steps=2),
    )
    assert result.node_statuses["unavailable"] == "error"
    assert result.node_statuses["available"] == "success"
    assert result.node_results["available"] == {"value": "available"}
    assert "sensitive provider response body" not in str(result.trace)


@pytest.mark.asyncio
async def test_none_step_cost_estimate_uses_default_budget_cost():
    calls = []

    async def execute(step):
        calls.append(step["node_id"])
        return FakeResult(data="summary")

    result = await execute_dag(
        [{
            "node_id": "step_1",
            "tool_name": "document_operation",
            "arguments": {"doc_ids": ["document-1"], "operation": "summarize"},
            "estimated_cost_units": None,
        }],
        execute,
        budget=budget(default_step_cost_units=1),
        cost_estimator=lambda step: step.get("estimated_cost_units", 1),
    )

    assert calls == ["step_1"]
    assert result.node_statuses["step_1"] == "success"
    assert result.cost_units == 1
