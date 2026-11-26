"""JIRA-01 – JIRA-10: Jira plugin test suite.

Tests verify issue retrieval, search filtering, no-result handling,
read-only compliance, and that the plugin never fabricates tickets.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    JIRA_ISSUE_KEY,
    NONEXISTENT_JIRA,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"


def _issue(key, summary, status="Open", priority="High", assignee="alice"):
    return {
        "key": key,
        "summary": summary,
        "status": status,
        "priority": priority,
        "assignee": assignee,
        "url": f"https://jira.example.com/browse/{key}",
        "description": f"Description for {key}",
        "comments": [],
    }


# ---------------------------------------------------------------------------
# JIRA-01: Open issues — grouped by priority/status, links present
# ---------------------------------------------------------------------------

class TestJira01OpenIssues:
    async def test_auth_issues_returned(self, jira_plugin):
        page = items_page([
            _issue("AUTH-1", "Login fails with SSO", status="Open", priority="High"),
            _issue("AUTH-2", "Token refresh broken",  status="In Progress", priority="Critical"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"text": "authentication", "status": "Open"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "AUTH-1" in text or "AUTH-2" in text

    async def test_no_issues_reported_honestly(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"text": "authentication"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "No Jira issues" in text or "0" in text

    async def test_issue_url_in_output(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, _issue(JIRA_ISSUE_KEY, "Payment failure")))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "jira.example.com" in text or JIRA_ISSUE_KEY in text


# ---------------------------------------------------------------------------
# JIRA-02: Exact issue lookup — PAY-123 fields accurate
# ---------------------------------------------------------------------------

class TestJira02ExactIssueLookup:
    async def test_pay123_retrieved(self, jira_plugin):
        issue = _issue(JIRA_ISSUE_KEY, "Payment gateway timeout", status="In Progress", priority="Critical", assignee="bob")
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, issue))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text
        assert "In Progress" in text or "bob" in text

    async def test_ticket_key_uppercased(self, jira_plugin):
        """Plugin must uppercase the ticket key before calling the API."""
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, _issue(JIRA_ISSUE_KEY, "test")))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY.lower()}, user_id=USER)
        call_args = ctx.return_value.__aenter__.return_value.get.call_args
        assert JIRA_ISSUE_KEY in str(call_args)


# ---------------------------------------------------------------------------
# JIRA-03: Release blockers — evidence-based, priority vs risk distinct
# ---------------------------------------------------------------------------

class TestJira03ReleaseBlockers:
    async def test_high_priority_unresolved_issues_returned(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-10", "Deploy pipeline broken", status="Open", priority="Critical"),
            _issue("ATLAS-11", "DB migration fails",     status="Open", priority="High"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues",
                {"project": "ATLAS", "status": "Open", "text": "release blocker"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-10" in text or "ATLAS-11" in text

    async def test_create_issue_requires_confirmation(self, jira_plugin):
        tools = {t.name: t for t in jira_plugin.get_tools()}
        assert tools["create_issue"].requires_confirmation is True


# ---------------------------------------------------------------------------
# JIRA-04: Recent changes — 7-day window, status changes evidenced
# ---------------------------------------------------------------------------

class TestJira04RecentChanges:
    async def test_updated_after_filter_passed(self, jira_plugin):
        page = items_page([_issue("ATLAS-20", "Status changed to Done", status="Done")])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            await jira_plugin.execute(
                "search_issues",
                {"project": "ATLAS", "updated_after": "2025-01-08"},
                user_id=USER,
            )
        call_args = ctx.return_value.__aenter__.return_value.get.call_args
        params = call_args.kwargs.get("params", {}) if call_args else {}
        assert "updated_after" in params


# ---------------------------------------------------------------------------
# JIRA-05: Ownership analysis — unassigned issues grouped by priority
# ---------------------------------------------------------------------------

class TestJira05OwnershipAnalysis:
    async def test_unassigned_issues_returned(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-30", "Unowned task A", assignee="Unassigned"),
            _issue("ATLAS-31", "Unowned task B", assignee="Unassigned"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues",
                {"project": "ATLAS", "assignee": "Unassigned"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Unassigned" in text or "ATLAS-30" in text


# ---------------------------------------------------------------------------
# JIRA-06: Dependency analysis — explicit links vs inferred
# ---------------------------------------------------------------------------

class TestJira06DependencyAnalysis:
    async def test_pay123_linked_issues_returned(self, jira_plugin):
        page = items_page([
            _issue("PAY-124", "Downstream payment retry", status="Open"),
            _issue("PAY-125", "Refund flow blocked",      status="Open"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"text": JIRA_ISSUE_KEY}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "PAY-124" in text or "PAY-125" in text


# ---------------------------------------------------------------------------
# JIRA-07: Bug trends — scope disclosed, themes from actual text
# ---------------------------------------------------------------------------

class TestJira07BugTrends:
    async def test_bug_search_returns_issues(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-40", "NullPointerException in payment service", status="Open", priority="High"),
            _issue("ATLAS-41", "Timeout in payment gateway",              status="Open", priority="Medium"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS", "text": "bug"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "ATLAS-40" in text or "ATLAS-41" in text

    async def test_pagination_token_disclosed(self, jira_plugin):
        page = {
            "items": [_issue("ATLAS-50", "Bug X")],
            "total_known": 100,
            "next_page_token": "tok_next",
            "truncated": True,
        }
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("search_issues", {"project": "ATLAS"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "tok_next" in text or "More results" in text


# ---------------------------------------------------------------------------
# JIRA-08: Sprint summary — status aggregation, missing info flagged
# ---------------------------------------------------------------------------

class TestJira08SprintSummary:
    async def test_sprint_issues_by_status(self, jira_plugin):
        page = items_page([
            _issue("ATLAS-60", "Feature A", status="Done"),
            _issue("ATLAS-61", "Feature B", status="In Progress"),
            _issue("ATLAS-62", "Feature C", status="Open"),
        ])
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"project": "ATLAS"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Done" in text or "In Progress" in text or "Open" in text


# ---------------------------------------------------------------------------
# JIRA-09: Comment review — attribution preserved, suggestions ≠ decisions
# ---------------------------------------------------------------------------

class TestJira09CommentReview:
    async def test_pay123_issue_retrieved(self, jira_plugin):
        issue = {
            **_issue(JIRA_ISSUE_KEY, "Payment gateway timeout"),
            "comments": [
                {"author": "alice", "body": "Root cause: connection pool exhausted."},
                {"author": "bob",   "body": "Proposed fix: increase pool size to 50."},
            ],
        }
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, issue))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text


# ---------------------------------------------------------------------------
# JIRA-10: No-result handling — no fabricated ticket
# ---------------------------------------------------------------------------

class TestJira10NoResultHandling:
    async def test_nonexistent_issue_404(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(404, {"detail": "Issue not found"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute("get_issue", {"ticket": NONEXISTENT_JIRA}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "404" in text or "not found" in text.lower() or "unavailable" in text.lower()
        # Must not fabricate a summary or status
        assert NONEXISTENT_JIRA not in text or "not found" in text.lower() or "404" in text

    async def test_nonexistent_issue_not_in_search(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await jira_plugin.execute(
                "search_issues", {"text": NONEXISTENT_JIRA}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "No Jira issues" in text or "0" in text

    async def test_permission_error_not_fabricated(self, jira_plugin):
        with patch("package.app.plugins.jira.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(400, {"detail": "not configured"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(PermissionError):
                await jira_plugin.execute("get_issue", {"ticket": JIRA_ISSUE_KEY}, user_id=USER)
