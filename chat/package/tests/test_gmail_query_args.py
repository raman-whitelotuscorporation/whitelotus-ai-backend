from __future__ import annotations

from types import SimpleNamespace

from package.app.agent.gmail_query_args import populate_missing_gmail_query_text


def test_missing_gmail_query_text_uses_original_user_question() -> None:
    step = {"plugin": "email", "tool_name": "gmail_query", "arguments": {"after": "2026-10-23", "sort": "latest"}}
    state = {"original_question": "Show me emails received on 23rd October", "messages": []}

    populate_missing_gmail_query_text(step, state)

    assert step["arguments"]["query_text"] == "Show me emails received on 23rd October"
    assert step["arguments"]["after"] == "2026-10-23"
    assert step["arguments"]["sort"] == "latest"


def test_explicit_gmail_query_text_is_never_overwritten() -> None:
    step = {"plugin": "email", "tool_name": "gmail_query", "arguments": {"query_text": 'subject:"Project Update"'}}
    state = {"original_question": "show unread emails", "messages": []}

    populate_missing_gmail_query_text(step, state)

    assert step["arguments"]["query_text"] == 'subject:"Project Update"'


def test_last_human_message_is_fallback_when_original_question_missing() -> None:
    user_message = SimpleNamespace(type="human", content="Find messages from Alice yesterday")
    step = {"plugin": "email", "tool_name": "gmail_query", "arguments": {}}
    state = {"messages": [SimpleNamespace(type="ai", content="prior answer"), user_message]}

    populate_missing_gmail_query_text(step, state)

    assert step["arguments"]["query_text"] == "Find messages from Alice yesterday"


def test_never_invents_a_query_when_no_user_text_exists() -> None:
    step = {"plugin": "email", "tool_name": "gmail_query", "arguments": {}}
    populate_missing_gmail_query_text(step, {"messages": []})
    assert "query_text" not in step["arguments"]


def test_other_plugins_and_tools_are_unchanged() -> None:
    step = {"plugin": "jira", "tool_name": "search_issues", "arguments": {}}
    populate_missing_gmail_query_text(step, {"original_question": "Show my emails", "messages": []})
    assert step["arguments"] == {}
