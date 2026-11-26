from __future__ import annotations

import asyncio

import pytest

try:
    from package.app.agent import nodes
except ModuleNotFoundError as exc:
    if exc.name == "langchain_core":
        pytest.skip("chat runtime dependencies are not installed in this environment", allow_module_level=True)
    raise


def test_auth_node_reuses_same_request_connection_status_snapshot(monkeypatch):
    """Do not add one network status check per plugin after planning."""
    async def unexpected_live_check(*args, **kwargs):
        raise AssertionError("auth_node should use the known same-request status")

    monkeypatch.setattr(nodes, "_plugin_status", unexpected_live_check)

    result = asyncio.run(nodes.auth_node({
        "required_plugins": ["email", "jira"],
        "connected_plugins": ["email"],
        "connected_plugins_known": True,
        "user_id": "user-1",
    }))

    assert result["auth_status"] == "partial"
    assert result["auth_errors"] == ["jira"]


def test_auth_node_falls_back_to_live_status_when_planner_lookup_failed(monkeypatch):
    calls = []

    async def live_check(user_id: str, plugin: str) -> bool:
        calls.append((user_id, plugin))
        return plugin == "email"

    monkeypatch.setattr(nodes, "_plugin_status", live_check)

    result = asyncio.run(nodes.auth_node({
        "required_plugins": ["email", "jira"],
        "connected_plugins": None,
        "connected_plugins_known": False,
        "user_id": "user-2",
    }))

    assert result["auth_status"] == "partial"
    assert result["auth_errors"] == ["jira"]
    assert calls == [("user-2", "email"), ("user-2", "jira")]
