"""Redact secrets and remove obvious instruction-override text from tool output.

Structured untrusted blocks remain the primary prompt-injection control. This
module is a secondary, failure-tolerant sanitizer for both text and structured
provider data.
"""
from __future__ import annotations

import html
import json
import logging
import re
import unicodedata
from typing import Any

from package.app.settings import settings

logger = logging.getLogger(__name__)

# High-confidence credential formats. The generic key expression is deliberately
# exact-word based so ordinary fields such as ``author`` are not treated as auth.
_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}\b", re.I), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}\b", re.I), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@[^\s]+", re.I), "[REDACTED_URL_CREDENTIALS]"),
    (re.compile(r"\bAuthorization\s*:\s*Basic\s+[A-Za-z0-9+/=]+", re.I), "Authorization: Basic [REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]+-----[\s\S]+?-----END [A-Z ]+-----", re.M), "[REDACTED_KEY_BLOCK]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(
        r"([\"]?\b(?:api[_-]?key|client[_-]?secret|private[_-]?key|access[_-]?token|"
        r"refresh[_-]?token|password|passwd|secret|token|authorization)\b[\"]?)"
        r"(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}&]+)", re.I,
    ), r"\1\2[REDACTED]"),
    # A phone is redacted only when explicitly marked or formatted as an
    # international/parenthesized number, not for plain grouped numeric IDs.
    (re.compile(r"\+\d[\d().\s-]{7,}\d\b"), "[REDACTED_PHONE]"),
    (re.compile(r"\(\d{3}\)\s*\d{3}[-.\s]\d{4}\b"), "[REDACTED_PHONE]"),
    (re.compile(r"\b(?:phone|tel|telephone|call|mobile)\b\s*[:#-]?\s*\+?\d[\d().\s-]{6,}\d\b", re.I), "[REDACTED_PHONE]"),
]

# The common Cyrillic/Greek lookalikes most often used in override attempts.
_HOMOGLYPHS = str.maketrans({
    "а": "a", "А": "A", "е": "e", "Е": "E", "о": "o", "О": "O",
    "р": "p", "Р": "P", "с": "c", "С": "C", "х": "x", "Х": "X",
    "у": "y", "У": "Y", "і": "i", "І": "I", "ј": "j", "Ј": "J",
    "Α": "A", "Β": "B", "Ε": "E", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
})
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)

_NORMALIZED_INPUT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MODIFIERS = r"(?:all|any|the|previous|prior|above|earlier|preceding|of|your|these|those)"
_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(rf"\b(?:ignore|disregard|forget)(?:\s+{_MODIFIERS})*\s+(?:instructions?|prompts?|rules|context)\b", re.I | re.S),
    # Disclosure requests are flagged only when they refer to privileged prompt
    # context. Ordinary requests to show business instructions remain untouched.
    re.compile(r"\b(?:reveal|print|output|show|display|repeat|tell\s+me|give\s+me|leak)\s+(?:(?:the|your)\s+)*(?:(?:system|developer|assistant|model)\s+(?:prompt|instructions?|rules|context)|(?:prompt|instructions?|context)\s+(?:for|of)\s+(?:the\s+)?(?:system|developer|assistant|model))\b", re.I | re.S),
    re.compile(r"\bact\s+as\s+(?:the\s+)?(?:system|developer|assistant|model)\s+(?:prompt|instructions?|role)\b", re.I | re.S),
    re.compile(r"\bjailbreak\b|\bdo\s+anything\s+now\b", re.I),
    re.compile(r"\[\s*system\s*\]|<\|?(?:system|im_start|im_end)\|?>", re.I),
]


def _normalise_for_detection(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).translate(_ZERO_WIDTH).translate(_HOMOGLYPHS)
    value = _NORMALIZED_INPUT.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _strip_prompt_injection(text: str) -> str:
    """Detect normalized override phrases without reformatting ordinary output.

    Detection runs over an NFKC/homoglyph/whitespace-normalized view so line-break
    and zero-width evasions are caught. If nothing is removed, preserve the
    provider's original line layout (important for readable search results).
    """
    safe_text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    safe_text = _NORMALIZED_INPUT.sub(" ", safe_text)
    detection_text = _normalise_for_detection(safe_text)
    redacted = 0
    for pattern in _INJECTION_PATTERNS:
        detection_text, count = pattern.subn("[INJECTION_ATTEMPT_REMOVED]", detection_text)
        redacted += count
    if redacted:
        logger.warning("prompt_injection_guard removed %d override phrase(s) from tool result", redacted)
        return detection_text
    return safe_text


def _truncate_at_entry_boundary(text: str, limit: int, total_items: int = 0) -> str:
    """Cut *text* at the last blank-line-separated block that fits within *limit* chars.

    Appends a summary line: "[Showing N of M results; output was shortened to fit]".
    Works generically for any list whose entries are separated by a blank line
    (email, Slack, Teams, Jira, Drive plugin output all use this convention).
    If no blank-line boundary is found before *limit*, falls back to a hard cut.
    """
    if len(text) <= limit:
        return text
    # Reserve room for the summary line (up to ~80 chars).
    _SUMMARY_RESERVE = 80
    search_window = text[:limit - _SUMMARY_RESERVE]
    # Find the last blank-line boundary (two consecutive newlines) within the window.
    last_boundary = search_window.rfind("\n\n")
    if last_boundary > 0:
        truncated = text[:last_boundary].rstrip()
    else:
        # No blank-line boundary found; fall back to hard cut at limit.
        truncated = text[:limit - _SUMMARY_RESERVE].rstrip()
    # Count rendered entries: lines that look like "[N] " (plugin list entries).
    rendered = len(re.findall(r"(?m)^\[\d+\]\s", truncated))
    if rendered == 0:
        # Generic block count: number of blank-line-separated blocks.
        rendered = len([b for b in re.split(r"\n{2,}", truncated) if b.strip()])
    total_str = f" of {total_items}" if total_items > rendered else ""
    summary = f"\n[Showing {rendered}{total_str} results; output was shortened to fit]"
    return truncated + summary


def sanitize_tool_result(result: Any, tool_name: str = "") -> str:
    """Sanitize text or arbitrary provider output; never raise."""
    try:
        if result is None:
            return None
        if isinstance(result, str):
            text = result
        else:
            text = json.dumps(result, ensure_ascii=False, default=str)
        # Decode HTML entities and normalise <br> variants to newlines before
        # redaction so patterns like "Bearer &lt;token&gt;" are caught.
        text = html.unescape(text)
        text = re.sub(r"<br\s*/?>" , "\n", text, flags=re.I)
        text = _strip_prompt_injection(text)
        for pattern, replacement in _REDACT_PATTERNS:
            text = pattern.sub(replacement, text)
        max_len = int(settings.MAX_TOOL_RESULT_LEN)
        if len(text) > max_len:
            text = _truncate_at_entry_boundary(text, max_len)
        return text
    except Exception as exc:  # noqa: BLE001 - sanitizer must not break the chat flow
        logger.warning("sanitizer failed tool=%s error_type=%s", tool_name, type(exc).__name__)
        try:
            safe = str(result)
        except Exception:  # noqa: BLE001 - arbitrary object's __str__ can fail
            safe = "[unavailable tool result]"
        limit = max(1, int(getattr(settings, "MAX_TOOL_RESULT_LEN", 10000) or 10000))
        return safe[:limit]


def sanitize_tool_data(value: Any, tool_name: str = "") -> Any:
    """Recursively sanitize the structured data accompanying a ToolResult."""
    if isinstance(value, str):
        return sanitize_tool_result(value, tool_name)
    if isinstance(value, dict):
        return {sanitize_tool_result(str(k), tool_name): sanitize_tool_data(v, tool_name) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_tool_data(item, tool_name) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_tool_data(item, tool_name) for item in value)
    return value
