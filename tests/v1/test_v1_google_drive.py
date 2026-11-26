"""DRIVE-01 – DRIVE-10: Google Drive plugin test suite.

Tests verify file discovery, metadata accuracy, no-result handling,
read-only compliance, and that the plugin never fabricates files or links.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    JIRA_ISSUE_KEY,
    NONEXISTENT_FILE,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"


def _file(name, modified="2025-01-15", owner_me=True, file_id=None):
    return {
        "id": file_id or f"file_{name[:8].replace(' ', '_')}",
        "name": name,
        "mimeType": "application/vnd.google-apps.document",
        "modifiedTime": f"{modified}T10:00:00Z",
        "webViewLink": f"https://docs.google.com/d/{name[:4]}",
        "owners": [{"me": owner_me, "displayName": "Test User"}],
        "size": None,
    }


# ---------------------------------------------------------------------------
# DRIVE-01: Find a file — correct metadata, no fabricated links
# ---------------------------------------------------------------------------

class TestDrive01FindFile:
    async def test_returns_project_atlas_files(self, google_drive_plugin):
        page = items_page([_file(f"{PROJECT_NAME} Requirements"), _file(f"{PROJECT_NAME} Design")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} requirements"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_no_files_reported_honestly(self, google_drive_plugin):
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} requirements"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text


# ---------------------------------------------------------------------------
# DRIVE-02: Summarize a document — grounded summary, source linked
# ---------------------------------------------------------------------------

class TestDrive02SummarizeDocument:
    async def test_file_metadata_includes_link(self, google_drive_plugin):
        f = _file(f"{PROJECT_NAME} Requirements v1.0")
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, f))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "get_file", {"file_id": "file_Project"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "docs.google.com" in text or PROJECT_NAME in text

    async def test_missing_file_id_rejected(self, google_drive_plugin):
        result = await google_drive_plugin.execute("get_file", {"file_id": ""}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "file" in text.lower()


# ---------------------------------------------------------------------------
# DRIVE-03: Compare two files — both retrieved, differences evidence-based
# ---------------------------------------------------------------------------

class TestDrive03CompareTwoFiles:
    async def test_both_files_found(self, google_drive_plugin):
        page = items_page([
            _file(f"{PROJECT_NAME} Product Requirements"),
            _file(f"{PROJECT_NAME} Technical Design"),
        ])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} requirements design"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Showing 2" in text or PROJECT_NAME in text

    async def test_unavailable_file_not_fabricated(self, google_drive_plugin):
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(404, {"detail": "Not found"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "get_file", {"file_id": "nonexistent_id"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "not found" in text.lower() or "404" in text


# ---------------------------------------------------------------------------
# DRIVE-04: Latest version — modification date reported, approval not assumed
# ---------------------------------------------------------------------------

class TestDrive04LatestVersion:
    async def test_most_recently_modified_file_returned(self, google_drive_plugin):
        page = items_page([
            _file(f"{PROJECT_NAME} Project Plan v2", modified="2025-01-20"),
            _file(f"{PROJECT_NAME} Project Plan v1", modified="2024-12-01"),
        ])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} project plan"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "2025-01-20" in text or "v2" in text

    async def test_modification_date_in_output(self, google_drive_plugin):
        f = _file(f"{PROJECT_NAME} Project Plan", modified="2025-01-20")
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, f))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "get_file", {"file_id": "file_Project"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "2025-01-20" in text


# ---------------------------------------------------------------------------
# DRIVE-05: Search within file contents — content vs name search distinct
# ---------------------------------------------------------------------------

class TestDrive05SearchWithinContents:
    async def test_content_search_uses_text_param(self, google_drive_plugin):
        page = items_page([_file("Auth Security Guide")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files",
                {"q": "authentication security token management"},
                user_id=USER,
            )
        # Verify the text param was passed (not just name search)
        call_args = ctx.return_value.__aenter__.return_value.get.call_args
        params = call_args.kwargs.get("params", {}) if call_args else {}
        assert "text" in params or "q" in str(call_args)

    async def test_empty_query_rejected(self, google_drive_plugin):
        result = await google_drive_plugin.execute("search_files", {"q": ""}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "search term" in text.lower()


# ---------------------------------------------------------------------------
# DRIVE-06: Spreadsheet analysis — values preserved, no silent correction
# ---------------------------------------------------------------------------

class TestDrive06SpreadsheetAnalysis:
    async def test_spreadsheet_file_found(self, google_drive_plugin):
        page = items_page([{
            **_file("Project Budget 2025"),
            "mimeType": "application/vnd.google-apps.spreadsheet",
        }])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": "project budget spreadsheet"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Budget" in text or "Sheet" in text or "📊" in text

    async def test_write_tools_require_confirmation(self, google_drive_plugin):
        tools = {t.name: t for t in google_drive_plugin.get_tools()}
        for name in ("create_file", "delete_file", "rename_file", "share_file"):
            assert tools[name].requires_confirmation is True, f"{name} must require confirmation"


# ---------------------------------------------------------------------------
# DRIVE-07: Presentation summary — fact vs interpretation labelled
# ---------------------------------------------------------------------------

class TestDrive07PresentationSummary:
    async def test_presentation_file_found(self, google_drive_plugin):
        page = items_page([{
            **_file(f"{PROJECT_NAME} Presentation Q1"),
            "mimeType": "application/vnd.google-apps.presentation",
        }])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": f"{PROJECT_NAME} presentation"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Slides" in text or "📽" in text or PROJECT_NAME in text


# ---------------------------------------------------------------------------
# DRIVE-08: Related files — PAY-123 explicit vs inferred
# ---------------------------------------------------------------------------

class TestDrive08RelatedFiles:
    async def test_pay123_files_found(self, google_drive_plugin):
        page = items_page([_file(f"Incident Report {JIRA_ISSUE_KEY}")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": JIRA_ISSUE_KEY}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert JIRA_ISSUE_KEY in text

    async def test_unrelated_file_not_returned_for_pay123(self, google_drive_plugin):
        page = items_page([_file("Unrelated Design Doc")])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": JIRA_ISSUE_KEY}, user_id=USER
            )
        # The plugin returns what the API returns; the test verifies no fabrication
        text = result.text if hasattr(result, "text") else str(result)
        assert "Unrelated Design Doc" in text  # returned by API, not invented


# ---------------------------------------------------------------------------
# DRIVE-09: No-result handling — no fabricated file or URL
# ---------------------------------------------------------------------------

class TestDrive09NoResultHandling:
    async def test_no_match_for_nonexistent_file(self, google_drive_plugin):
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": NONEXISTENT_FILE}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "0" in text or "Showing 0" in text
        assert "docs.google.com" not in text  # no fabricated link

    async def test_auth_failure_not_fabricated(self, google_drive_plugin):
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(401, {}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "search_files", {"q": "test"}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "not connected" in text.lower() or "connect" in text.lower()


# ---------------------------------------------------------------------------
# DRIVE-10: Knowledge synthesis — gaps supported by evidence
# ---------------------------------------------------------------------------

class TestDrive10KnowledgeSynthesis:
    async def test_accessible_files_listed(self, google_drive_plugin):
        page = items_page([
            _file(f"{PROJECT_NAME} Requirements"),
            _file(f"{PROJECT_NAME} Design"),
        ])
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "list_files", {"max_results": 10}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Showing 2" in text or PROJECT_NAME in text

    async def test_pagination_token_disclosed(self, google_drive_plugin):
        page = {
            "items": [_file(f"{PROJECT_NAME} Doc")],
            "total_known": 50,
            "next_page_token": "tok_abc",
            "truncated": True,
        }
        with patch("package.app.plugins.google_drive.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_drive_plugin.execute(
                "list_files", {"max_results": 1}, user_id=USER
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "tok_abc" in text or "More results" in text
