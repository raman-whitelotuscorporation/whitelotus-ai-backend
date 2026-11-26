"""
chat/handlers/plugins/plugin_list.py
method: list_plugins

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


class Request(TypedDict):
    user_id: str


class RequestData(TypedDict):
    method: str
    request: Request


async def list_plugins(
    response: Response,
    x_user_id: str = Header(default="", alias="X-User-Id"),
    x_internal_secret: str = Header(default="", alias="X-Internal-Secret"),
) -> list:
    """
    GET /api/chat-svc/plugins
      → plugin_registry.get_manifests()
      → httpx GET integrations-svc/status  → per-user connection status
    """
    if not x_user_id or not is_trusted_internal_request(x_internal_secret):
        raise HTTPException(status_code=401, detail="Unauthorized internal request")

    from package.app.plugins.registry import plugin_registry

    manifests = plugin_registry.get_manifests()
    connected: dict[str, bool] = {}

    if x_user_id:
        try:
            async with pooled_request_client(INTEGRATIONS_CLIENT, timeout=4.0) as c:
                r = await c.get(
                    f"{settings.INTEGRATIONS_SERVICE_URL}/api/integrations-svc/status",
                    headers={
                        "X-User-Id": x_user_id,
                        "X-Internal-Secret": settings.INTERNAL_SECRET,
                    },
                )
                if r.status_code == 200:
                    connected = r.json()
        except Exception as e:
            logger.warning("list_plugins: status fetch failed user=%s err=%s", x_user_id, e)

    for m in manifests:
        m["connected"] = connected.get(m["name"], False)

    return manifests
