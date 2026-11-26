from __future__ import annotations

from datetime import datetime, timezone
import pytest
from package.app.agent.time_service import resolve_relative_window, validate_time_range


def test_hinglish_tomorrow_resolves_in_requested_timezone():
    now = datetime(2026, 10, 13, 6, 0, tzinfo=timezone.utc)
    window = resolve_relative_window("kal", "Asia/Kolkata", now=now)
    assert window.start.isoformat() == "2026-10-14T00:00:00+05:30"
    assert window.end.isoformat() == "2026-10-15T00:00:00+05:30"

def test_parso_and_last_month_boundaries():
    now = datetime(2026, 10, 13, 6, 0, tzinfo=timezone.utc)
    assert resolve_relative_window("parso", "Asia/Kolkata", now=now).start.day == 15
    last_month = resolve_relative_window("pichhle mahine", "Asia/Kolkata", now=now)
    assert (last_month.start.year, last_month.start.month, last_month.start.day) == (2026, 9, 1)
    assert (last_month.end.year, last_month.end.month, last_month.end.day) == (2026, 10, 1)

def test_next_week_crosses_dst_with_correct_local_offsets():
    # In New York, daylight saving starts on 2026-03-08.
    now = datetime(2026, 3, 7, 17, 15, tzinfo=timezone.utc)
    window = resolve_relative_window("tomorrow", "America/New_York", now=now)
    assert window.start.isoformat() == "2026-03-08T00:00:00-05:00"
    assert window.end.isoformat() == "2026-03-09T00:00:00-04:00"

def test_unknown_expression_and_reversed_range_are_rejected():
    with pytest.raises(ValueError, match="Unsupported relative-date"):
        resolve_relative_window("sometime soon", "UTC", now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="after the start"):
        validate_time_range(datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 1, tzinfo=timezone.utc))
