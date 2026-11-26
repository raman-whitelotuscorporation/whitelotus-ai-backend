"""Small pagination helpers shared by integration provider clients."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from package.app.models.provider_capabilities import page_result


def google_page(payload: dict[str, Any], items_key: str, *, total_known: int | None = None) -> dict[str, Any]:
    next_token = payload.get("nextPageToken") or None
    return page_result(
        payload.get(items_key, []) or [],
        total_known=total_known,
        next_page_token=next_token,
        truncated=bool(next_token),
    )


def graph_page(payload: dict[str, Any], *, total_known: int | None = None) -> dict[str, Any]:
    next_link = payload.get("@odata.nextLink") or None
    return page_result(
        payload.get("value", []) or [],
        total_known=total_known,
        next_page_token=next_link,
        truncated=bool(next_link),
    )


def require_graph_next_link(url: str) -> str:
    """Only follow Microsoft Graph next links; never forward bearer tokens elsewhere."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "graph.microsoft.com":
        raise ValueError("Microsoft Graph returned an unsafe pagination URL")
    return url
