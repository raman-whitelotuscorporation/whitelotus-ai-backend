"""Validated timezone resolution shared by the API and agent services."""
from __future__ import annotations

from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_ALIASES = {
    "Asia/Calcutta": "Asia/Kolkata",
    "US/Eastern": "America/New_York",
    "Europe/Kiev": "Europe/Kyiv",
}


@dataclass(frozen=True, slots=True)
class TimezoneResolution:
    timezone: str
    source: str
    confirmed: bool


def normalize_timezone(value: str | None) -> str:
    candidate = str(value or "").strip()
    return _ALIASES.get(candidate, candidate)


def validate_timezone(value: str | None) -> str:
    candidate = normalize_timezone(value)
    if not candidate:
        raise ValueError("Timezone is required")
    try:
        zone = ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Invalid timezone '{candidate}'. Use a valid IANA timezone, "
            "for example Asia/Kolkata."
        ) from exc
    return zone.key


def resolve_timezone(
    *,
    profile_timezone: str | None = None,
    profile_confirmed: bool = False,
    requested_timezone: str | None = None,
    default_timezone: str | None = None,
) -> TimezoneResolution:
    """Resolve profile > validated request header > configured default > unknown.

    A stored legacy UTC value is ignored unless the profile explicitly marks it
    confirmed, because historic registrations silently received UTC.
    """
    if profile_timezone and profile_confirmed:
        return TimezoneResolution(
            validate_timezone(profile_timezone), "profile", True
        )
    if requested_timezone and str(requested_timezone).strip():
        return TimezoneResolution(
            validate_timezone(requested_timezone), "request_header", True
        )
    if default_timezone and str(default_timezone).strip():
        return TimezoneResolution(
            validate_timezone(default_timezone), "default_setting", True
        )
    return TimezoneResolution("UTC", "unknown", False)
