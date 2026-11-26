"""Stable identity key for paginated provider result items.

Used by both memory.py (ledger deduplication) and nodes.py
the model-selected continuation flow. Keeping it here avoids a circular import
between those two modules.
"""
from __future__ import annotations

import json
from typing import Any

_ID_KEYS = ("id", "key", "message_id", "thread_id", "event_id", "file_id", "channel_id", "ticket")


def pagination_item_key(item: Any) -> str:
    """Return a stable string identity for a provider result item."""
    if isinstance(item, dict):
        for key in _ID_KEYS:
            value = item.get(key)
            if value not in (None, ""):
                return f"{key}:{value}"
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
