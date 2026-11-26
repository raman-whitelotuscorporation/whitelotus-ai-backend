from __future__ import annotations

from pathlib import Path

from package.app.agent.planner_provider_policy import should_use_json_mode_only


def test_target_nvidia_model_uses_json_only_planner_without_changing_model():
    assert should_use_json_mode_only(
        "openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"
    )


def test_other_openrouter_models_keep_structured_output_path():
    assert not should_use_json_mode_only("openrouter", "openai/gpt-4o-mini")


def test_same_model_with_non_openrouter_provider_is_not_special_cased():
    assert not should_use_json_mode_only(
        "openai", "nvidia/nemotron-3-ultra-550b-a55b:free"
    )


def test_planner_applies_model_policy_before_native_structured_call():
    repo_root = Path(__file__).resolve().parents[2]
    source = (repo_root / "chat/package/app/agent/planner.py").read_text()
    policy_call = source.index("json_mode_only = should_use_json_mode_only(")
    structured_call = source.index("structured = llm.with_structured_output(IntentPlan)")
    assert policy_call < structured_call
    assert "if json_mode_only:" in source[policy_call:structured_call]

