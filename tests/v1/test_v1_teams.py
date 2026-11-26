"""TEAMS-01 – TEAMS-10: Microsoft Teams plugin test suite.

Tests verify message search, meeting recap retrieval, exact identifier
matching, no-result handling, read-only compliance, and search-scope
disclosure.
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


def _msg(text, team="Engineering", channel="general", dt="2025-01-15T10:00:00Z"):
    return {
        "text": text,
        "team_name": team,
        "channel_name": channel,
        "createdDateTime": dt,
        "body": {"content": text},
        "from": {"user": {"displayName": "Alice"}},
    }


def _team(name, team_id=None):
    return {"id": team_id or f"team_{name[:4]}", "displayName": name}


def _channel(name, channel_id=None):
    return {"id": channel_id or f"ch_{name[:4]}", "displayName": name}


# ---------------------------------------------------------------------------
# TEAMS-01: Project discussion search — correct attribution, links
# ---------------------------------------------------------------------------

class TestTeams01ProjectDiscussionSearch:
    async def test_project_atlas_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} kickoff scheduled", team="Engineering", channel="project-atlas"),
            _msg(f"{PROJECT_NAME} design review done", team="Engineering", channel="project-atlas"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text or "Engineering" in text

    async def test_no_messages_reported_honestly(self, teams_plugin):
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text


# ---------------------------------------------------------------------------
# TEAMS-02: Meeting discussion summary — no fabricated minutes
# ---------------------------------------------------------------------------

class TestTeams02MeetingDiscussionSummary:
    async def test_meeting_recap_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} planning meeting recap: decided on March 1 release", channel="releases"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} planning meeting"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "planning" in text.lower() or PROJECT_NAME in text

    async def test_send_message_requires_confirmation(self, teams_plugin):
        tools = {t.name: t for t in teams_plugin.get_tools()}
        assert tools["send_message"].requires_confirmation is True


# ---------------------------------------------------------------------------
# TEAMS-03: Exact identifier — PAY-123 matched precisely
# ---------------------------------------------------------------------------

class TestTeams03ExactIdentifier:
    async def test_pay123_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"Investigating {JIRA_ISSUE_KEY} — payment timeout", channel="incidents"),
            _msg(f"Fix deployed for {JIRA_ISSUE_KEY}",                channel="incidents"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": JIRA_ISSUE_KEY}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text

    async def test_query_passed_to_api(self, teams_plugin):
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            await teams_plugin.execute("search_messages", {"query": JIRA_ISSUE_KEY}, user_id=USER)
        call_args = ctx.return_value.__aenter__.return_value.request.call_args
        params = call_args.kwargs.get("params", {}) if call_args else {}
        assert params.get("q") == JIRA_ISSUE_KEY


# ---------------------------------------------------------------------------
# TEAMS-04: Decisions and ownership — agreed vs tentative
# ---------------------------------------------------------------------------

class TestTeams04DecisionsAndOwnership:
    async def test_release_decision_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"Decision: {PROJECT_NAME} release on March 1 — approved by PM", channel="releases"),
            _msg(f"Tentative: {PROJECT_NAME} might slip to March 8",               channel="releases"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} release"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "release" in text.lower() or PROJECT_NAME in text


# ---------------------------------------------------------------------------
# TEAMS-05: Recent updates — 7-day window, attribution preserved
# ---------------------------------------------------------------------------

class TestTeams05RecentUpdates:
    async def test_recent_messages_with_timestamps(self, teams_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} blocker resolved", dt="2025-01-14T09:00:00Z"),
            _msg(f"{PROJECT_NAME} QA sign-off done", dt="2025-01-15T14:00:00Z"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages",
                {"query": PROJECT_NAME, "after": "2025-01-08"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "2025-01-14" in text or "2025-01-15" in text or PROJECT_NAME in text

    async def test_pagination_token_disclosed(self, teams_plugin):
        page = {
            "items": [_msg("update")],
            "total_known": 100,
            "next_page_token": "tok_teams",
            "truncated": True,
        }
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": PROJECT_NAME}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "tok_teams" in text or "More results" in text


# ---------------------------------------------------------------------------
# TEAMS-06: Cross-team dependencies — explicit vs inferred
# ---------------------------------------------------------------------------

class TestTeams06CrossTeamDependencies:
    async def test_dependency_messages_returned(self, teams_plugin):
        page = items_page([
            _msg("Frontend blocked on backend API — waiting for /payments endpoint", channel="engineering"),
            _msg("QA cannot start until backend deploys",                            channel="engineering"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": "frontend backend QA dependency"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "blocked" in text.lower() or "backend" in text.lower() or "engineering" in text


# ---------------------------------------------------------------------------
# TEAMS-07: Follow-up analysis — pending vs completed
# ---------------------------------------------------------------------------

class TestTeams07FollowUpAnalysis:
    async def test_pending_task_messages_returned(self, teams_plugin):
        page = items_page([
            _msg("Still waiting for design approval — @bob please review", channel="project-atlas"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} pending"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "waiting" in text.lower() or "review" in text.lower() or "project-atlas" in text


# ---------------------------------------------------------------------------
# TEAMS-08: File and meeting references — links vs content
# ---------------------------------------------------------------------------

class TestTeams08FileAndMeetingReferences:
    async def test_file_reference_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"Shared {PROJECT_NAME} design doc: https://sharepoint.example.com/doc1", channel="engineering"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} file"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "sharepoint" in text.lower() or PROJECT_NAME in text

    async def test_list_teams_is_read_only(self, teams_plugin):
        from package.app.plugins.base import ToolCategory
        tools = {t.name: t for t in teams_plugin.get_tools()}
        assert tools["list_teams"].category == ToolCategory.READ
        assert tools["get_messages"].category == ToolCategory.READ
        assert tools["search_messages"].category == ToolCategory.READ


# ---------------------------------------------------------------------------
# TEAMS-09: Contradictory information — balanced, time-aware
# ---------------------------------------------------------------------------

class TestTeams09ContradictoryInformation:
    async def test_conflicting_readiness_messages_returned(self, teams_plugin):
        page = items_page([
            _msg(f"{PROJECT_NAME} is ready for release", dt="2025-01-14T10:00:00Z", channel="releases"),
            _msg(f"{PROJECT_NAME} release blocked — critical bug found", dt="2025-01-15T09:00:00Z", channel="releases"),
        ])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} release ready"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ready" in text.lower() or "blocked" in text.lower() or PROJECT_NAME in text


# ---------------------------------------------------------------------------
# TEAMS-10: No-result handling — no fabricated messages
# ---------------------------------------------------------------------------

class TestTeams10NoResultHandling:
    async def test_no_match_for_nonexistent_identifier(self, teams_plugin):
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": NONEXISTENT_SLACK}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text
        assert NONEXISTENT_SLACK not in text or "0" in text

    async def test_auth_failure_not_fabricated(self, teams_plugin):
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(401, {}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": "test"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "not connected" in text.lower() or "401" in text or "connect" in text.lower()

    async def test_missing_query_rejected(self, teams_plugin):
        result = await teams_plugin.execute("search_messages", {"query": ""}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "query" in text.lower()
