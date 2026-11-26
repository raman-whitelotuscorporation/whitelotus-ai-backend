from __future__ import annotations

from datetime import datetime, timezone

import pytest

from package.app.agent.time_service import resolve_relative_window, validate_time_range


@pytest.mark.parametrize(
    ("phrase", "zone", "now", "start", "end"),
    [
        ("day before yesterday", "Asia/Kolkata", datetime(2026, 10, 13, 6, tzinfo=timezone.utc), "2026-10-11T00:00:00+05:30", "2026-10-12T00:00:00+05:30"),
        ("in three days", "Asia/Kolkata", datetime(2026, 10, 13, 6, tzinfo=timezone.utc), "2026-10-16T00:00:00+05:30", "2026-10-17T00:00:00+05:30"),
        ("2 days ago", "Europe/Berlin", datetime(2026, 10, 13, 10, tzinfo=timezone.utc), "2026-10-11T00:00:00+02:00", "2026-10-12T00:00:00+02:00"),
        ("agle 3 din", "Asia/Kolkata", datetime(2026, 10, 13, 6, tzinfo=timezone.utc), "2026-10-13T00:00:00+05:30", "2026-10-16T00:00:00+05:30"),
        ("pichhle 3 din", "Asia/Kolkata", datetime(2026, 10, 13, 6, tzinfo=timezone.utc), "2026-10-11T00:00:00+05:30", "2026-10-14T00:00:00+05:30"),
        ("week before last", "America/New_York", datetime(2026, 10, 13, 15, tzinfo=timezone.utc), "2026-09-28T00:00:00-04:00", "2026-10-05T00:00:00-04:00"),
        ("month before last", "Asia/Kolkata", datetime(2026, 10, 13, 6, tzinfo=timezone.utc), "2026-08-01T00:00:00+05:30", "2026-09-01T00:00:00+05:30"),
        ("last quarter", "Europe/Berlin", datetime(2026, 10, 13, 10, tzinfo=timezone.utc), "2026-07-01T00:00:00+02:00", "2026-10-01T00:00:00+02:00"),
    ],
)
def test_relative_date_golden_boundaries(phrase, zone, now, start, end):
    result = resolve_relative_window(phrase, zone, now=now)
    assert result.start.isoformat() == start
    assert result.end.isoformat() == end
    assert result.start < result.end


def test_dst_fall_back_local_day_is_25_hours_and_midnight_boundaries_are_local():
    now = datetime(2026, 10, 31, 16, 0, tzinfo=timezone.utc)  # noon before NY fall-back
    result = resolve_relative_window("tomorrow", "America/New_York", now=now)
    assert result.start.isoformat() == "2026-11-01T00:00:00-04:00"
    assert result.end.isoformat() == "2026-11-02T00:00:00-05:00"
    assert (result.end.astimezone(timezone.utc) - result.start.astimezone(timezone.utc)).total_seconds() == 25 * 3600


def test_dst_spring_forward_local_day_is_23_hours():
    now = datetime(2026, 3, 7, 17, 15, tzinfo=timezone.utc)
    result = resolve_relative_window("tomorrow", "America/New_York", now=now)
    assert result.start.isoformat() == "2026-03-08T00:00:00-05:00"
    assert result.end.isoformat() == "2026-03-09T00:00:00-04:00"
    assert (result.end.astimezone(timezone.utc) - result.start.astimezone(timezone.utc)).total_seconds() == 23 * 3600


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "Europe/Berlin"])
def test_aaj_and_week_boundaries_are_zone_aware(zone):
    now = datetime(2026, 10, 13, 23, 45, tzinfo=timezone.utc)
    today = resolve_relative_window("aaj", zone, now=now)
    assert today.start.tzinfo is not None and today.end.tzinfo is not None
    assert today.start.date() == today.start.astimezone(today.end.tzinfo).date()
    week = resolve_relative_window("agle hafte", zone, now=now, week_starts_monday=True)
    assert week.start.weekday() == 0
    assert (week.end.date() - week.start.date()).days == 7


def test_week_start_rule_is_configurable():
    now = datetime(2026, 10, 14, 12, tzinfo=timezone.utc)  # Wednesday
    monday = resolve_relative_window("this week", "UTC", now=now, week_starts_monday=True)
    sunday = resolve_relative_window("this week", "UTC", now=now, week_starts_monday=False)
    assert monday.start.date().isoformat() == "2026-10-12"
    assert sunday.start.date().isoformat() == "2026-10-11"


def test_reversed_and_naive_ranges_fail_clearly():
    with pytest.raises(ValueError, match="after the start"):
        validate_time_range(datetime(2026, 10, 15, tzinfo=timezone.utc), datetime(2026, 10, 14, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="timezone-aware"):
        validate_time_range(datetime(2026, 10, 14), datetime(2026, 10, 15))


def test_unsupported_relative_expression_requests_clarification_language():
    with pytest.raises(ValueError, match="Ask for an explicit date range"):
        resolve_relative_window("sometime after the holiday", "Asia/Kolkata", now=datetime(2026, 10, 13, tzinfo=timezone.utc))


def test_calendar_empty_range_has_scope_correct_wording():
    from package.app.plugins.google_cal.plugin import GoogleCalPlugin

    response = GoogleCalPlugin._format_page(
        {"items": [], "total_known": 0, "truncated": False},
        ["No events found in the requested time range."],
    )
    assert "No events found in the requested time range." in response
    assert "No upcoming events" not in response


@pytest.mark.asyncio
async def test_calendar_create_does_not_assume_utc_for_naive_datetimes(monkeypatch):
    from package.app.plugins.google_cal import plugin as calendar_module
    from package.app.plugins.google_cal.plugin import GoogleCalPlugin

    calls = []

    class Response:
        status_code = 201

        @staticmethod
        def json():
            return {"summary": "Timezone test", "id": "event-from-fake"}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, *, headers=None, json=None):
            calls.append({"url": url, "json": json})
            return Response()

    monkeypatch.setattr(calendar_module.httpx, "AsyncClient", lambda **_kwargs: FakeClient())
    plugin = GoogleCalPlugin()
    missing_zone = await plugin.execute(
        "create_event",
        {"summary": "Timezone test", "start": "2026-11-01T01:30:00", "end": "2026-11-01T02:30:00"},
        user_id="test-user",
    )
    assert missing_zone.status == "error"
    assert "provide your IANA timezone" in missing_zone.text
    assert calls == []

    created = await plugin.execute(
        "create_event",
        {
            "summary": "Timezone test", "start": "2026-11-01T01:30:00", "end": "2026-11-01T02:30:00",
            "timezone": "America/New_York",
        },
        user_id="test-user",
    )
    assert created.status == "ok"
    assert "Event created" in created.text
    assert calls[0]["json"]["start"] == {"dateTime": "2026-11-01T01:30:00", "timeZone": "America/New_York"}
    assert calls[0]["json"]["end"] == {"dateTime": "2026-11-01T02:30:00", "timeZone": "America/New_York"}
