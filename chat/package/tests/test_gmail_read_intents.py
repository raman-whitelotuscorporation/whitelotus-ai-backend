"""Regression coverage for general Gmail read-intent parsing and safe tool routing."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from package.app.plugins.email import plugin as email_plugin


@pytest.mark.parametrize(("prompt", "expected"), [
    ("Find emails containing the keyword \"invoice\"", '"invoice"'),
    ("Find emails containing the phrase \"payment confirmation\"", '"payment confirmation"'),
    ("Find emails containing \"urgent\" in the subject", "subject:urgent"),
    ("Show emails that have not been read and contain attachments", "is:unread has:attachment"),
    ("Show emails that are not starred", "-is:starred"),
    ("Find emails without attachments", "-has:attachment"),
    ("Show emails that are not important", "-is:important"),
    ("Show the five most recent emails from my inbox", "in:inbox"),
    ("Display the sender, subject, date, and preview of my latest emails", "in:inbox"),
    ("Show the full content of my most recent email", "in:inbox"),
    ("Find emails from senders whose names contain \"Rahul\"", "from:Rahul"),
    ("Find emails from `qa@example.com`", "from:qa@example.com"),
    ("Show emails grouped by sender", "in:inbox"),
    ("Show emails I received but have not replied to", "in:inbox -from:me"),
    ("Show emails from Google Calendar notifications", 'from:"Google Calendar notifications"'),
    ("Find emails related to password reset requests", "password reset requests"),
])
def test_general_read_query_translation(prompt: str, expected: str) -> None:
    assert email_plugin.build_gmail_query(prompt) == expected


def test_explicit_result_limits_do_not_confuse_time_windows() -> None:
    assert email_plugin._requested_result_limit("Show the five most recent emails from my inbox") == 5
    assert email_plugin._requested_result_limit("Show top 5 emails") == 5
    assert email_plugin._requested_result_limit("Show latest email matching invoice") == 1
    assert email_plugin._requested_result_limit("Show emails from the last seven days") == 20
    assert email_plugin._requested_result_limit("Find emails from the last 30 days containing report") == 20


def test_today_uses_a_half_open_calendar_day(monkeypatch) -> None:
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(email_plugin, "datetime", FixedDateTime)
    monkeypatch.setattr(email_plugin.settings, "DEFAULT_USER_TIMEZONE", "")
    assert email_plugin.build_gmail_query("Show me all emails received today") == (
        "in:anywhere after:2026/10/23 before:2026/10/24"
    )


def test_filtered_count_intent_and_body_request_detection() -> None:
    assert email_plugin._is_filtered_count_request("Count emails received from qa@example.com")
    assert email_plugin._is_filtered_count_request("How many messages contain invoice?")
    assert not email_plugin._is_filtered_count_request("Show the latest emails")
    assert email_plugin._requests_full_body("Retrieve the complete body of the email from qa@example.com")
    assert email_plugin._requests_full_body("Summarize my latest unread emails")
    assert not email_plugin._requests_full_body("Display sender, subject, date, and preview")


def test_ambiguous_sender_identity_fails_closed() -> None:
    assert "Which sender" in email_plugin._gmail_query_clarification("Show emails sent by a specific sender")
    assert "provide their name or email" in email_plugin._gmail_query_clarification("Show unread emails from my manager")


def test_read_queries_never_enter_write_intent_due_to_search_terms() -> None:
    read_examples = [
        'Find emails with subject "Reply to client"',
        'Search for emails containing "send a reply"',
        'Show emails about draft approval',
        'List emails with the word forward in the body',
        'Show my Sent folder emails',
    ]
    plugin = email_plugin.EmailPlugin()
    gmail_signal = next(signal for signal in plugin.intent_signals if signal.tool_name == "gmail_query")
    for request in read_examples:
        assert not email_plugin._is_explicit_gmail_write_request(request), request
        routed = gmail_signal.params_fn(request)
        assert routed["tool"] == "gmail_query", (request, routed)

    assert email_plugin._is_explicit_gmail_write_request("Draft an email to qa@example.com")
    assert email_plugin._is_explicit_gmail_write_request("Can you reply to this email")


def test_natural_language_thread_request_routes_to_search_not_empty_thread_id() -> None:
    plugin = email_plugin.EmailPlugin()
    gmail_signal = next(signal for signal in plugin.intent_signals if signal.tool_name == "gmail_query")
    request = 'Show the latest message in the "Team Discussion" email thread'
    args = gmail_signal.params_fn(request)
    assert args["tool"] == "gmail_query"
    assert args["params"]["max_results"] == 1
    assert args["params"]["analysis_question"] == ""
    assert email_plugin._is_thread_detail_request(request)


def test_filtered_count_and_sort_are_preserved_in_routed_arguments() -> None:
    plugin = email_plugin.EmailPlugin()
    gmail_signal = next(signal for signal in plugin.intent_signals if signal.tool_name == "gmail_query")
    count_args = gmail_signal.params_fn("Count emails received from qa@example.com")
    assert count_args["tool"] == "gmail_query"
    assert count_args["params"]["count_only"] is True
    oldest_args = gmail_signal.params_fn("Find the oldest unread email in my inbox")
    assert oldest_args["params"]["sort"] == "oldest"
    assert oldest_args["params"]["max_results"] == 1


class _Response:
    status_code = 200
    def __init__(self, data): self._data = data
    def json(self): return self._data


class _SearchClient:
    def __init__(self, response):
        self.response = response
        self.calls = []
    async def __aenter__(self): return self
    async def __aexit__(self, *_args): return False
    async def get(self, url, *, params=None, **_kwargs):
        self.calls.append((url, dict(params or {})))
        return self.response


def test_explicit_top_n_search_stops_after_requested_results(monkeypatch) -> None:
    items = [
        {"id": f"m{i}", "threadId": f"t{i}", "from": "qa@example.com", "subject": f"Subject {i}", "date": "2026-10-23", "snippet": "preview", "body": ""}
        for i in range(1, 6)
    ]
    client = _SearchClient(_Response({
        "items": items, "query": "in:inbox", "total_known": None,
        "total_estimate": 40, "total_is_estimate": True,
        "next_page_token": "next", "truncated": True,
    }))
    monkeypatch.setattr(email_plugin.httpx, "AsyncClient", lambda **_kwargs: client)
    result = asyncio.run(email_plugin.EmailPlugin()._gmail_query(
        "Show the five most recent emails from my inbox", user_id="test-user",
    ))
    assert result.status in {"ok", "success"}
    assert len(result.data["items"]) == 5
    assert result.data["requested_limit_reached"] is True
    assert result.data["next_page_token"] is None
    assert len(client.calls) == 1


def test_planner_result_limit_is_clamped_to_api_contract():
    assert email_plugin._requested_result_limit("Show 500 emails") == 50
    plugin = email_plugin.EmailPlugin()
    gmail_signal = next(signal for signal in plugin.intent_signals if signal.tool_name == "gmail_query")
    routed = gmail_signal.params_fn("Show top 500 emails")
    assert routed["params"]["max_results"] == 50
