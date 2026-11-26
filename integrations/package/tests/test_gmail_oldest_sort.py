"""Oldest-first Gmail search must return the true oldest messages, newest-first being Gmail's only native order."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from package.app.managers import gmail_client


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


class FakeGmail:
    """Messages m0 (newest) .. m{n-1} (oldest); list returns newest first like Gmail."""

    def __init__(self, n):
        self.ids = [f"m{i}" for i in range(n)]
        self.list_calls = 0

    async def get(self, url, headers=None, params=None):
        params = params or {}
        if url.endswith("/users/me/messages"):
            self.list_calls += 1
            size = int(params.get("maxResults", 100))
            start = int(params.get("pageToken") or 0)
            chunk = self.ids[start:start + size]
            payload = {"messages": [{"id": i} for i in chunk], "resultSizeEstimate": len(self.ids)}
            if start + size < len(self.ids):
                payload["nextPageToken"] = str(start + size)
            return _Resp(payload)
        mid = url.rsplit("/", 1)[-1]
        rank = int(mid[1:])
        return _Resp({"threadId": "t", "snippet": mid, "payload": {"headers": [
            {"name": "Subject", "value": f"subject {mid}"}, {"name": "Date", "value": f"rank {rank}"}]}})


@pytest.fixture()
def fake(monkeypatch):
    gmail = FakeGmail(1200)

    @asynccontextmanager
    async def _client(*_a, **_k):
        yield gmail

    async def _token(*_a, **_k):
        return "token"

    monkeypatch.setattr(gmail_client, "pooled_request_client", _client)
    monkeypatch.setattr(gmail_client, "_get_valid_access_token", _token)
    monkeypatch.setattr(gmail_client, "_extract_body", lambda _p: "")
    return gmail


def _run(**kw):
    return asyncio.run(gmail_client.search_emails_page(refresh_token="r", **kw))


def test_latest_default_returns_newest(fake):
    result = _run(query="in:inbox", max_results=1)
    assert [i["id"] for i in result["items"]] == ["m0"]


def test_oldest_returns_true_oldest_across_id_pages(fake):
    result = _run(query="in:inbox", max_results=1, sort="oldest")
    assert [i["id"] for i in result["items"]] == ["m1199"]
    assert fake.list_calls == 3  # 1200 ids at 500 per page
    assert result["total_known"] == 1200
    assert result["limits_applied"]["sort"] == "oldest"


def test_oldest_pagination_walks_toward_newer(fake):
    first = _run(query="in:inbox", max_results=2, sort="oldest")
    assert [i["id"] for i in first["items"]] == ["m1199", "m1198"]
    second = _run(query="in:inbox", max_results=2, sort="oldest", page_token=first["next_page_token"])
    assert [i["id"] for i in second["items"]] == ["m1197", "m1196"]


def test_oldest_flags_incomplete_scan(fake, monkeypatch):
    monkeypatch.setattr(gmail_client, "_OLDEST_MAX_PAGES", 2)
    result = _run(query="in:inbox", max_results=1, sort="oldest")
    assert result.get("order_incomplete") is True
    assert "older matches may exist" in result["completeness_note"]


def test_invalid_sort_and_cursor_rejected(fake):
    with pytest.raises(ValueError):
        _run(query="x", sort="sideways")
    with pytest.raises(ValueError):
        _run(query="x", sort="oldest", page_token="not-a-cursor")
