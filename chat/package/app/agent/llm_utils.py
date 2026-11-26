"""Shared LLM utility helpers used across planner, nodes and document_ops."""
from __future__ import annotations


def normalize_finish_reason(value: object) -> str:
    """Collapse duplicated finish_reason tokens returned by some providers.

    OpenRouter (and some proxies) occasionally returns the finish_reason
    string duplicated, e.g. ``"lengthlength"`` or ``"stopstop"``.  This
    helper detects that pattern using plain string logic (no regex) and
    returns the canonical single token.  Returns ``""`` for None/empty.
    """
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    # Detect duplication: try every split point from 2 upward.
    # The shortest repeated prefix wins (avoids false positives on long tokens).
    half = len(raw) // 2
    for n in range(2, half + 1):
        prefix = raw[:n]
        if raw == prefix + prefix:
            return prefix
    return raw
