"""Unit tests for reminder extraction, ICS parsing, and watcher polling."""

from datetime import datetime, timedelta, timezone

from gcallbell.db import CalendarRecord, Database
from gcallbell.google_cal import parse_ics_events
from gcallbell.reminders import (
    CalendarEvent,
    extract_google_reminder_minutes,
    find_due_reminders,
)
from gcallbell.watcher import Watcher


def test_extract_google_reminder_minutes_priorities():
    # 1. Uses calendar defaults when useDefault is True
    assert extract_google_reminder_minutes(
        {"reminders": {"useDefault": True}},
        calendar_default_reminders=[30, 10],
    ) == [30, 10]

    # 2. Uses event popup overrides when useDefault is False (ignores email)
    assert extract_google_reminder_minutes(
        {
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "email", "minutes": 60},
                    {"method": "popup", "minutes": 15},
                    {"method": "popup", "minutes": 5},
                ],
            }
        },
        calendar_default_reminders=[30],
    ) == [15, 5]

    # 3. Falls back to 10 minutes when no popup reminders are present
    assert extract_google_reminder_minutes(
        {"reminders": {"useDefault": False, "overrides": [{"method": "email", "minutes": 60}]}},
        calendar_default_reminders=[],
        fallback_minutes=10,
    ) == [10]

    # 4. All-day events without explicit popup reminders do not trigger 10-min fallback
    assert (
        extract_google_reminder_minutes(
            {"reminders": {"useDefault": True}},
            calendar_default_reminders=[],
            is_all_day=True,
        )
        == []
    )


def test_find_due_reminders_and_sleep_catchup():
    tz = timezone.utc
    start = datetime(2026, 12, 1, 15, 0, tzinfo=tz)
    event = CalendarEvent(
        event_id="e1",
        calendar_id="work",
        calendar_name="Work",
        title="Sprint Planning",
        start_time=start,
        reminder_minutes=[30, 10, 0],
    )

    # 11 minutes before: 30m expired (19m past 14:30 > 15m grace), 10m not due yet
    assert find_due_reminders([event], start - timedelta(minutes=11)) == []

    # 10 minutes before: 10m reminder is due
    due_10 = find_due_reminders([event], start - timedelta(minutes=10))
    assert due_10 == [(event, 10)]

    # 4 minutes before (wake from sleep catch-up within 15m grace): still due
    due_catchup = find_due_reminders([event], start - timedelta(minutes=4))
    assert due_catchup == [(event, 10)]

    # At start time: 0m reminder is due (10m expired because now >= start_time)
    due_start = find_due_reminders([event], start)
    assert due_start == [(event, 0)]


def test_parse_ics_events_with_valarm_and_fallback():
    tz = timezone.utc
    now = datetime(2026, 12, 1, 10, 0, tzinfo=tz)
    ics_content = (
        b"BEGIN:VCALENDAR\r\n"
        b"VERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\n"
        b"UID:ics-evt-1\r\n"
        b"SUMMARY:Coffee Chat\r\n"
        b"DTSTART:20261201T110000Z\r\n"
        b"DTEND:20261201T113000Z\r\n"
        b"BEGIN:VALARM\r\n"
        b"ACTION:DISPLAY\r\n"
        b"TRIGGER:-PT15M\r\n"
        b"END:VALARM\r\n"
        b"END:VEVENT\r\n"
        b"BEGIN:VEVENT\r\n"
        b"UID:ics-evt-2\r\n"
        b"SUMMARY:No Alarm Event\r\n"
        b"DTSTART:20261201T120000Z\r\n"
        b"END:VEVENT\r\n"
        b"END:VCALENDAR\r\n"
    )
    cal = CalendarRecord(
        id="public-cal",
        source_type="ics",
        account_email=None,
        calendar_ref="https://example.com/cal.ics",
        name="Public Cal",
        description="",
        default_reminders=[],
        fallback_minutes=10,
        status="active",
        added_at=now.isoformat(),
        last_checked_at=None,
    )
    events = parse_ics_events(ics_content, cal, now, lookahead_hours=24)
    assert len(events) == 2
    assert events[0].title == "Coffee Chat"
    assert events[0].reminder_minutes == [15]
    assert events[1].title == "No Alarm Event"
    assert events[1].reminder_minutes == [10]


def test_watcher_run_once_deduplicates_and_reloads_on_publish(tmp_path):
    tz = timezone.utc
    now = datetime(2026, 12, 1, 9, 50, tzinfo=tz)
    event_start = datetime(2026, 12, 1, 10, 0, tzinfo=tz)

    with Database(tmp_path / "test.db") as db:
        db.add_calendar(
            calendar_id="work",
            source_type="google",
            calendar_ref="work@gmail.com",
            name="Work",
            account_email="work@gmail.com",
        )
        db.publish_changes()

        sent: list[tuple[str, int]] = []
        fetch_calls = 0

        def fake_fetcher(cal, _now, _hours):
            nonlocal fetch_calls
            fetch_calls += 1
            return (
                [
                    CalendarEvent(
                        event_id="ev-1",
                        calendar_id=cal.id,
                        calendar_name=cal.name,
                        title="Standup",
                        start_time=event_start,
                        reminder_minutes=[10],
                    )
                ],
                [10],
            )

        watcher = Watcher(
            db=db,
            notifier=lambda ev, mins: sent.append((ev.event_id, mins)),
            fetcher=fake_fetcher,
            sync_interval_seconds=300,
        )

        # First cycle syncs and notifies once
        assert watcher.run_once(now=now, monotonic_now=100.0) == 1
        assert sent == [("ev-1", 10)]
        assert fetch_calls == 1

        # Second cycle 1 minute later uses cache and does NOT duplicate
        assert watcher.run_once(now=now + timedelta(minutes=1), monotonic_now=160.0) == 0
        assert sent == [("ev-1", 10)]
        assert fetch_calls == 1

        # Publishing a config change forces an immediate re-sync on next cycle
        db.publish_changes()
        watcher.run_once(now=now + timedelta(minutes=2), monotonic_now=170.0)
        assert fetch_calls == 2
