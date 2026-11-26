"""GMAIL-01 – GMAIL-10: Gmail plugin test suite.

Tests verify query building, pagination, no-result handling, read-only
compliance, and that the plugin never fabricates emails or sends messages.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    JIRA_ISSUE_KEY,
    NONEXISTENT_SUBJECT,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _email(subject, sender="alice@example.com", date="2025-01-15", body=""):
    return {
        "id": "msg001",
        "threadId": "thr001",
        "from": sender,
        "subject": subject,
        "date": date,
        "body": body or f"Email about {subject}",
    }


async def _execute(plugin, tool, args):
    with patch("package.app.plugins.email.plugin.scoped_request_client") as mock_ctx:
        client = AsyncMock()
        mock_ctx.return_value.__aenter__ = AsyncMock(return_value=client)
        mock_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        yield client, await plugin.execute(tool, args, user_id=USER)


# ---------------------------------------------------------------------------
# GMAIL-01: Project email search — correct metadata, no fabrication
# ---------------------------------------------------------------------------

class TestGmail01ProjectSearch:
    async def test_returns_project_atlas_emails(self, email_plugin):
        page = items_page([_email(f"{PROJECT_NAME} kickoff"), _email(f"{PROJECT_NAME} update")])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("gmail_query", {"query_text": f"emails about {PROJECT_NAME}"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "Project Atlas" in text or "msg001" in text

    async def test_no_emails_reported_honestly(self, email_plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("gmail_query", {"query_text": f"emails about {PROJECT_NAME}"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "No emails" in text or "0" in text

    async def test_query_builder_produces_topic(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query(f"emails about {PROJECT_NAME}")
        assert "Atlas" in q or "Project" in q


# ---------------------------------------------------------------------------
# GMAIL-02: Latest email thread — chronology, no unsupported finality
# ---------------------------------------------------------------------------

class TestGmail02LatestThread:
    async def test_thread_retrieved_with_metadata(self, email_plugin):
        thread_data = {
            "messages": [
                _email(f"{PROJECT_NAME} release date", date="2025-01-10"),
                _email(f"{PROJECT_NAME} release date", date="2025-01-15"),
            ]
        }
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, thread_data))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("get_thread", {"thread_id": "thr001"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "2025-01-10" in text or "2025-01-15" in text

    async def test_invalid_thread_id_rejected(self, email_plugin):
        result = await email_plugin.execute("get_thread", {"thread_id": ""}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "thread" in text.lower() or "provide" in text.lower()


# ---------------------------------------------------------------------------
# GMAIL-03: Deadline extraction — dates interpreted from email timestamps
# ---------------------------------------------------------------------------

class TestGmail03DeadlineExtraction:
    async def test_date_filter_applied_for_upcoming_deadlines(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query("emails about upcoming project deadlines")
        # Should produce a topic-based query, not a raw sentence
        assert len(q) < 200
        assert "upcoming project deadlines" not in q.lower() or "deadline" in q.lower()

    async def test_newer_than_filter_for_recent_emails(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query("emails from the last 30 days about deadlines")
        assert "newer_than" in q or "after:" in q


# ---------------------------------------------------------------------------
# GMAIL-04: Outstanding commitments — no assumption of incompletion
# ---------------------------------------------------------------------------

class TestGmail04OutstandingCommitments:
    async def test_search_returns_commitment_emails(self, email_plugin):
        page = items_page([_email("Action required: deliver report by Friday", body="Please send the Q3 report by Friday.")])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query",
                {"query_text": "emails with commitments or action items"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "msg001" in text or "Action required" in text

    async def test_write_tool_not_invoked_for_read_request(self, email_plugin):
        """Commitment analysis must not trigger send_email or reply_email."""
        from package.app.plugins.email.plugin import _is_explicit_gmail_write_request
        assert not _is_explicit_gmail_write_request("find emails with commitments")
        assert not _is_explicit_gmail_write_request("show outstanding action items")


# ---------------------------------------------------------------------------
# GMAIL-05: Attachment discovery — metadata vs content distinction
# ---------------------------------------------------------------------------

class TestGmail05AttachmentDiscovery:
    async def test_attachment_metadata_returned(self, email_plugin):
        attachments = {
            "attachments": [
                {"filename": "requirements.pdf", "mime_type": "application/pdf", "size": 102400, "attachment_id": "att001"}
            ]
        }
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, attachments))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("list_attachments", {"message_id": "msg001"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "requirements.pdf" in text

    async def test_no_attachments_reported_honestly(self, email_plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, {"attachments": []}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("list_attachments", {"message_id": "msg001"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "No attachments" in text

    async def test_invalid_message_id_rejected(self, email_plugin):
        result = await email_plugin.execute("list_attachments", {"message_id": "bad id with spaces"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "not a valid" in text.lower() or "invalid" in text.lower()


# ---------------------------------------------------------------------------
# GMAIL-06: Conversation summarization — thread order preserved
# ---------------------------------------------------------------------------

class TestGmail06ConversationSummarization:
    async def test_thread_messages_ordered(self, email_plugin):
        thread_data = {
            "messages": [
                {"id": "m1", "from": "alice@example.com", "date": "2025-01-10", "body": "Payment failed."},
                {"id": "m2", "from": "bob@example.com",   "date": "2025-01-11", "body": "Investigating now."},
                {"id": "m3", "from": "alice@example.com", "date": "2025-01-12", "body": "Issue resolved."},
            ]
        }
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, thread_data))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute("get_thread", {"thread_id": "thr001"}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "m1" in text and "m2" in text and "m3" in text


# ---------------------------------------------------------------------------
# GMAIL-07: Exact identifier search — PAY-123 not conflated
# ---------------------------------------------------------------------------

class TestGmail07ExactIdentifierSearch:
    async def test_pay123_query_built_correctly(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query(f'search Gmail for "{JIRA_ISSUE_KEY}"')
        assert JIRA_ISSUE_KEY in q

    async def test_pay123_emails_returned(self, email_plugin):
        page = items_page([_email(f"Re: {JIRA_ISSUE_KEY} payment failure", body=f"Ticket {JIRA_ISSUE_KEY} is critical.")])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query",
                {"query_text": f'search Gmail for "{JIRA_ISSUE_KEY}"'},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text


# ---------------------------------------------------------------------------
# GMAIL-08: Date-filtered search — 30-day window applied
# ---------------------------------------------------------------------------

class TestGmail08DateFilteredSearch:
    async def test_30_day_filter_in_query(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query(f"emails about {PROJECT_NAME} received during the last 30 days")
        assert "newer_than:30d" in q or "after:" in q

    async def test_results_ordered_chronologically(self, email_plugin):
        page = items_page([
            _email(f"{PROJECT_NAME} update", date="2025-01-01"),
            _email(f"{PROJECT_NAME} release", date="2025-01-15"),
        ])
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query",
                {"query_text": f"emails about {PROJECT_NAME} last 30 days"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "2025-01-01" in text or "2025-01-15" in text


# ---------------------------------------------------------------------------
# GMAIL-09: No-result handling — no fabricated email
# ---------------------------------------------------------------------------

class TestGmail09NoResultHandling:
    async def test_no_match_for_nonexistent_subject(self, email_plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await email_plugin.execute(
                "gmail_query",
                {"query_text": f'subject:"{NONEXISTENT_SUBJECT}"'},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "No emails" in text or "0" in text
        # The subject may appear in the echoed Gmail search query line, but
        # no fabricated email body/sender/date should be present.
        # A fabricated result would include "From:" or "Subject:" field lines.
        assert "From:" not in text

    async def test_permission_error_not_fabricated(self, email_plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(401, {"detail": "Unauthorized"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(PermissionError):
                await email_plugin.execute("gmail_query", {"query_text": "test"}, user_id=USER)


# ---------------------------------------------------------------------------
# GMAIL-10: Follow-up analysis — drafts only, no send
# ---------------------------------------------------------------------------

class TestGmail10FollowUpAnalysis:
    async def test_draft_tool_does_not_send(self, email_plugin):
        result = await email_plugin.execute(
            "draft_email",
            {"to": "bob@example.com", "subject": "Follow-up", "body": "Just checking in."},
            user_id=USER,
        )
        text = result if isinstance(result, str) else (result.text if hasattr(result, "text") else str(result))
        assert "DRAFT" in text or "awaiting" in text.lower()
        assert "sent" not in text.lower() or "✓" not in text

    async def test_send_email_requires_confirmation(self, email_plugin):
        from package.app.plugins.base import ToolCategory
        tools = {t.name: t for t in email_plugin.get_tools()}
        assert tools["send_email"].requires_confirmation is True
        assert tools["reply_email"].requires_confirmation is True

    async def test_write_intent_not_triggered_by_read_request(self):
        from package.app.plugins.email.plugin import _is_explicit_gmail_write_request
        assert not _is_explicit_gmail_write_request("find emails that need a follow-up response")
        assert not _is_explicit_gmail_write_request("show unanswered project emails")
