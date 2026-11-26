"""Regression tests for natural-language Gmail folder/tab queries."""
from __future__ import annotations

import pytest

from package.app.plugins.email.plugin import EmailPlugin, build_gmail_query


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("show inbox emails", "in:inbox"),
        ("show emails in Inbox", "in:inbox"),
        ("show sent mail", "in:sent"),
        ("show sent", "in:sent"),
        ("show my sent emails", "in:sent"),
        ("emails I sent", "in:sent"),
        ("show emails in Sent", "in:sent"),
        ("show drafts", "in:drafts"),
        ("show my draft emails", "in:drafts"),
        ("show my draft emails about invoice", "in:drafts invoice"),
        ("show my spam emails", "in:spam"),
        ("show emails in Trash", "in:trash"),
        ("show starred emails", "is:starred"),
        ("show important emails", "is:important"),
        ("show unread emails", "is:unread"),
        ("show read emails", "is:read"),
        ("show emails in Promotions", "category:promotions"),
        ("show emails in Updates", "category:updates"),
        ("show emails in Social", "category:social"),
        ("show emails in Forums", "category:forums"),
        ("show emails in Primary", "category:primary"),
        ("show archived emails", "in:archive"),
        ("show archive", "in:archive"),
        ("show snoozed emails", "in:snoozed"),
        ("show snoozed", "in:snoozed"),
        ("show emails in promotion", "category:promotions"),
        ("show emails in update", "category:updates"),
        ("show muted emails", "is:muted"),
        ("show all mail", "in:anywhere"),
    ],
)
def test_gmail_folder_queries_map_to_gmail_operators(prompt: str, expected: str) -> None:
    assert build_gmail_query(prompt) == expected


def test_existing_draft_list_is_not_misrouted_as_draft_creation() -> None:
    plugin = EmailPlugin()
    signal = next(s for s in plugin.intent_signals if s.pattern.search("show my draft emails"))

    result = signal.params_fn("show my draft emails")

    assert result["tool"] == "read_drafts"
    assert result["params"]["query_text"] == ""


def test_draft_folder_query_preserves_topic_filter() -> None:
    plugin = EmailPlugin()
    signal = next(s for s in plugin.intent_signals if s.pattern.search("show my draft emails about invoice"))

    result = signal.params_fn("show my draft emails about invoice")

    assert result["tool"] == "read_drafts"
    assert result["params"]["query_text"] == "invoice"


def test_composing_a_new_draft_still_routes_to_write_tool() -> None:
    plugin = EmailPlugin()
    signal = next(s for s in plugin.intent_signals if s.pattern.search("draft an email to bob@example.com"))

    result = signal.params_fn("draft an email to bob@example.com")

    assert result["tool"] == "draft_email"


@pytest.mark.parametrize(
    ("prompt", "expected_tool"),
    [
        ("show emails in Sent", "gmail_query"),
        ("show emails in Trash", "gmail_query"),
        ("show emails in Promotions", "gmail_query"),
        ("show snoozed emails", "gmail_query"),
        ("show my draft emails", "read_drafts"),
    ],
)
def test_mailbox_tab_prompts_route_to_email_read_tools(prompt: str, expected_tool: str) -> None:
    plugin = EmailPlugin()
    signal = next(s for s in plugin.intent_signals if s.pattern.search(prompt))
    assert signal.params_fn(prompt)["tool"] == expected_tool
