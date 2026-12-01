"""Unit tests for the SQLite storage layer."""

from datetime import datetime, timedelta, timezone

import pytest

from gcallbell.db import Database


def test_accounts_upsert_and_lookup(tmp_path):
    with Database(tmp_path / "test.db") as db:
        db.upsert_account(
            email="alice@company.com",
            token_json='{"token": "abc"}',
            chrome_profile_dir="Profile 1",
            chrome_profile_name="Work",
        )
        acct = db.get_account("ALICE@company.com")
        assert acct is not None
        assert acct.email == "alice@company.com"
        assert acct.chrome_profile_dir == "Profile 1"

        db.upsert_account(email="alice@company.com", token_json='{"token": "xyz"}')
        updated = db.get_account("alice@company.com")
        assert updated is not None
        assert updated.token_json == '{"token": "xyz"}'
        assert updated.chrome_profile_dir == "Profile 1"


def test_calendar_staging_and_publish_lifecycle(tmp_path):
    with Database(tmp_path / "test.db") as db:
        cal = db.add_calendar(
            calendar_id="work-meetings",
            source_type="google",
            calendar_ref="work@group.calendar.google.com",
            name="Work Meetings",
            description="Daily standups",
            account_email="alice@company.com",
            default_reminders=[15, 5],
        )
        assert cal.status == "pending_add"
        assert db.count_pending_changes() == 1
        assert db.list_calendars(active_only=True) == []

        activated, removed, ver = db.publish_changes()
        assert (activated, removed, ver) == (1, 0, 1)
        assert db.count_pending_changes() == 0
        active = db.list_calendars(active_only=True)
        assert len(active) == 1
        assert active[0].default_reminders == [15, 5]

        outcome = db.mark_calendar_for_removal("work-meetings")
        assert outcome == "pending_remove"
        assert db.count_pending_changes() == 1

        activated2, removed2, ver2 = db.publish_changes()
        assert (activated2, removed2, ver2) == (0, 1, 2)
        assert db.get_calendar("work-meetings") is None


def test_removing_unpublished_calendar_deletes_immediately(tmp_path):
    with Database(tmp_path / "test.db") as db:
        db.add_calendar(
            calendar_id="temp-cal",
            source_type="ics",
            calendar_ref="https://example.com/cal.ics",
            name="Temp",
        )
        assert db.mark_calendar_for_removal("temp-cal") == "deleted"
        assert db.get_calendar("temp-cal") is None
        assert db.count_pending_changes() == 0

        with pytest.raises(KeyError):
            db.mark_calendar_for_removal("missing")


def test_notification_deduplication_and_pruning(tmp_path):
    with Database(tmp_path / "test.db") as db:
        assert not db.was_notified("work", "evt1", "2026-12-01T10:00:00+00:00", 10)
        db.record_notification("work", "evt1", "2026-12-01T10:00:00+00:00", 10)
        assert db.was_notified("work", "evt1", "2026-12-01T10:00:00+00:00", 10)
        assert not db.was_notified("work", "evt1", "2026-12-01T10:00:00+00:00", 5)

        # Simulate old entry for pruning
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        with db.conn:
            db.conn.execute(
                "UPDATE notified_events SET notified_at = ? WHERE event_id = 'evt1'",
                (old_ts,),
            )
        pruned = db.prune_old_notifications(older_than_days=30)
        assert pruned == 1
        assert not db.was_notified("work", "evt1", "2026-12-01T10:00:00+00:00", 10)
