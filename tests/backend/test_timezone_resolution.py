from __future__ import annotations
from datetime import datetime, timezone

import pytest

from sharedlib.timezones import resolve_timezone, validate_timezone
from package.app.agent.time_service import resolve_relative_window


def test_timezone_resolution_uses_confirmed_profile_before_header_and_default():
    result = resolve_timezone(
        profile_timezone="Asia/Calcutta",
        profile_confirmed=True,
        requested_timezone="US/Eastern",
        default_timezone="Europe/Kiev",
    )
    assert (result.timezone, result.source, result.confirmed) == (
        "Asia/Kolkata", "profile", True
    )


def test_timezone_resolution_uses_validated_header_before_configured_default():
    result = resolve_timezone(
        requested_timezone="US/Eastern",
        default_timezone="Europe/Kiev",
    )
    assert (result.timezone, result.source, result.confirmed) == (
        "America/New_York", "request_header", True
    )


def test_timezone_resolution_uses_configured_default_when_profile_and_header_unknown():
    result = resolve_timezone(default_timezone="Europe/Kiev")
    assert (result.timezone, result.source, result.confirmed) == (
        "Europe/Kyiv", "default_setting", True
    )


def test_legacy_unconfirmed_utc_is_unknown_not_confirmed_profile_timezone():
    result = resolve_timezone(profile_timezone="UTC", profile_confirmed=False)
    assert (result.timezone, result.source, result.confirmed) == (
        "UTC", "unknown", False
    )


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("Asia/Calcutta", "Asia/Kolkata"),
        ("US/Eastern", "America/New_York"),
        ("Europe/Kiev", "Europe/Kyiv"),
    ],
)
def test_common_iana_aliases_are_normalized(alias, canonical):
    assert validate_timezone(alias) == canonical


def test_invalid_timezone_is_rejected_by_validator():
    with pytest.raises(ValueError, match="Invalid timezone"):
        validate_timezone("Not/AZone")


def _utc_duration_hours(window) -> float:
    return (
        window.end.astimezone(timezone.utc)
        - window.start.astimezone(timezone.utc)
    ).total_seconds() / 3600


def test_new_york_spring_dst_day_is_23_hours_in_utc():
    window = resolve_relative_window(
        "today", "America/New_York",
        now=datetime.fromisoformat("2026-03-08T12:00:00-04:00"),
    )
    assert _utc_duration_hours(window) == 23


def test_new_york_fall_dst_day_is_25_hours_in_utc():
    window = resolve_relative_window(
        "today", "America/New_York",
        now=datetime.fromisoformat("2026-11-01T12:00:00-05:00"),
    )
    assert _utc_duration_hours(window) == 25


def test_local_midnight_rollover_uses_user_timezone():
    now = datetime.fromisoformat("2026-10-15T18:00:00+00:00")
    window = resolve_relative_window("tomorrow", "Asia/Kolkata", now=now)
    assert window.start.isoformat() == "2026-10-16T00:00:00+05:30"
    assert window.end.isoformat() == "2026-10-17T00:00:00+05:30"


def test_invalid_timezone_is_rejected_before_calendar_write_plan(monkeypatch):
    pytest.importorskip("langchain_core")
    from package.app.agent.planner import IntentPlan, PlanTask, build_execution_plan

    plan = IntentPlan(
        intent="plugin_query",
        operation="create",
        sources=["google_cal"],
        confidence=0.95,
        tasks=[PlanTask(
            task_id="calendar-write",
            source="google_cal",
            tool_id="google_cal.create_event",
            arguments={
                "summary": "Planning test",
                "start": "2026-10-16T15:00:00",
                "end": "2026-10-16T16:00:00",
            },
        )],
    )
    result = build_execution_plan(
        plan, [], "Not/AZone", timezone_confirmed=True,
    )
    assert "Invalid timezone" in (result.clarification or "")
    assert result.steps == ()


def test_unknown_timezone_calendar_write_has_no_draft(monkeypatch):
    pytest.importorskip("langchain_core")
    from package.app.agent.planner import IntentPlan, PlanTask, build_execution_plan

    plan = IntentPlan(
        intent="plugin_query",
        operation="create",
        sources=["google_cal"],
        confidence=0.95,
        tasks=[PlanTask(
            task_id="calendar-write",
            source="google_cal",
            tool_id="google_cal.create_event",
            arguments={
                "summary": "Planning test",
                "start": "2026-10-16T15:00:00",
                "end": "2026-10-16T16:00:00",
            },
        )],
    )
    result = build_execution_plan(
        plan, [], "UTC", timezone_confirmed=False,
    )
    assert "I need your timezone" in (result.clarification or "")
    assert result.steps == ()
