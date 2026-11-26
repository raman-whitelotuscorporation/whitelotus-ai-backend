"""Typed provider results shared by all plugin adapters and the agent dispatch layer.

Plugins should create these results at the HTTP/provider boundary, where status codes
and provider capability flags are still available. Plain strings remain accepted for
third-party plugins during migration, but are treated as a compatibility path only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ToolStatus = Literal[
    "ok", "error", "not_connected", "capability_not_available",
    "rate_limited", "timeout", "in_progress",
]


@dataclass(slots=True, frozen=True)
class ToolResult:
    status: ToolStatus
    text: str
    data: Any = None
    error_code: str | None = None
    http_status: int | None = None
    user_message: str | None = None

    def __str__(self) -> str:
        return self.text

    @property
    def is_ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def success(cls, text: str, data: Any = None) -> "ToolResult":
        return cls(status="ok", text=str(text or ""), data=data)

    @classmethod
    def from_http_status(
        cls,
        status_code: int,
        text: str,
        *,
        data: Any = None,
        error_code: str | None = None,
        not_connected_message: str | None = None,
        capability_message: str | None = None,
    ) -> "ToolResult":
        status = int(status_code)
        rendered = str(text or "")
        if 200 <= status < 300:
            return cls.success(rendered, data=data)
        if status == 401:
            return cls(
                "not_connected", rendered, error_code=error_code or "unauthorized",
                http_status=status, user_message=not_connected_message or rendered,
            )
        if status == 403 and capability_message:
            return cls(
                "capability_not_available", rendered,
                error_code=error_code or "forbidden", http_status=status,
                user_message=capability_message,
            )
        if status == 429:
            return cls(
                "rate_limited", rendered, error_code=error_code or "rate_limited",
                http_status=status, user_message=rendered,
            )
        return cls(
            "error", rendered, error_code=error_code or f"http_{status}",
            http_status=status, user_message=rendered,
        )

    @classmethod
    def timed_out(cls, message: str = "The provider request timed out.") -> "ToolResult":
        return cls("timeout", message, error_code="timeout", user_message=message)

    @classmethod
    def from_legacy_text(cls, text: str) -> "ToolResult":
        """Compatibility-only classifier for old plugins that still return strings.

        Provider adapters with access to HTTP responses must return a typed result
        instead. This method intentionally handles only unmistakable legacy prefixes.
        """
        rendered = str(text or "")
        folded = rendered.casefold().lstrip()
        if folded.startswith("capability unavailable:"):
            return cls(
                "capability_not_available", rendered,
                error_code="capability_not_available", user_message=rendered,
            )
        if " is not connected" in folded or folded.startswith(("teams is not connected", "slack is not connected")):
            return cls("not_connected", rendered, error_code="not_connected", user_message=rendered)
        # A limited legacy adapter for old providers. New adapters must not rely
        # on output wording; they return ToolResult.from_http_status directly.
        legacy_error = folded.startswith(("error:", "failed", "could not", "couldn't", "temporarily unavailable")) or " error:" in folded or " api returned " in folded
        if legacy_error:
            status = None
            for code in ("408", "425", "429", "500", "501", "502", "503", "504"):
                if code in folded:
                    status = int(code)
                    break
            if status == 429:
                return cls("rate_limited", rendered, error_code="rate_limited", http_status=status, user_message=rendered)
            return cls("error", rendered, error_code=f"http_{status}" if status else "legacy_provider_error", http_status=status, user_message=rendered)
        return cls.success(rendered)
