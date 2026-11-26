"""Calibrated token estimation shared by every LLM budget check.

Why this exists
---------------
Budget guards used ``len(text.encode("utf-8"))`` as a token count. That is a
valid *upper bound*, but it over-counts English prose roughly 4-5x, so a model
with a 131k window behaved as if it had ~25k. Every guard that compared those
byte counts to ``CONTEXT_WINDOW`` rejected or trimmed requests the model could
easily serve (planner prompt, document map-reduce batches, evidence blocks).

This module gives all guards ONE estimator that is deliberately conservative
(default 3.0 chars/token vs ~4 for English prose, ~2.5-3 for JSON) but not
absurd. Residual risk is covered by the provider rejecting an oversized request,
which the callers already map to a clean user-facing error.

Tuning: set TOKEN_ESTIMATE_CHARS_PER_TOKEN (2.0 - 5.0). Lower = safer/smaller
evidence; higher = more evidence per request.
"""
from __future__ import annotations

import math

from package.app.settings import settings

_ASTRAL_START = 0x1F000  # emoji and other astral-plane symbols: ~2+ tokens each


def _chars_per_token() -> float:
    try:
        value = float(getattr(settings, "TOKEN_ESTIMATE_CHARS_PER_TOKEN", 3.0))
    except (TypeError, ValueError):
        value = 3.0
    return min(max(value, 1.5), 6.0)


def estimate_tokens(text: object) -> int:
    """Estimate model tokens for plain text (never returns < 1)."""
    raw = str(text or "")
    if not raw:
        return 1
    if str(getattr(settings, "LLM_PROVIDER", "")).lower() == "openai":
        try:
            import tiktoken

            return max(1, len(tiktoken.encoding_for_model(settings.MODEL_NAME).encode(raw)))
        except Exception:
            pass  # fall through to the calibrated estimate
    cpt = _chars_per_token()
    if raw.isascii():
        return max(1, math.ceil(len(raw) / cpt))
    ascii_chars = sum(1 for ch in raw if ord(ch) < 128)
    astral = sum(1 for ch in raw if ord(ch) >= _ASTRAL_START)
    other = len(raw) - ascii_chars - astral  # accents, CJK, symbols: ~1 token/char
    return max(1, math.ceil(ascii_chars / cpt + other + 2 * astral))


def truncate_to_tokens(text: object, budget: int) -> str:
    """Return the longest prefix of ``text`` whose estimate fits ``budget``."""
    raw = str(text or "")
    if budget <= 0:
        return ""
    if estimate_tokens(raw) <= budget:
        return raw
    lo, hi = 0, len(raw)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(raw[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return raw[:lo]


def chars_for_tokens(tokens: int) -> int:
    """Approximate character capacity of a token budget (for pre-sizing batches)."""
    return max(0, int(int(tokens) * _chars_per_token()))
