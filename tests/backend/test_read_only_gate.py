"""
REQ: PLUGIN-GATE-001 — WRITE and DESTRUCTIVE tools must be denied at the registry level.
REQ: PLUGIN-GATE-002 — confirmed=True cannot bypass the read-only gate.
REQ: PLUGIN-GATE-003 — Permission DB unavailability must deny (fail-closed).
REQ: PLUGIN-GATE-004 — Unknown tool categories must deny (fail-closed).
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from package.app.plugins.base import ToolCategory, ToolDefinition
from package.app.plugins.permissions import (
    PermissionResult,
    PluginPermissions,
    _CATEGORY_DEFAULTS,
)
from package.app.plugins.registry import PluginRegistry
from package.app.plugins.base import BasePlugin
from package.app.plugins.tool_result import ToolResult


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_tool(name: str, category: ToolCategory) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Test tool {name}",
        category=category,
        requires_confirmation=False,
    )


class _StubPlugin(BasePlugin):
    """Minimal plugin that exposes one tool per category for gate testing."""

    def __init__(self, tool: ToolDefinition):
        self._tool = tool

    @property
    def name(self) -> str:
        return "stub"

    @property
    def display_name(self) -> str:
        return "Stub"

    @property
    def description(self) -> str:
        return "Stub plugin for tests"

    def get_tools(self) -> list[ToolDefinition]:
        return [self._tool]

    async def execute(self, tool_name: str, arguments: dict, user_id: str = "") -> str:
        return ToolResult.success("executed")

    async def health_check(self) -> bool:
        return True


# ── Phase 1.2: _CATEGORY_DEFAULTS ────────────────────────────────────────────

class TestCategoryDefaults:
    """REQ: PLUGIN-GATE-001 — category defaults enforce read-only policy."""

    def test_read_is_allowed(self):
        assert _CATEGORY_DEFAULTS["READ"] == PermissionResult.ALLOW

    def test_utility_is_allowed(self):
        assert _CATEGORY_DEFAULTS["UTILITY"] == PermissionResult.ALLOW

    def test_write_is_denied(self):
        # Was REQUIRES_CONFIRMATION before the gate was enforced.
        assert _CATEGORY_DEFAULTS["WRITE"] == PermissionResult.DENY

    def test_destructive_is_denied(self):
        assert _CATEGORY_DEFAULTS["DESTRUCTIVE"] == PermissionResult.DENY

    def test_unknown_category_is_denied(self):
        assert _CATEGORY_DEFAULTS.get("UNKNOWN_CATEGORY", PermissionResult.DENY) == PermissionResult.DENY


# ── Phase 1.1: registry._dispatch_internal gate ───────────────────────────────

class TestReadOnlyGate:
    """REQ: PLUGIN-GATE-001 / PLUGIN-GATE-002 — dispatch denies WRITE/DESTRUCTIVE unconditionally."""

    def _registry_with_tool(self, tool: ToolDefinition) -> PluginRegistry:
        registry = PluginRegistry()
        plugin = _StubPlugin(tool)
        registry.register(plugin)
        # Mark plugin as connected so the connectivity check passes.
        from package.app.plugins.registry import PluginHealth
        registry._health["stub"] = PluginHealth(connected=True)
        return registry

    @pytest.mark.asyncio
    async def test_write_tool_denied(self):
        """REQ: PLUGIN-GATE-001 — WRITE tool raises PermissionError."""
        tool = _make_tool("send_email", ToolCategory.WRITE)
        registry = self._registry_with_tool(tool)

        with patch(
            "package.app.plugins.permissions.PluginPermissions.check",
            new_callable=AsyncMock,
            return_value=MagicMock(result=PermissionResult.ALLOW),
        ):
            with pytest.raises(PermissionError, match="WRITE"):
                await registry.dispatch_composite(
                    user_id="user_1",
                    plugin_name="stub",
                    tool_name="send_email",
                    arguments={},
                    confirmed=False,
                )

    @pytest.mark.asyncio
    async def test_destructive_tool_denied(self):
        """REQ: PLUGIN-GATE-001 — DESTRUCTIVE tool raises PermissionError."""
        tool = _make_tool("trash_email", ToolCategory.DESTRUCTIVE)
        registry = self._registry_with_tool(tool)

        with patch(
            "package.app.plugins.permissions.PluginPermissions.check",
            new_callable=AsyncMock,
            return_value=MagicMock(result=PermissionResult.ALLOW),
        ):
            with pytest.raises(PermissionError, match="DESTRUCTIVE"):
                await registry.dispatch_composite(
                    user_id="user_1",
                    plugin_name="stub",
                    tool_name="trash_email",
                    arguments={},
                    confirmed=False,
                )

    @pytest.mark.asyncio
    async def test_confirmed_true_cannot_bypass_write_gate(self):
        """REQ: PLUGIN-GATE-002 — confirmed=True must NOT bypass the WRITE gate."""
        tool = _make_tool("create_issue", ToolCategory.WRITE)
        registry = self._registry_with_tool(tool)

        with patch(
            "package.app.plugins.permissions.PluginPermissions.check",
            new_callable=AsyncMock,
            return_value=MagicMock(result=PermissionResult.ALLOW),
        ):
            with pytest.raises(PermissionError, match="WRITE"):
                await registry.dispatch_composite(
                    user_id="user_1",
                    plugin_name="stub",
                    tool_name="create_issue",
                    arguments={},
                    confirmed=True,  # must still be denied
                )

    @pytest.mark.asyncio
    async def test_confirmed_true_cannot_bypass_destructive_gate(self):
        """REQ: PLUGIN-GATE-002 — confirmed=True must NOT bypass the DESTRUCTIVE gate."""
        tool = _make_tool("delete_event", ToolCategory.DESTRUCTIVE)
        registry = self._registry_with_tool(tool)

        with patch(
            "package.app.plugins.permissions.PluginPermissions.check",
            new_callable=AsyncMock,
            return_value=MagicMock(result=PermissionResult.ALLOW),
        ):
            with pytest.raises(PermissionError, match="DESTRUCTIVE"):
                await registry.dispatch_composite(
                    user_id="user_1",
                    plugin_name="stub",
                    tool_name="delete_event",
                    arguments={},
                    confirmed=True,
                )

    @pytest.mark.asyncio
    async def test_read_tool_is_allowed_through(self):
        """READ tools must still execute normally."""
        tool = _make_tool("search_emails", ToolCategory.READ)
        registry = self._registry_with_tool(tool)

        with patch(
            "package.app.plugins.permissions.PluginPermissions.check",
            new_callable=AsyncMock,
            return_value=MagicMock(result=PermissionResult.ALLOW),
        ), patch.object(
            registry._plugins["stub"], "execute", new_callable=AsyncMock,
            return_value=ToolResult.success("ok"),
        ):
            result = await registry.dispatch_composite(
                user_id="user_1",
                plugin_name="stub",
                tool_name="search_emails",
                arguments={},
            )
        assert result.is_ok


# ── Phase 1.2: PluginPermissions fail-closed ──────────────────────────────────

class TestPermissionsFailClosed:
    """REQ: PLUGIN-GATE-003 — DB unavailability must deny."""

    @pytest.mark.asyncio
    async def test_db_error_returns_deny(self):
        from sharedlib.exception import DataUnavailableError

        perms = PluginPermissions()

        with patch.object(
            perms, "_get_override",
            side_effect=DataUnavailableError(message="DB down", source="test"),
        ):
            result = await perms.check(
                user_id="user_1",
                plugin_name="email",
                tool_name="search_emails",
                tool_category="READ",
                plugin_connected=True,
            )

        assert result.result == PermissionResult.DENY

    @pytest.mark.asyncio
    async def test_unexpected_exception_returns_deny(self):
        perms = PluginPermissions()

        with patch.object(
            perms, "_get_override",
            side_effect=RuntimeError("unexpected"),
        ):
            result = await perms.check(
                user_id="user_1",
                plugin_name="email",
                tool_name="search_emails",
                tool_category="READ",
                plugin_connected=True,
            )

        assert result.result == PermissionResult.DENY

    @pytest.mark.asyncio
    async def test_not_connected_returns_not_connected(self):
        perms = PluginPermissions()
        result = await perms.check(
            user_id="user_1",
            plugin_name="email",
            tool_name="search_emails",
            tool_category="READ",
            plugin_connected=False,
        )
        assert result.result == PermissionResult.NOT_CONNECTED

    @pytest.mark.asyncio
    async def test_unknown_category_returns_deny(self):
        """REQ: PLUGIN-GATE-004 — unknown category must deny."""
        perms = PluginPermissions()

        with patch.object(perms, "_get_override", new_callable=AsyncMock, return_value=None):
            result = await perms.check(
                user_id="user_1",
                plugin_name="email",
                tool_name="some_tool",
                tool_category="UNKNOWN_CATEGORY",
                plugin_connected=True,
            )

        assert result.result == PermissionResult.DENY
