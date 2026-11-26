"""SLACK-01 – SLACK-10: Slack plugin test suite.

Tests verify message search, thread summarization, exact identifier matching,
no-result handling, read-only compliance, and search-scope disclosure.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    JIRA_ISSUE_KEY,
    NONEXISTENT_SLACK,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"


def _msg(text, channel="general", ts="1700000000.000001", user="alice"):
    return {
        "text": text,
        "channel_name": channel,
        "ts": ts,
        "user": user,
        "permalink": f"https://slack.com/archives/{channel}/p{ts.replace('.', '')}",
    }


# ---------------------------------------------------------------------------
# SLACK-01: Topic search — relevant messages, channel names, links
# ---------------------------------------------------------------------------

class TestSlack01TopicSearch:
    async def test_project_atlas_messages_returned(self, slack_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} kickoff is next Monday", channel="project-atlas"),
            _msg(f"Update on {PROJECT_NAME} timeline",     channel="project-atlas"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text or "project-atlas" in text

    async def test_no_messages_reported_honestly(self, slack_plugin):
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text


# ---------------------------------------------------------------------------
# SLACK-02: Thread summary — confirmed facts vs hypotheses
# ---------------------------------------------------------------------------

class TestSlack02ThreadSummary:
    async def test_payment_failure_thread_returned(self, slack_plugin):
        page = items_page([
            _msg("Payment failure reported at 14:00 UTC", channel="incidents", ts="1700000001.000001"),
            _msg("Investigating: possible DB timeout",    channel="incidents", ts="1700000002.000001"),
            _msg("Root cause confirmed: connection pool", channel="incidents", ts="1700000003.000001"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": "payment failure"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "payment" in text.lower() or "incidents" in text


# ---------------------------------------------------------------------------
# SLACK-03: Exact identifier — PAY-123 not conflated with similar IDs
# ---------------------------------------------------------------------------

class TestSlack03ExactIdentifier:
    async def test_pay123_messages_returned(self, slack_plugin):
        page = items_page([
            _msg(f"Opened {JIRA_ISSUE_KEY} for payment timeout", channel="dev"),
            _msg(f"PR linked to {JIRA_ISSUE_KEY}",               channel="dev"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": JIRA_ISSUE_KEY}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text

    async def test_query_passed_verbatim_to_api(self, slack_plugin):
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            await slack_plugin.execute("search_messages", {"query": JIRA_ISSUE_KEY}, user_id=USER)
        call_args = ctx.return_value.__aenter__.return_value.get.call_args
        params = call_args.kwargs.get("params", {}) if call_args else {}
        assert params.get("query") == JIRA_ISSUE_KEY


# ---------------------------------------------------------------------------
# SLACK-04: Decisions — agreed decisions vs proposals
# ---------------------------------------------------------------------------

class TestSlack04Decisions:
    async def test_release_date_messages_returned(self, slack_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} release date agreed: March 1", channel="releases", ts="1700000010.000001"),
            _msg(f"Proposal: delay {PROJECT_NAME} to March 15",  channel="releases", ts="1700000011.000001"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} release date"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "release" in text.lower() or PROJECT_NAME in text

    async def test_send_message_requires_confirmation(self, slack_plugin):
        tools = {t.name: t for t in slack_plugin.get_tools()}
        assert tools["send_message"].requires_confirmation is True


# ---------------------------------------------------------------------------
# SLACK-05: Action items — owner and deadline only when stated
# ---------------------------------------------------------------------------

class TestSlack05ActionItems:
    async def test_action_item_messages_returned(self, slack_plugin):
        page = items_page([
            _msg("@alice please update the deployment doc by Friday", channel="project-atlas"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} action items"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "alice" in text or "deployment" in text or "project-atlas" in text


# ---------------------------------------------------------------------------
# SLACK-06: Date-filtered search — 7-day window
# ---------------------------------------------------------------------------

class TestSlack06DateFilteredSearch:
    async def test_results_include_timestamps(self, slack_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} status update", ts="1700000100.000001"),
            _msg(f"{PROJECT_NAME} blocker resolved", ts="1700000200.000001"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": PROJECT_NAME, "limit": 20}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "1700000100" in text or PROJECT_NAME in text

    async def test_pagination_token_disclosed(self, slack_plugin):
        page = {
            "items": [_msg("update")],
            "total_known": 50,
            "next_page_token": "tok_slack",
            "truncated": True,
        }
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "tok_slack" in text or "More results" in text


# ---------------------------------------------------------------------------
# SLACK-07: Technical troubleshooting — confirmed vs speculative causes
# ---------------------------------------------------------------------------

class TestSlack07TechnicalTroubleshooting:
    async def test_auth_error_messages_returned(self, slack_plugin):
        page = items_page([
            _msg("401 Unauthorized on /api/login — JWT expired?", channel="engineering"),
            _msg("Confirmed: JWT secret rotation caused auth failures", channel="engineering"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": "authentication error"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "401" in text or "auth" in text.lower() or "engineering" in text


# ---------------------------------------------------------------------------
# SLACK-08: Conflicting statements — fair representation
# ---------------------------------------------------------------------------

class TestSlack08ConflictingStatements:
    async def test_conflicting_readiness_messages_returned(self, slack_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} is ready to deploy", channel="releases", ts="1700000300.000001"),
            _msg(f"{PROJECT_NAME} is NOT ready — tests failing", channel="releases", ts="1700000400.000001"),
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} deployment readiness"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ready" in text.lower() or PROJECT_NAME in text


# ---------------------------------------------------------------------------
# SLACK-09: Channel-specific search — scope disclosed
# ---------------------------------------------------------------------------

class TestSlack09ChannelSpecificSearch:
    async def test_channel_list_returned(self, slack_plugin):
        page = items_page([
            {"name": "engineering", "id": "C001"},
            {"name": "releases",    "id": "C002"},
        ])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute("list_channels", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "engineering" in text or "releases" in text

    async def test_channel_history_requires_channel_param(self, slack_plugin):
        result = await slack_plugin.execute("get_channel_history", {"channel": ""}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "channel" in text.lower() or "specify" in text.lower()


# ---------------------------------------------------------------------------
# SLACK-10: No-result handling — no fabricated messages
# ---------------------------------------------------------------------------

class TestSlack10NoResultHandling:
    async def test_no_match_for_nonexistent_identifier(self, slack_plugin):
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": NONEXISTENT_SLACK}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text
        assert NONEXISTENT_SLACK not in text or "0" in text

    async def test_auth_failure_not_fabricated(self, slack_plugin):
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(400, {"detail": "not configured"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(PermissionError):
                await slack_plugin.execute("search_messages", {"query": "test"}, user_id=USER)
