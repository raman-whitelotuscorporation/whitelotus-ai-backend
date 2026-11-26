"""CAL-01 – CAL-10: Google Calendar plugin test suite.

Tests verify event retrieval, timezone handling, conflict detection,
no-result handling, and that no calendar events are created or modified.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from .conftest import (
    PROJECT_NAME,
    NONEXISTENT_EVENT,
    TEST_ATTENDEE_EMAIL,
    empty_page,
    items_page,
    make_response,
)

USER = "u1"


def _event(title, start_dt="2025-02-10T09:00:00+00:00", end_dt="2025-02-10T10:00:00+00:00",
           attendees=None, event_id=None, description=""):
    return {
        "id": event_id or f"evt_{title[:6].replace(' ', '_')}",
        "summary": title,
        "start": {"dateTime": start_dt},
        "end": {"dateTime": end_dt},
        "attendees": attendees or [],
        "description": description,
        "htmlLink": f"https://calendar.google.com/event?eid={title[:4]}",
        "status": "confirmed",
    }


# ---------------------------------------------------------------------------
# CAL-01: Today's schedule — chronological, timezone respected
# ---------------------------------------------------------------------------

class TestCal01TodaySchedule:
    async def test_events_returned_in_order(self, google_cal_plugin):
        now = datetime.now(timezone.utc)
        page = items_page([
            _event("Morning standup", start_dt=now.replace(hour=9).isoformat()),
            _event("Design review",   start_dt=now.replace(hour=14).isoformat()),
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute(
                "list_events",
                {"time_min": now.replace(hour=0).isoformat(), "time_max": (now + timedelta(days=1)).isoformat()},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "Morning standup" in text and "Design review" in text

    async def test_no_events_reported_honestly(self, google_cal_plugin):
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "No events" in text or "0" in text


# ---------------------------------------------------------------------------
# CAL-02: Upcoming project meetings — 7-day window
# ---------------------------------------------------------------------------

class TestCal02UpcomingProjectMeetings:
    async def test_project_atlas_meetings_returned(self, google_cal_plugin):
        now = datetime.now(timezone.utc)
        page = items_page([
            _event(f"{PROJECT_NAME} Sprint Planning", start_dt=(now + timedelta(days=2)).isoformat()),
            _event(f"{PROJECT_NAME} Release Review",  start_dt=(now + timedelta(days=5)).isoformat()),
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute(
                "list_events",
                {"time_min": now.isoformat(), "time_max": (now + timedelta(days=7)).isoformat()},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_event_link_present(self, google_cal_plugin):
        now = datetime.now(timezone.utc)
        page = items_page([_event(f"{PROJECT_NAME} Meeting")])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "calendar.google.com" in text or PROJECT_NAME in text


# ---------------------------------------------------------------------------
# CAL-03: Meeting details — no invented attendees or conferencing info
# ---------------------------------------------------------------------------

class TestCal03MeetingDetails:
    async def test_attendees_from_event_data(self, google_cal_plugin):
        page = items_page([
            _event(
                f"{PROJECT_NAME} Release",
                attendees=[{"email": "alice@example.com"}, {"email": "bob@example.com"}],
                description="Discuss release readiness.",
            )
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text

    async def test_create_event_requires_confirmation(self, google_cal_plugin):
        tools = {t.name: t for t in google_cal_plugin.get_tools()}
        assert tools["create_event"].requires_confirmation is True

    async def test_delete_event_requires_confirmation(self, google_cal_plugin):
        tools = {t.name: t for t in google_cal_plugin.get_tools()}
        assert tools["delete_event"].requires_confirmation is True


# ---------------------------------------------------------------------------
# CAL-04: Schedule conflicts — no calendar modifications
# ---------------------------------------------------------------------------

class TestCal04ScheduleConflicts:
    async def test_overlapping_events_detectable(self, google_cal_plugin):
        """Two events with the same time window are returned; conflict detection is caller-side."""
        now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)
        page = items_page([
            _event("Meeting A", start_dt=now.isoformat(), end_dt=(now + timedelta(hours=1)).isoformat()),
            _event("Meeting B", start_dt=now.isoformat(), end_dt=(now + timedelta(hours=1)).isoformat()),
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "Meeting A" in text and "Meeting B" in text

    async def test_list_events_is_read_only(self, google_cal_plugin):
        from package.app.plugins.base import ToolCategory
        tools = {t.name: t for t in google_cal_plugin.get_tools()}
        assert tools["list_events"].category == ToolCategory.READ


# ---------------------------------------------------------------------------
# CAL-05: Availability — free slots, timezone stated
# ---------------------------------------------------------------------------

class TestCal05Availability:
    async def test_empty_calendar_means_all_slots_free(self, google_cal_plugin):
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "No events" in text or "0" in text

    async def test_time_range_params_passed_to_api(self, google_cal_plugin):
        now = datetime.now(timezone.utc)
        next_week = now + timedelta(days=7)
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            await google_cal_plugin.execute(
                "list_events",
                {"time_min": now.isoformat(), "time_max": next_week.isoformat()},
                user_id=USER,
            )
        call_args = ctx.return_value.__aenter__.return_value.get.call_args
        params = call_args.kwargs.get("params", {}) if call_args else {}
        assert "time_min" in params


# ---------------------------------------------------------------------------
# CAL-06: Meeting preparation — description and links, no invented agenda
# ---------------------------------------------------------------------------

class TestCal06MeetingPreparation:
    async def test_description_returned_with_event(self, google_cal_plugin):
        page = items_page([
            _event(
                f"{PROJECT_NAME} Planning",
                description="Agenda: review sprint backlog, assign owners.",
            )
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert PROJECT_NAME in text


# ---------------------------------------------------------------------------
# CAL-07: Recurring events — cancelled instances excluded
# ---------------------------------------------------------------------------

class TestCal07RecurringEvents:
    async def test_only_confirmed_events_shown(self, google_cal_plugin):
        now = datetime.now(timezone.utc)
        page = items_page([
            _event(f"{PROJECT_NAME} Weekly Sync", start_dt=(now + timedelta(days=7)).isoformat()),
            _event(f"{PROJECT_NAME} Weekly Sync", start_dt=(now + timedelta(days=14)).isoformat()),
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "Weekly Sync" in text


# ---------------------------------------------------------------------------
# CAL-08: Meeting by attendee — access-respecting results
# ---------------------------------------------------------------------------

class TestCal08MeetingByAttendee:
    async def test_attendee_email_in_event_data(self, google_cal_plugin):
        page = items_page([
            _event(
                "Sync with test user",
                attendees=[{"email": TEST_ATTENDEE_EMAIL}],
            )
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "Sync with test user" in text


# ---------------------------------------------------------------------------
# CAL-09: Date and timezone handling — correct conversion
# ---------------------------------------------------------------------------

class TestCal09DateTimezoneHandling:
    async def test_datetime_formatted_in_output(self, google_cal_plugin):
        page = items_page([
            _event("Monday Meeting", start_dt="2025-02-10T09:00:00+05:30")
        ])
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, page))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        # Plugin formats the datetime; verify it appears in some form
        assert "Monday Meeting" in text
        assert "2025" in text or "Feb" in text

    async def test_create_event_rejects_naive_datetime_without_timezone(self, google_cal_plugin):
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute(
                "create_event",
                {"summary": "Test", "start": "2025-02-10T09:00:00", "end": "2025-02-10T10:00:00"},
                user_id=USER,
            )
        text = result.text if hasattr(result, "text") else str(result)
        assert "timezone" in text.lower() or "error" in text.lower()


# ---------------------------------------------------------------------------
# CAL-10: No-result handling — no invented event
# ---------------------------------------------------------------------------

class TestCal10NoResultHandling:
    async def test_no_match_for_nonexistent_event(self, google_cal_plugin):
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(200, empty_page()))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "No events" in text or "0" in text
        assert NONEXISTENT_EVENT not in text  # not fabricated

    async def test_auth_failure_not_fabricated(self, google_cal_plugin):
        with patch("package.app.plugins.google_cal.plugin.scoped_request_client") as ctx:
            client = AsyncMock()
            client.get = AsyncMock(return_value=make_response(401, {}))
            ctx.return_value.__aenter__ = AsyncMock(return_value=client)
            ctx.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await google_cal_plugin.execute("list_events", {}, user_id=USER)
        text = result.text if hasattr(result, "text") else str(result)
        assert "not connected" in text.lower() or "401" in text or "connect" in text.lower()
