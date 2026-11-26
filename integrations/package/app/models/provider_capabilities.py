"""Typed, provider-neutral capability and pagination results.

Provider handlers use these helpers for additive paginated endpoints.  Existing
legacy endpoints continue returning their historical list/dict payloads.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class CapabilityNotAvailable(RuntimeError):
    capability: str
    reason: str

    def __str__(self) -> str:
        return f"Capability '{self.capability}' is not available: {self.reason}"

    def as_result(self) -> dict[str, Any]:
        return {
            "capability_not_available": True,
            "capability": self.capability,
            "reason": self.reason,
        }


def page_result(
    items: Iterable[Any],
    *,
    total_known: int | None = None,
    next_page_token: str | None = None,
    truncated: bool | None = None,
    **metadata: Any,
) -> dict[str, Any]:
    """Build the uniform page contract without inventing unknown totals."""
    materialized = list(items)
    if total_known is not None:
        total_known = max(0, int(total_known))
    if truncated is None:
        truncated = bool(next_page_token)
    result: dict[str, Any] = {
        "items": materialized,
        "total_known": total_known,
        "next_page_token": next_page_token or None,
        "truncated": bool(truncated),
    }
    result.update(metadata)
    return result


def clamp_limit(value: int | str | None, *, default: int = 20, maximum: int = 100) -> int:
    try:
        numeric = int(value if value is not None else default)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if numeric < 1:
        raise ValueError("limit must be at least 1")
    return min(numeric, maximum)


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(token: str | None) -> dict[str, Any]:
    if not token:
        return {}
    if len(token) > 8192:
        raise ValueError("page_token is too large")
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        value = json.loads(raw)
    except Exception as exc:
        raise ValueError("page_token is invalid") from exc
    if not isinstance(value, dict):
        raise ValueError("page_token is invalid")
    return value
