"""Provider list/search tool results retain structured data for DAG bindings."""
from __future__ import annotations

from package.app.plugins.tool_result import ToolResult
from package.app.plugins.email import plugin as email_module
from package.app.plugins.email.plugin import EmailPlugin


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


class _Client:
    def __init__(self, payload_by_url):
        self.payload_by_url = payload_by_url

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, **_kwargs):
        for fragment, value in self.payload_by_url.items():
            if fragment in url:
                return _Response(200, value)
        return _Response(404, {})


def test_search_emails_returns_structured_items(monkeypatch):
    payload = [{"id": "m1", "threadId": "t1", "from": "a@example.test", "subject": "Report", "snippet": "Summary"}]
    monkeypatch.setattr(
        email_module.httpx, "AsyncClient",
        lambda **_kwargs: _Client({"/gmail/search": payload}),
    )
    result = __import__("asyncio").run(EmailPlugin()._search_emails(subject="Report", user_id="u1"))
    assert isinstance(result, ToolResult)
    assert result.status == "ok"
    assert result.data["items"][0]["id"] == "m1"
    assert result.data["total_known"] == 1


def test_get_thread_returns_structured_messages(monkeypatch):
    payload = {"messages": [{"id": "m1", "from": "a@example.test", "date": "2026-10-15", "body": "hello"}]}
    monkeypatch.setattr(
        email_module.httpx, "AsyncClient",
        lambda **_kwargs: _Client({"/gmail/thread/t1": payload}),
    )
    result = __import__("asyncio").run(EmailPlugin()._get_thread("t1", user_id="u1"))
    assert isinstance(result, ToolResult)
    assert result.status == "ok"
    assert result.data["items"][0]["id"] == "m1"


def test_read_drafts_returns_structured_items(monkeypatch):
    payload = {"total": 1, "drafts": [{"id": "d1", "to": "a@example.test", "subject": "Report"}]}
    monkeypatch.setattr(
        email_module.httpx, "AsyncClient",
        lambda **_kwargs: _Client({"/gmail/drafts": payload}),
    )
    result = __import__("asyncio").run(EmailPlugin()._read_drafts(user_id="u1"))
    assert isinstance(result, ToolResult)
    assert result.status == "ok"
    assert result.data["items"][0]["id"] == "d1"
    assert result.data["total_known"] == 1


def test_list_attachments_returns_structured_items(monkeypatch):
    payload = {"attachments": [{"filename": "report.pdf", "attachment_id": "a1", "size": 1024}]}
    monkeypatch.setattr(
        email_module.httpx, "AsyncClient",
        lambda **_kwargs: _Client({"/attachments": payload}),
    )
    result = __import__("asyncio").run(EmailPlugin()._list_attachments("m1", user_id="u1"))
    assert isinstance(result, ToolResult)
    assert result.status == "ok"
    assert result.data["items"][0]["attachment_id"] == "a1"
