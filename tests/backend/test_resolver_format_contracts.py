"""Resolver contracts are tested against outputs produced by real plugin formatters.

Only the HTTP transport is replaced. The real plugin execute/formatter and resolver
adapter both run, so display-string format changes cannot silently break lookups.
"""
from __future__ import annotations

import pytest
import httpx

from package.app.agent.entity_resolution import (
    Ambiguous,
    EntityResolutionContext,
    EntityResolverRegistry,
    NotFound,
    ProviderLookupAdapter,
    Resolved,
    Suggested,
)
from package.app.plugins.email.plugin import EmailPlugin
from package.app.plugins.google_drive.plugin import GoogleDrivePlugin
from package.app.plugins.jira.plugin import JiraPlugin
from package.app.plugins.slack.plugin import SlackPlugin
from package.app.plugins.teams.plugin import TeamsPlugin
from package.app.plugins.startup import register_all_plugins
from package.app.plugins.registry import plugin_registry
from package.app.plugins.tool_result import ToolResult


class _Response:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _AsyncClient:
    payload = {}
    status_code = 200

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def request(self, *_args, **_kwargs):
        return _Response(self.status_code, self.payload)

    async def get(self, *_args, **_kwargs):
        return _Response(self.status_code, self.payload)

    async def post(self, *_args, **_kwargs):
        return _Response(self.status_code, self.payload)


def _http(monkeypatch, payload, status_code=200):
    _AsyncClient.payload = payload
    _AsyncClient.status_code = status_code
    monkeypatch.setattr(httpx, "AsyncClient", _AsyncClient)


def _ctx(provider: str, team_id: str = ""):
    return EntityResolutionContext(
        tenant_id="tenant-a", user_id="user-1", provider=provider, team_id=team_id,
    )


@pytest.mark.asyncio
async def test_teams_resolver_uses_real_formatter_data_for_unique_ambiguous_typo_and_missing(monkeypatch):
    register_all_plugins()
    payload = {
        "items": [{"id": "t-999", "displayName": "Platform Team"}],
        "total_known": 1,
        "next_page_token": None,
        "truncated": False,
    }
    _http(monkeypatch, payload)
    plugin_output = await TeamsPlugin().execute("list_teams", {}, user_id="user-1", tenant_id="tenant-a")
    assert isinstance(plugin_output, ToolResult)
    assert plugin_output.text == "Showing 1 of 1 results.\nPlatform Team (ID: t-999)"
    assert plugin_output.data == payload

    async def use_output(output):
        async def dispatch(*_args, **_kwargs):
            return output
        monkeypatch.setattr(plugin_registry, "dispatch_composite", dispatch)
        return EntityResolverRegistry()

    resolver = await use_output(plugin_output)
    unique = await resolver.resolve("team", "Platform Team", _ctx("teams"))
    assert isinstance(unique, Resolved)
    assert (unique.candidate.name, unique.candidate.entity_id) == ("Platform Team", "t-999")

    ambiguous_payload = {
        **payload,
        "items": [
            {"id": "t-999", "displayName": "Platform Team"},
            {"id": "t-1000", "displayName": "Platform Team"},
        ],
        "total_known": 2,
    }
    _http(monkeypatch, ambiguous_payload)
    ambiguous_output = await TeamsPlugin().execute("list_teams", {}, user_id="user-1", tenant_id="tenant-a")
    ambiguous_resolver = await use_output(ambiguous_output)
    ambiguous = await ambiguous_resolver.resolve("team", "Platform Team", _ctx("teams"))
    assert isinstance(ambiguous, Ambiguous)
    assert {candidate.entity_id for candidate, _ in ambiguous.candidates} == {"t-999", "t-1000"}

    _http(monkeypatch, payload)
    fuzzy_output = await TeamsPlugin().execute("list_teams", {}, user_id="user-1", tenant_id="tenant-a")
    fuzzy_resolver = await use_output(fuzzy_output)
    fuzzy = await fuzzy_resolver.resolve("team", "Plat Team", _ctx("teams"))
    assert isinstance(fuzzy, Suggested)

    miss = await fuzzy_resolver.resolve("team", "Payroll Archive", _ctx("teams"))
    assert isinstance(miss, NotFound)


@pytest.mark.asyncio
async def test_all_provider_resolver_adapters_consume_real_plugin_formatter_outputs(monkeypatch):
    register_all_plugins()
    output_by_key = {}

    _http(monkeypatch, {
        "items": [{"id": "t-999", "displayName": "Platform Team"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("teams", "list_teams")] = await TeamsPlugin().execute(
        "list_teams", {}, user_id="user-1", tenant_id="tenant-a"
    )

    _http(monkeypatch, {
        "items": [{"id": "c-100", "displayName": "Release Channel", "name": "Release Channel"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("teams", "list_channels")] = await TeamsPlugin().execute(
        "list_channels", {"team_id": "t-999"}, user_id="user-1", tenant_id="tenant-a"
    )

    _http(monkeypatch, {
        "items": [{"key": "PLAT", "name": "Platform Team", "type": "software"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("jira", "list_projects")] = await JiraPlugin().execute(
        "list_projects", {}, user_id="user-1"
    )

    _http(monkeypatch, {
        "items": [{"key": "KAN-1", "status": "In Progress", "summary": "Fix login", "assignee": "Alice"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("jira", "search_issues")] = await JiraPlugin().execute(
        "search_issues", {"status": "In Progress"}, user_id="user-1"
    )

    drive_payload = {
        "items": [{"id": "file-9", "name": "Injection_Test.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    }
    _http(monkeypatch, drive_payload)
    drive = GoogleDrivePlugin()
    output_by_key[("google_drive", "search_files")] = await drive.execute(
        "search_files", {"q": "Injection_Test.docx"}, user_id="user-1"
    )
    output_by_key[("google_drive", "list_folders")] = await drive.execute(
        "list_folders", {}, user_id="user-1"
    )

    _http(monkeypatch, {
        "items": [{"id": "LBL-9", "name": "Project Alpha", "type": "user"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("email", "list_labels")] = await EmailPlugin().execute(
        "list_labels", {}, user_id="user-1"
    )

    _http(monkeypatch, {
        "items": [{"id": "C123", "name": "general"}],
        "total_known": 1, "next_page_token": None, "truncated": False,
    })
    output_by_key[("slack", "list_channels")] = await SlackPlugin().execute(
        "list_channels", {}, user_id="user-1"
    )

    for key, value in output_by_key.items():
        assert isinstance(value, ToolResult), (key, type(value))
        assert value.is_ok, (key, value.text)
        assert isinstance(value.data, dict) and isinstance(value.data.get("items"), list), key

    async def dispatch(_user, plugin, tool, _args, **_kwargs):
        return output_by_key[(plugin, tool)]

    monkeypatch.setattr(plugin_registry, "dispatch_composite", dispatch)
    resolver = EntityResolverRegistry()

    expected = [
        ("team", "Platform Team", _ctx("teams"), "t-999"),
        ("channel", "Release Channel", _ctx("teams", "t-999"), "c-100"),
        ("project", "Platform Team", _ctx("jira"), "PLAT"),
        ("jira_issue", "KAN-1", _ctx("jira"), "KAN-1"),
        ("drive_file", "Injection_Test.docx", _ctx("google_drive"), "file-9"),
        ("drive_folder", "Injection_Test.docx", _ctx("google_drive"), "file-9"),
        ("mailbox_label", "Project Alpha", _ctx("email"), "LBL-9"),
        ("channel", "general", _ctx("slack"), "C123"),
    ]
    for entity_type, query, context, expected_id in expected:
        result = await resolver.resolve(entity_type, query, context)
        assert isinstance(result, Resolved), (entity_type, query, result)
        assert result.candidate.entity_id == expected_id
