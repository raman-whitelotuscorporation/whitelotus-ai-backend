"""
chat/handlers/plugins/plugin_health.py
method: plugin_health / tool_schemas

Pattern mirrors rag_ingest.py exactly:
  - All logic inline
"""
from __future__ import annotations
from fastapi import Response


async def plugin_health(response: Response) -> dict:
    """
    GET /api/chat-svc/health/plugins
      → plugin_registry.is_connected() per plugin  (Redis-cached, 60s TTL)
    """
    from package.app.plugins.registry import plugin_registry
    return {p.name: plugin_registry.is_connected(p.name) for p in plugin_registry.all_plugins if p.requires_connection}


async def tool_schemas(response: Response) -> list:
    """
    GET /api/chat-svc/tools/schemas
      → plugin_registry.get_tool_schemas()  → MCP tool manifest list
    """
    from package.app.plugins.registry import plugin_registry
    return plugin_registry.get_tool_schemas()
