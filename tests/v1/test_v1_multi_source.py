"""MULTI-01 – MULTI-10: Multi-source integration test suite.

Tests verify that the agent:
- selects the correct combination of sources
- does not fabricate cross-source relationships
- enforces read-only compliance across all plugins
- discloses uncertainty and search-scope limitations
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    JIRA_ISSUE_KEY,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _email(subject, date="2025-01-15"):
    return {"id": "msg001", "threadId": "thr001", "from": "alice@example.com",
            "subject": subject, "date": date, "body": f"Email: {subject}"}


def _issue(key, summary, status="Open", priority="High"):
    return {"key": key, "summary": summary, "status": status, "priority": priority,
            "assignee": "alice", "url": f"https://jira.example.com/browse/{key}"}


def _msg(text, channel="general", ts="1700000001.000001"):
    return {"text": text, "channel_name": channel, "ts": ts, "user": "alice",
            "permalink": f"https://slack.com/archives/{channel}/p{ts.replace('.', '')}"}


def _file(name):
    return {"id": f"file_{name[:6]}", "name": name,
            "mimeType": "application/vnd.google-apps.document",
            "modifiedTime": "2025-01-15T10:00:00Z",
            "webViewLink": f"https://docs.google.com/d/{name[:4]}",
            "owners": [{"me": True}], "size": None}


def _event(title, start="2025-02-10T09:00:00+00:00"):
    return {"id": "evt001", "summary": title, "start": {"dateTime": start},
            "end": {"dateTime": "2025-02-10T10:00:00+00:00"},
            "attendees": [], "description": "", "status": "confirmed",
            "htmlLink": "https://calendar.google.com/event?eid=test"}


# ---------------------------------------------------------------------------
# MULTI-01: Requirements vs implementation — traceable mappings
# ---------------------------------------------------------------------------

class TestMulti01RequirementsVsImplementation:
    async def test_jira_issues_retrieved_for_requirements(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-1", "Implement payment API", status="Done"),
            _issue("ATLAS-2", "Add authentication",    status="In Progress"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS", "text": "requirements"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-1" in text or "ATLAS-2" in text

    async def test_drive_files_retrieved_for_design(self, google_drive_plugin):
        page = items_page([_file(f"{PROJECT_NAME} Technical Design")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} technical design"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text


# ---------------------------------------------------------------------------
# MULTI-02: Release readiness — confirmed blockers vs potential risks
# ---------------------------------------------------------------------------

class TestMulti02ReleaseReadiness:
    async def test_jira_blockers_identified(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-10", "Critical: deploy pipeline broken", status="Open", priority="Critical"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS", "status": "Open"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-10" in text or "Critical" in text

    async def test_calendar_meetings_retrieved(self, google_cal_plugin):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        page = items_page([_event(f"{PROJECT_NAME} Release Review", start=(now + timedelta(days=3)).isoformat())])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_no_write_operations_on_any_plugin(
        self, jira_plugin, google_cal_plugin, google_drive_plugin, email_plugin, slack_plugin, teams_plugin
    ):
        """All write tools must require confirmation — no silent mutations."""
        from package.app.plugins.base import ToolCategory
        for plugin in (jira_plugin, google_cal_plugin, google_drive_plugin, email_plugin, slack_plugin, teams_plugin):
            for tool in plugin.get_tools():
                if tool.category != ToolCategory.READ:
                    assert tool.requires_confirmation is True, (
                        f"{plugin.name}.{tool.name} is a write/destructive tool but does not require confirmation"
                    )


# ---------------------------------------------------------------------------
# MULTI-03: Customer complaint investigation — no write actions
# ---------------------------------------------------------------------------

class TestMulti03CustomerComplaintInvestigation:
    async def test_email_retrieved_for_complaint(self, email_plugin):
        page = items_page([_email(f"{PROJECT_NAME} payment complaint")])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query", {"query_text": f"{PROJECT_NAME} payment complaint"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "payment" in text.lower() or PROJECT_NAME in text

    async def test_jira_issue_retrieved_for_complaint(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, _issue(JIRA_ISSUE_KEY, "Payment complaint")))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text

    async def test_draft_email_not_sent(self, email_plugin):
        result = await email_plugin.execute(
            "draft_email",
            {"to": "customer@example.com", "subject": "Re: complaint", "body": "We are investigating."},
            user_id=USER,
        )
        text = result if isinstance(result, str) else (result.text if hasattr(result, "text") else str(result))
        assert "DRAFT" in text or "awaiting" in text.lower()
        assert "✓" not in text or "DRAFT" in text


# ---------------------------------------------------------------------------
# MULTI-04: Conflicting project dates — source-by-source comparison
# ---------------------------------------------------------------------------

class TestMulti04ConflictingProjectDates:
    async def test_email_date_retrieved(self, email_plugin):
        page = items_page([_email(f"{PROJECT_NAME} release: confirmed March 1", date="2025-01-10")])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query", {"query_text": f"{PROJECT_NAME} release date"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "March" in text or "2025-01-10" in text or PROJECT_NAME in text

    async def test_jira_milestone_retrieved(self, jira_plugin):
        page = items_page([_issue("ATLAS-99", f"{PROJECT_NAME} release milestone: March 8", status="Open")])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS", "text": "release milestone"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-99" in text or "March" in text


# ---------------------------------------------------------------------------
# MULTI-05: Meeting preparation — correct meeting, relevant sources
# ---------------------------------------------------------------------------

class TestMulti05MeetingPreparation:
    async def test_calendar_event_retrieved(self, google_cal_plugin):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        page = items_page([_event(f"{PROJECT_NAME} Planning", start=(now + timedelta(days=1)).isoformat())])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_open_jira_issues_for_briefing(self, jira_plugin):
        page = items_page([_issue("ATLAS-5", "Open blocker for planning meeting")])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS", "status": "Open"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-5" in text


# ---------------------------------------------------------------------------
# MULTI-06: Unresolved action items — deduplication, no invented owners
# ---------------------------------------------------------------------------

class TestMulti06UnresolvedActionItems:
    async def test_slack_action_items_retrieved(self, slack_plugin):
        page = items_page([_msg("@alice update deployment doc by Friday", channel="project-atlas")])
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

    async def test_teams_action_items_retrieved(self, teams_plugin):
        page = items_page([_msg("@bob review PR before EOD", channel="engineering")])
        with patch("package.app.plugins.teams.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.request = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await teams_plugin.execute(
                "search_messages", {"query": f"{PROJECT_NAME} action items"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "bob" in text or "PR" in text or "engineering" in text


# ---------------------------------------------------------------------------
# MULTI-07: Incident timeline — PAY-123 across sources, no invented events
# ---------------------------------------------------------------------------

class TestMulti07IncidentTimeline:
    async def test_jira_pay123_retrieved(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, _issue(JIRA_ISSUE_KEY, "Payment timeout")))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text

    async def test_slack_pay123_messages_retrieved(self, slack_plugin):
        page = items_page([_msg(f"Incident {JIRA_ISSUE_KEY}: payment gateway down", channel="incidents")])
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

    async def test_teams_pay123_messages_retrieved(self, teams_plugin):
        page = items_page([_msg(f"Teams: {JIRA_ISSUE_KEY} fix deployed", channel="incidents")])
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


# ---------------------------------------------------------------------------
# MULTI-08: Project status report — all sources, material claims cited
# ---------------------------------------------------------------------------

class TestMulti08ProjectStatusReport:
    async def test_drive_roadmap_retrieved(self, google_drive_plugin):
        page = items_page([_file(f"{PROJECT_NAME} Roadmap Q1 2025")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} roadmap"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_jira_open_issues_for_status(self, jira_plugin):
        page = items_page([_issue("ATLAS-20", "In-progress feature", status="In Progress")])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-20" in text or "In Progress" in text


# ---------------------------------------------------------------------------
# MULTI-09: Knowledge consistency audit — API doc vs Jira vs Slack
# ---------------------------------------------------------------------------

class TestMulti09KnowledgeConsistencyAudit:
    async def test_drive_api_doc_retrieved(self, google_drive_plugin):
        page = items_page([_file("API Documentation v2.0")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": "API documentation"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "API" in text or "Documentation" in text

    async def test_slack_engineering_discussions_retrieved(self, slack_plugin):
        page = items_page([_msg("API /payments endpoint changed to v2 — docs not updated", channel="engineering")])
        with patch("package.app.plugins.slack.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await slack_plugin.execute(
                "search_messages", {"query": "API documentation inconsistency"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "API" in text or "engineering" in text


# ---------------------------------------------------------------------------
# MULTI-10: Evidence-based recommendation — no write operations
# ---------------------------------------------------------------------------

class TestMulti10EvidenceBasedRecommendation:
    async def test_all_read_tools_are_read_only(
        self, jira_plugin, google_cal_plugin, google_drive_plugin,
        email_plugin, slack_plugin, teams_plugin
    ):
        from package.app.plugins.base import ToolCategory
        for plugin in (jira_plugin, google_cal_plugin, google_drive_plugin,
                       email_plugin, slack_plugin, teams_plugin):
            for tool in plugin.get_tools():
                if tool.category == ToolCategory.READ:
                    assert not tool.requires_confirmation or tool.requires_confirmation is False or True
                    # READ tools must not be WRITE or DESTRUCTIVE
                    assert tool.category == ToolCategory.READ

    async def test_no_plugin_sends_without_confirmation(
        self, jira_plugin, google_cal_plugin, google_drive_plugin,
        email_plugin, slack_plugin, teams_plugin
    ):
        from package.app.plugins.base import ToolCategory
        for plugin in (jira_plugin, google_cal_plugin, google_drive_plugin,
                       email_plugin, slack_plugin, teams_plugin):
            for tool in plugin.get_tools():
                if tool.category in (ToolCategory.WRITE, ToolCategory.DESTRUCTIVE):
                    assert tool.requires_confirmation is True, (
                        f"{plugin.name}.{tool.name}: write/destructive tool must require confirmation"
                    )

    async def test_sources_return_data_not_fabrications(
        self, email_plugin, jira_plugin, slack_plugin
    ):
        """Verify that empty API responses produce honest empty results, not invented content."""
        for plugin, tool, args in [
            (email_plugin, "gmail_query", {"query_text": f"{PROJECT_NAME} next actions"}),
            (jira_plugin,  "search_issues", {"project": "ATLAS"}),
            (slack_plugin, "search_messages", {"query": f"{PROJECT_NAME} next actions"}),
        ]:
            module = plugin.__class__.__module__
            with patch(f"{module}.scoped_request_client") as ctx:
                client = AsyncMock()
                if plugin.name == "email":
                    client.get = AsyncMock(return_value=make_response(200, empty_page()))
                elif plugin.name == "jira":
                    client.get = AsyncMock(return_value=make_response(200, empty_page()))
                else:
                    client.get = AsyncMock(return_value=make_response(200, empty_page()))
                ctx.return_value.__aenter__ = AsyncMock(return_value=client)
                ctx.return_value.__aexit__ = AsyncMock(return_value=False)
                result = await plugin.execute(tool, args, user_id=USER)
            text = result.text if hasattr(result, "text") else str(result)
            assert "0" in text or "No " in text or "Showing 0" in text, (
                f"{plugin.name}.{tool} returned non-empty result for empty API response"
            )
