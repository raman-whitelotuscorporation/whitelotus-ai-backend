"""
Regression tests for Teams plugin defects.

Root cause: search_messages with empty query string caused KeyError because
params dict excluded empty strings, then params.pop("query") raised KeyError.

Fix: check arguments.get("query") directly before building params dict.
"""
from __future__ import annotations

import pytest
from package.app.plugins.teams.plugin import TeamsPlugin


class TestTeamsSearchMessagesEmptyQuery:
    async def test_empty_query_returns_error_not_keyerror(self):
        """search_messages with empty query must return ToolResult error, not raise KeyError."""
        plugin = TeamsPlugin()
        result = await plugin.execute("search_messages", {"query": ""}, user_id="u1")
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "query" in text.lower()
        assert result.status == "error"

    async def test_missing_query_key_returns_error(self):
        """search_messages with no query key must return ToolResult error."""
        plugin = TeamsPlugin()
        result = await plugin.execute("search_messages", {}, user_id="u1")
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "query" in text.lower()

    async def test_none_query_returns_error(self):
        """search_messages with None query must return ToolResult error."""
        plugin = TeamsPlugin()
        result = await plugin.execute("search_messages", {"query": None}, user_id="u1")
        text = result.text if hasattr(result, "text") else str(result)
        assert "provide" in text.lower() or "query" in text.lower()
