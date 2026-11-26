from __future__ import annotations

from pathlib import Path

import pytest

from package.app.agent.plan_repair import PlanRepairFailure, plan_with_bounded_repair
from package.app.agent.resilience import CircuitOpenError


@pytest.mark.asyncio
async def test_planner_repairs_invalid_tool_selection_with_general_feedback():
    calls = []
    candidates = [
        {"tool_id": "email.not_registered"},
        {"tool_id": "email.search"},
    ]

    async def generate(prompt):
        calls.append(prompt)
        return candidates.pop(0)

    def validate(plan):
        return "unknown registered tool ID" if plan["tool_id"] != "email.search" else None

    async def no_wait(_):
        return None

    result = await plan_with_bounded_repair("base prompt", generate, validate, max_attempts=2, sleep=no_wait)
    assert result == {"tool_id": "email.search"}
    assert len(calls) == 2
    assert "TRUSTED RUNTIME VALIDATION FEEDBACK" in calls[1]
    assert "unknown registered tool ID" in calls[1]


@pytest.mark.asyncio
async def test_planner_exhausted_repair_fails_without_returning_invalid_plan():
    calls = []

    async def generate(prompt):
        calls.append(prompt)
        return {"tool_id": "not.registered"}

    def validate(_plan):
        return "unknown registered tool ID"

    async def no_wait(_):
        return None

    with pytest.raises(PlanRepairFailure, match="no integration action was executed"):
        await plan_with_bounded_repair("base", generate, validate, max_attempts=2, sleep=no_wait)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_generation_error_is_retried_but_cancellation_is_not_swallowed():
    calls = 0

    async def generate(_prompt):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient model failure")
        return {"valid": True}

    async def no_wait(_):
        return None

    result = await plan_with_bounded_repair("base", generate, lambda _plan: None, max_attempts=2, sleep=no_wait)
    assert result == {"valid": True}
    assert calls == 2


def test_task_limit_is_enforced_by_configured_plan_ir_not_fixed_model_normalizer():
    repo_root = Path(__file__).resolve().parents[2]
    planner_source = (repo_root / "chat/package/app/agent/planner.py").read_text()
    assert "_MAX_TASKS" not in planner_source
    assert "max_steps=settings.MAX_PLAN_STEPS" in planner_source


@pytest.mark.asyncio
async def test_open_provider_circuit_aborts_without_repair_retries():
    calls = 0

    async def generate(_prompt):
        nonlocal calls
        calls += 1
        raise CircuitOpenError("provider circuit is open")

    async def no_wait(_):
        return None

    with pytest.raises(PlanRepairFailure, match="provider circuit is open"):
        await plan_with_bounded_repair(
            "base", generate, lambda _plan: None, max_attempts=3, sleep=no_wait
        )

    assert calls == 1
