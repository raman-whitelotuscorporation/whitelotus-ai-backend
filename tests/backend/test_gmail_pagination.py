"""Gmail pagination regression tests — covers the production failure and 18 scenarios.

Root cause: _gmail_query() returned ToolResult("error", ...) when pagination hit its
automatic page limit but valid items had already been retrieved. The orchestrator
treated status="error" as a fatal failure, discarded the valid results, and returned
"I couldn't get an answer from any source."

Fix: return ToolResult.success() (partial disclosure) when items exist; only return
ToolResult("error") when zero items were retrieved after pagination.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for entry in reversed([ROOT / "chat", ROOT / "sharedlib"]):
    s = str(entry)
    if s in sys.path:
        sys.path.remove(s)
    sys.path.insert(0, s)

pytest.importorskip("langchain_core", reason="requires chat service dependencies")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_response(status: int, body):
    r = MagicMock()
    r.status_code = status
    r.json = MagicMock(return_value=body)
    return r


def _email(i: int) -> dict:
    return {
        "id": f"msg{i:03d}",
        "threadId": f"thr{i:03d}",
        "from": f"sender{i}@example.com",
        "subject": f"Unread email {i}",
        "date": f"2025-01-{i:02d}",
        "snippet": f"Snippet {i}",
        "unread": True,
    }


def _page(items, *, next_token=None, total=None, estimate=None):
    return {
        "items": items,
        "total_known": total if total is not None else (len(items) if not next_token else None),
        "total_estimate": estimate,
        "total_is_estimate": estimate is not None,
        "next_page_token": next_token,
        "truncated": bool(next_token),
        "query": "is:unread",
    }


def _collect_result(items, *, complete=True, incomplete_reason="", next_token=None):
    payload = _page(items, next_token=next_token)
    if not complete:
        payload["truncated"] = True
        payload["total_known"] = None
        payload["incomplete_reason"] = incomplete_reason
    return {
        "payload": payload,
        "error_response": None,
        "complete": complete,
        "incomplete_reason": incomplete_reason,
        "pages_fetched": 1 if complete else 5,
    }


@pytest.fixture(scope="module")
def plugin():
    from package.app.plugins.email.plugin import EmailPlugin
    return EmailPlugin()


# ---------------------------------------------------------------------------
# Test 1: Fewer unread emails than the page limit — complete success
# ---------------------------------------------------------------------------

class TestFewUnreadEmails:
    @pytest.mark.asyncio
    async def test_fewer_than_limit_returns_success(self, plugin):
        emails = [_email(i) for i in range(1, 6)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(emails, complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        assert "msg001" in result.text

    @pytest.mark.asyncio
    async def test_fewer_than_limit_no_partial_warning(self, plugin):
        emails = [_email(i) for i in range(1, 4)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(emails, complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "incomplete" not in result.text.lower()
        assert "pagination" not in result.text.lower()


# ---------------------------------------------------------------------------
# Test 2: Exactly one page of unread emails
# ---------------------------------------------------------------------------

class TestExactlyOnePage:
    @pytest.mark.asyncio
    async def test_one_page_complete_success(self, plugin):
        emails = [_email(i) for i in range(1, 21)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(emails, complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        assert result.status == "ok"
        assert "20" in result.text or "msg020" in result.text


# ---------------------------------------------------------------------------
# Test 3 (ROOT CAUSE): More unread emails than the automatic page limit
# — must return success with partial disclosure, NOT error
# ---------------------------------------------------------------------------

class TestMoreThanPageLimit:
    @pytest.mark.asyncio
    async def test_partial_pagination_returns_success_not_error(self, plugin):
        """THE PRODUCTION BUG: pagination hit limit with valid items → must be success."""
        emails = [_email(i) for i in range(1, 21)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok_next",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok, (
            f"Expected status='ok' for partial results with valid items, got status='{result.status}'. "
            "This is the production bug: partial pagination was treated as fatal failure."
        )
        assert result.status == "ok"

    @pytest.mark.asyncio
    async def test_partial_pagination_includes_valid_items_in_text(self, plugin):
        emails = [_email(i) for i in range(1, 21)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok_next",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "msg001" in result.text
        assert "msg020" in result.text

    @pytest.mark.asyncio
    async def test_partial_pagination_discloses_incompleteness(self, plugin):
        emails = [_email(i) for i in range(1, 21)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok_next",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        text_lower = result.text.lower()
        assert any(word in text_lower for word in ["incomplete", "pagination", "page", "more"])

    @pytest.mark.asyncio
    async def test_zero_items_after_pagination_returns_error(self, plugin):
        """When pagination hits limit AND zero items were retrieved, return error."""
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       [], complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok_next",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert not result.is_ok
        assert result.status == "error"


# ---------------------------------------------------------------------------
# Test 4: Valid messages returned with a next-page token
# ---------------------------------------------------------------------------

class TestNextPageToken:
    @pytest.mark.asyncio
    async def test_next_page_token_preserved_in_data(self, plugin):
        emails = [_email(i) for i in range(1, 11)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="opaque_token_abc",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        assert result.data is not None
        assert result.data.get("next_page_token") == "opaque_token_abc"

    @pytest.mark.asyncio
    async def test_next_page_token_mentioned_in_text(self, plugin):
        emails = [_email(i) for i in range(1, 6)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="opaque_token_xyz",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "opaque_token_xyz" in result.text


# ---------------------------------------------------------------------------
# Test 5: Continuation into the next page
# ---------------------------------------------------------------------------

class TestContinuation:
    @pytest.mark.asyncio
    async def test_page_token_passed_to_search(self, plugin):
        emails = [_email(i) for i in range(21, 31)]
        captured = {}

        async def _fake_collect(client, url, params, headers, **kwargs):
            captured["params"] = dict(params)
            return _collect_result(emails, complete=True)

        with patch("package.app.plugins.email.plugin._collect_gmail_pages", new=_fake_collect):
            result = await plugin.execute(
                "gmail_query",
                {"query_text": "show unread emails", "page_token": "opaque_token_abc"},
                user_id="u1",
            )
        assert result.is_ok
        assert captured.get("params", {}).get("page_token") == "opaque_token_abc"


# ---------------------------------------------------------------------------
# Test 6: No unread emails — empty success
# ---------------------------------------------------------------------------

class TestNoUnreadEmails:
    @pytest.mark.asyncio
    async def test_empty_result_is_success_not_error(self, plugin):
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result([], complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        text = result.text.lower()
        assert "no emails" in text or "0" in text

    @pytest.mark.asyncio
    async def test_empty_result_no_fabricated_from_field(self, plugin):
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result([], complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "From:" not in result.text


# ---------------------------------------------------------------------------
# Test 7: Gmail API authentication failure
# ---------------------------------------------------------------------------

class TestAuthFailure:
    @pytest.mark.asyncio
    async def test_401_raises_permission_error(self, plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=_make_response(401, {"detail": "Unauthorized"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(PermissionError):
                await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")

    @pytest.mark.asyncio
    async def test_403_raises_permission_error(self, plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=_make_response(403, {"detail": "Forbidden"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(PermissionError):
                await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")


# ---------------------------------------------------------------------------
# Test 8: Expired or revoked credentials
# ---------------------------------------------------------------------------

class TestExpiredCredentials:
    @pytest.mark.asyncio
    async def test_401_on_collect_raises_permission_error(self, plugin):
        error_response = _make_response(401, {"detail": "Token expired"})
        collect_result = {
            "payload": _page([]),
            "error_response": error_response,
            "complete": False,
            "incomplete_reason": "auth_failure",
            "pages_fetched": 0,
        }
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=collect_result)):
            with pytest.raises(PermissionError):
                await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")


# ---------------------------------------------------------------------------
# Test 9: Gmail API rate limit
# ---------------------------------------------------------------------------

class TestRateLimit:
    @pytest.mark.asyncio
    async def test_429_returns_error_result(self, plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=_make_response(429, {"detail": "Rate limited"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert not result.is_ok
        text = result.text.lower()
        assert "rate" in text or "limit" in text or "unavailable" in text or "429" in text or "incomplete" in text


# ---------------------------------------------------------------------------
# Test 10: Gmail API timeout
# ---------------------------------------------------------------------------

class TestTimeout:
    @pytest.mark.asyncio
    async def test_timeout_returns_timeout_result(self, plugin):
        import httpx
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert not result.is_ok
        assert result.status in ("timeout", "error")
        assert "timed out" in result.text.lower() or "timeout" in result.text.lower()


# ---------------------------------------------------------------------------
# Test 11: Failure while retrieving message details
# ---------------------------------------------------------------------------

class TestMessageDetailFailure:
    @pytest.mark.asyncio
    async def test_detail_fetch_failure_returns_error(self, plugin):
        import httpx
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(side_effect=httpx.HTTPError("connection reset"))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert not result.is_ok


# ---------------------------------------------------------------------------
# Test 12: Duplicate messages across continuation calls
# ---------------------------------------------------------------------------

class TestDuplicateDeduplication:
    @pytest.mark.asyncio
    async def test_collect_deduplicates_by_id(self):
        from package.app.plugins.email.plugin import _collect_gmail_pages

        page1 = _page([_email(1), _email(2)], next_token="tok2")
        page2 = _page([_email(2), _email(3)])  # msg002 is a duplicate

        responses = [
            _make_response(200, page1),
            _make_response(200, page2),
        ]
        call_count = 0

        async def _fake_get(url, *, params=None, headers=None, timeout=None):
            nonlocal call_count
            r = responses[call_count]
            call_count += 1
            return r

        client = AsyncMock()
        client.get = _fake_get

        result = await _collect_gmail_pages(
            client,
            "https://example.com/gmail/search/page",
            {"query": "is:unread", "max_results": 20},
            {},
            max_pages=5,
        )
        ids = [item["id"] for item in result["payload"]["items"]]
        assert ids.count("msg002") == 1, "Duplicate msg002 must be deduplicated"
        assert len(ids) == 3


# ---------------------------------------------------------------------------
# Test 13: Invalid continuation token
# ---------------------------------------------------------------------------

class TestInvalidContinuationToken:
    @pytest.mark.asyncio
    async def test_invalid_page_token_returns_error(self, plugin):
        with patch("package.app.plugins.email.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=_make_response(400, {"detail": "invalid page token"}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await plugin.execute(
                "gmail_query",
                {"query_text": "show unread emails", "page_token": "!!!invalid!!!"},
                user_id="u1",
            )
        assert not result.is_ok or "invalid" in result.text.lower()


# ---------------------------------------------------------------------------
# Test 14: Cross-account isolation — auth headers enforce user identity
# ---------------------------------------------------------------------------

class TestCrossAccountIsolation:
    def test_auth_headers_include_user_id(self):
        from package.app.plugins.email.plugin import _auth_headers
        headers = _auth_headers("user-abc")
        assert headers.get("X-User-Id") == "user-abc"

    def test_empty_user_id_produces_no_auth_header(self):
        from package.app.plugins.email.plugin import _auth_headers
        headers = _auth_headers("")
        assert not headers


# ---------------------------------------------------------------------------
# Test 15: Partial Gmail results consumed by the agent
# ---------------------------------------------------------------------------

class TestPartialResultsConsumedByAgent:
    @pytest.mark.asyncio
    async def test_partial_result_is_ok_status(self, plugin):
        emails = [_email(i) for i in range(1, 11)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok, (
            "Partial results with valid items must have status='ok' so the orchestrator "
            "can pass them to the LLM for summarization."
        )

    @pytest.mark.asyncio
    async def test_partial_result_data_contains_items(self, plugin):
        emails = [_email(i) for i in range(1, 6)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.data is not None
        assert len(result.data.get("items", [])) == 5


# ---------------------------------------------------------------------------
# Test 16: Dependent workflow behavior after partial success
# ---------------------------------------------------------------------------

class TestDependentWorkflowAfterPartialSuccess:
    def test_ok_status_means_is_ok_true(self):
        from package.app.plugins.tool_result import ToolResult
        r = ToolResult.success("partial results here", data={"items": [_email(1)]})
        assert r.is_ok is True

    def test_error_status_means_is_ok_false(self):
        from package.app.plugins.tool_result import ToolResult
        r = ToolResult("error", "nothing found", error_code="incomplete_results")
        assert r.is_ok is False

    def test_partial_with_items_is_ok(self):
        from package.app.plugins.tool_result import ToolResult
        emails = [_email(1), _email(2)]
        rendered = "Showing 2 matching email(s).\nPagination stopped after 5 page(s)."
        result = ToolResult.success(rendered, data={"items": emails})
        assert result.is_ok


# ---------------------------------------------------------------------------
# Test 17: Frontend rendering of partial results
# ---------------------------------------------------------------------------

class TestFrontendRenderingOfPartialResults:
    @pytest.mark.asyncio
    async def test_partial_result_text_contains_email_fields(self, plugin):
        emails = [_email(1)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        assert "From:" in result.text
        assert "Subject:" in result.text
        assert "Date:" in result.text

    @pytest.mark.asyncio
    async def test_partial_result_text_does_not_say_could_not_get_answer(self, plugin):
        emails = [_email(i) for i in range(1, 6)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(
                       emails, complete=False,
                       incomplete_reason="page_limit_reached",
                       next_token="tok",
                   ))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "couldn't get an answer" not in result.text.lower()
        assert "step 1 failed" not in result.text.lower()


# ---------------------------------------------------------------------------
# Test 18: Existing localhost Gmail behavior remains functional
# ---------------------------------------------------------------------------

class TestLocalhostBehaviorUnchanged:
    @pytest.mark.asyncio
    async def test_complete_result_still_returns_success(self, plugin):
        emails = [_email(i) for i in range(1, 6)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(emails, complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok
        assert result.status == "ok"

    def test_unread_query_builder(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query("show unread emails")
        assert "is:unread" in q

    def test_show_unread_emails_query(self):
        from package.app.plugins.email.plugin import build_gmail_query
        q = build_gmail_query("Show unread emails")
        assert "is:unread" in q

    @pytest.mark.asyncio
    async def test_no_result_complete_is_success(self, plugin):
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result([], complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert result.is_ok

    @pytest.mark.asyncio
    async def test_complete_result_no_pagination_warning(self, plugin):
        emails = [_email(i) for i in range(1, 4)]
        with patch("package.app.plugins.email.plugin._collect_gmail_pages",
                   new=AsyncMock(return_value=_collect_result(emails, complete=True))):
            result = await plugin.execute("gmail_query", {"query_text": "show unread emails"}, user_id="u1")
        assert "pagination stopped" not in result.text.lower()
        assert "incomplete" not in result.text.lower()
