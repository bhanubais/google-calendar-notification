"""Unit tests for Windows notifier formatting and scheduler OS lifecycle."""

from datetime import datetime, timezone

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
    reg_store = {}

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    class FakeWinreg:
        HKEY_CURRENT_USER = object()
        KEY_READ = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1

        @staticmethod
        def CreateKeyEx(_root, _subkey, _res, _access):
            return FakeKey()

        @staticmethod
        def OpenKey(_root, _subkey, _res, _access):
            return FakeKey()

        @staticmethod
        def SetValueEx(_key, name, _res, _type, value):
            reg_store[name] = value

        @staticmethod
        def QueryValueEx(_key, name):
            if name not in reg_store:
                raise FileNotFoundError(name)
            return (reg_store[name], 1)

        @staticmethod
        def DeleteValue(_key, name):
            if name not in reg_store:
                raise FileNotFoundError(name)
            del reg_store[name]

    monkeypatch.setattr(scheduler, "winreg", FakeWinreg)
    monkeypatch.setattr(scheduler, "is_scheduled_task_installed", lambda: False)
    monkeypatch.setattr(scheduler, "start_watcher_background", lambda _root: 5555)
    monkeypatch.setattr(scheduler, "stop_watcher_process", lambda _root: True)

    pub_res = scheduler.publish_to_os(tmp_path)
    assert pub_res["task_installed"] is True
    assert pub_res["watcher_pid"] == 5555
    assert scheduler.TASK_NAME in reg_store
    assert scheduler.is_startup_entry_installed() is True

    with Database(tmp_path / "test.db") as db:
        db.set_meta("watcher_pid", "5555")
        unpub_res = scheduler.unpublish_from_os(tmp_path, db=db)
        assert unpub_res["process_stopped"] is True
        assert unpub_res["task_removed"] is True
        assert db.get_meta("watcher_pid") == ""
        assert scheduler.TASK_NAME not in reg_store
