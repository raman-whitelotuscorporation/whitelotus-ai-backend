"""Regression tests for explicit calendar dates emitted by the semantic planner."""
from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import sys
import types

# In this source archive, sharedlib is a sibling package and is not included.
# Only stub its timezone normalization function for these isolated pure date tests.
if importlib.util.find_spec("sharedlib") is None:
    _sharedlib = types.ModuleType("sharedlib")
    _sharedlib.__path__ = []
    _timezones = types.ModuleType("sharedlib.timezones")
    _timezones.normalize_timezone = lambda value: value or "UTC"
    sys.modules.setdefault("sharedlib", _sharedlib)
    sys.modules.setdefault("sharedlib.timezones", _timezones)

import pytest
from package.app.agent.time_service import resolve_relative_window


def _now() -> datetime:
    return datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)


def test_iso_single_date_is_resolved_as_one_inclusive_calendar_day() -> None:
    window = resolve_relative_window("2026-10-23", "Asia/Kolkata", now=_now())
    assert window.start.isoformat() == "2026-10-23T00:00:00+05:30"
    assert window.end.isoformat() == "2026-10-24T00:00:00+05:30"


def test_iso_range_is_resolved_with_inclusive_end_date() -> None:
    window = resolve_relative_window("2026-10-01 to 2026-10-15", "Asia/Kolkata", now=_now())
    assert window.start.date().isoformat() == "2026-10-01"
    assert window.end.date().isoformat() == "2026-10-16"


def test_named_date_range_supports_month_names_and_ordinals() -> None:
    window = resolve_relative_window("between October 1st, 2026 and October 15th, 2026", "UTC", now=_now())
    assert window.start.date().isoformat() == "2026-10-01"
    assert window.end.date().isoformat() == "2026-10-16"


def test_date_range_with_end_before_start_is_rejected() -> None:
    with pytest.raises(ValueError, match="end date"):
        resolve_relative_window("2026-10-15 to 2026-10-01", "UTC", now=_now())


def test_existing_relative_day_resolution_is_unchanged() -> None:
    window = resolve_relative_window("yesterday", "UTC", now=_now())
    assert window.start.date().isoformat() == "2026-10-22"
    assert window.end.date().isoformat() == "2026-10-23"
