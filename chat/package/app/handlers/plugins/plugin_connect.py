"""
chat/handlers/plugins/plugin_connect.py
method: connect_plugin / disconnect_plugin

Pattern mirrors rag_ingest.py exactly:
  - Request / RequestData TypedDicts
  - All logic inline
"""
from __future__ import annotations
import logging
from typing import TypedDict

import httpx
from fastapi import Header, HTTPException, Response

from package.app.settings import settings
from package.app.handlers._helpers import is_trusted_internal_request
from sharedlib.http_client import INTEGRATIONS_CLIENT, pooled_request_client

logger = logging.getLogger(__name__)


async def _invalidate_plugin_status(user_id: str) -> None:
    """Invalidate cached plugin status without importing the agent graph early."""
    from package.app.agent.tool_runtime import invalidate_plugin_status as invalidate
    await invalidate(user_id)


class Request(TypedDict):
    plugin_name: str
    user_id: str


class RequestData(TypedDict):
    method: str
    request: Request


async def connect_plugin(
    plugin_name: str,
    response: Response,
    x_user_id: str = Header(default="", alias="X-User-Id"),
    x_lang: str = Header(default="en", alias="X-Lang"),
    x_internal_secret: str = Header(default="", alias="X-Internal-Secret"),
) -> dict:
    """
    POST /api/chat-svc/plugins/{plugin_name}/connect
      → plugin_registry.get_plugin()  → 404 if unknown plugin
      → httpx PUT integrations-svc/connections/{plugin_name} {is_active: true}
      → _invalidate_plugin_status()   → Redis cache bust
    """
    lang = x_lang

    if not x_user_id or not is_trusted_internal_request(x_internal_secret):
        raise HTTPException(status_code=401, detail="Unauthorized internal request")

    from package.app.plugins.registry import plugin_registry
    if not plugin_registry.get_plugin(plugin_name):
        response.status_code = 404
        return {"message": "Not found."}

    try:
        async with pooled_request_client(INTEGRATIONS_CLIENT, timeout=5.0) as c:
            r = await c.put(
                f"{settings.INTEGRATIONS_SERVICE_URL}/api/integrations-svc/connections/{plugin_name}",
                json={"is_active": True},
                headers={
                    "X-User-Id": x_user_id,
                    "X-Internal-Secret": settings.INTERNAL_SECRET,
                },
            )
            if r.status_code not in (200, 204):
                response.status_code = 502
                return {"message": "Bad gateway.", "connected": False}
    except Exception as e:
        logger.error("connect_plugin error plugin=%s user=%s error_type=%s", plugin_name, x_user_id, type(e).__name__)
        response.status_code = 503
        return {"message": "Service unavailable.", "connected": False}

    await _invalidate_plugin_status(x_user_id)

    return {"plugin": plugin_name, "connected": True, "user_id": x_user_id}


async def disconnect_plugin(
    plugin_name: str,
    response: Response,
    x_user_id: str = Header(default="", alias="X-User-Id"),
    x_lang: str = Header(default="en", alias="X-Lang"),
    x_internal_secret: str = Header(default="", alias="X-Internal-Secret"),
) -> dict:
    """
    DELETE /api/chat-svc/plugins/{plugin_name}/connect
      → httpx PUT integrations-svc/connections/{plugin_name} {is_active: false}
      → _invalidate_plugin_status()   → Redis cache bust
    """
    lang = x_lang

    if not x_user_id or not is_trusted_internal_request(x_internal_secret):
        raise HTTPException(status_code=401, detail="Unauthorized internal request")

    from package.app.plugins.registry import plugin_registry
    if not plugin_registry.get_plugin(plugin_name):
        response.status_code = 404
        return {"message": "Not found.", "connected": True}

    try:
        async with pooled_request_client(INTEGRATIONS_CLIENT, timeout=5.0) as c:
            r = await c.put(
                f"{settings.INTEGRATIONS_SERVICE_URL}/api/integrations-svc/connections/{plugin_name}",
                json={"is_active": False},
                headers={
                    "X-User-Id": x_user_id,
                    "X-Internal-Secret": settings.INTERNAL_SECRET,
                },
            )
            if r.status_code not in (200, 204):
                response.status_code = 502
                return {"message": "Bad gateway.", "connected": True}
    except Exception as e:
        logger.warning("disconnect_plugin error plugin=%s user=%s error_type=%s", plugin_name, x_user_id, type(e).__name__)
        response.status_code = 503
        return {"message": "Service unavailable.", "connected": True}

    await _invalidate_plugin_status(x_user_id)

    return {"plugin": plugin_name, "connected": False, "user_id": x_user_id}
