"""Unit tests for Windows notifier formatting and scheduler OS lifecycle."""

from datetime import datetime, timezone
from types import SimpleNamespace

from gcallbell import notifier, scheduler
from gcallbell.db import Database
from gcallbell.reminders import CalendarEvent


def test_format_countdown_variants():
    dt = datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)
    assert "Starting now" in notifier.format_countdown(0, dt)
    assert "Starts in 1 minute" in notifier.format_countdown(1, dt)
    assert "Starts in 10 minutes" in notifier.format_countdown(10, dt)
    assert "Starts in 2 hours" in notifier.format_countdown(120, dt)
    assert "Starts in 1h 30m" in notifier.format_countdown(90, dt)


def test_send_event_notification_escapes_xml(monkeypatch):
    captured = {}

    class FakeNotification:
        def __init__(self, app_id, title, msg, duration, launch):
            captured["app_id"] = app_id
            captured["title"] = title
            captured["msg"] = msg
            captured["launch"] = launch
            captured["actions"] = []

        def set_audio(self, sound, loop):  # noqa: ARG002
            pass

        def add_actions(self, label, launch):
            captured["actions"].append((label, launch))

        def show(self):
            captured["shown"] = True

    monkeypatch.setattr(notifier, "Notification", FakeNotification)

    event = CalendarEvent(
        event_id="e1",
        calendar_id="work",
        calendar_name="R&D <Core>",
        title='Budget & "Q4" Review',
        start_time=datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc),
        meeting_link="https://meet.google.com/abc?a=1&b=2",
        html_link="https://calendar.google.com/event?eid=1&hl=en",
    )
    notifier.send_event_notification(event, 10)

    assert captured["shown"] is True
    assert "&amp;" in captured["title"]
    assert "&quot;" in captured["title"]
    assert "R&amp;D &lt;Core&gt;" in captured["msg"]
    assert len(captured["actions"]) == 2


def test_publish_and_unpublish_os_commands(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(scheduler.subprocess, "run", fake_run)
    monkeypatch.setattr(scheduler, "start_watcher_background", lambda _root: 5555)
    monkeypatch.setattr(scheduler, "stop_watcher_process", lambda _root: True)

    pub_res = scheduler.publish_to_os(tmp_path)
    assert pub_res["task_installed"] is True
    assert pub_res["watcher_pid"] == 5555
    assert any(cmd[0] == "schtasks" and "/Create" in cmd for cmd in calls)

    with Database(tmp_path / "test.db") as db:
        db.set_meta("watcher_pid", "5555")
        unpub_res = scheduler.unpublish_from_os(tmp_path, db=db)
        assert unpub_res["process_stopped"] is True
        assert unpub_res["task_removed"] is True
        assert db.get_meta("watcher_pid") == ""
        assert any(cmd[0] == "schtasks" and "/Delete" in cmd for cmd in calls)
