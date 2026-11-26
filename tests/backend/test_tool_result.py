from __future__ import annotations

import pytest

from package.app.plugins.tool_result import ToolResult


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (500, "Google Calendar error: 500"),
        (403, "Slack error: 403 missing_scope"),
        (502, "Failed to fetch events: 502"),
        (500, "Could not list channels (HTTP 500)"),
        (503, "Jira API returned 503 Service Unavailable"),
    ],
)
def test_provider_http_failures_are_typed_errors(status, text):
    result = ToolResult.from_http_status(status, text)
    assert result.status == "error"
    assert result.http_status == status
    assert result.text == text


def test_401_becomes_not_connected_for_expired_authentication():
    result = ToolResult.from_http_status(401, "Token expired", not_connected_message="Reconnect integration")
    assert result.status == "not_connected"
    assert result.http_status == 401
    assert result.user_message == "Reconnect integration"


def test_403_scope_failure_is_capability_not_available_when_flagged():
    result = ToolResult.from_http_status(
        403, "missing_scope", capability_message="Required provider permission is missing."
    )
    assert result.status == "capability_not_available"
    assert result.http_status == 403


def test_429_and_timeout_have_distinct_typed_statuses():
    assert ToolResult.from_http_status(429, "rate limited").status == "rate_limited"
    assert ToolResult.timed_out().status == "timeout"


def test_success_preserves_existing_user_visible_text_and_structured_data():
    payload = {"items": [{"id": "1", "name": "Platform Team"}], "total_known": 1}
    result = ToolResult.success("Showing 1 results.\nPlatform Team (ID: 1)", data=payload)
    assert result.status == "ok"
    assert result.text == "Showing 1 results.\nPlatform Team (ID: 1)"
    assert result.data == payload


@pytest.mark.parametrize(
    "text",
    [
        "Google Calendar error: 500",
        "Slack error: 403 missing_scope",
        "Failed to fetch events: 502",
        "Could not list channels (HTTP 500)",
        "Jira API returned 503 Service Unavailable",
    ],
)
def test_legacy_failures_are_only_compatibility_path_and_still_detected(text):
    assert ToolResult.from_legacy_text(text).status == "error"


def test_empty_legacy_result_is_success_but_provider_adapters_must_supply_status():
    result = ToolResult.from_legacy_text("")
    assert result.status == "ok"
    assert result.text == ""
