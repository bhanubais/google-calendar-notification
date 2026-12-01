"""Unit tests for Windows notifier formatting and scheduler OS lifecycle."""

from datetime import datetime, timezone

import pytest

from gcallbell import notifier, open_url, scheduler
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
    monkeypatch.setattr(notifier, "is_protocol_handler_installed", lambda: True)

    event = CalendarEvent(
        event_id="e1",
        calendar_id="work",
        calendar_name="R&D <Core>",
        title='Budget & "Q4" Review',
        start_time=datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc),
        meeting_link="https://meet.google.com/abc?a=1&b=2",
        html_link="https://calendar.google.com/event?eid=1&hl=en",
        chrome_profile_dir="Profile 1",
    )
    notifier.send_event_notification(event, 10)

    assert captured["shown"] is True
    assert "&amp;" in captured["title"]
    assert "&quot;" in captured["title"]
    assert "R&amp;D &lt;Core&gt;" in captured["msg"]
    assert captured["launch"].startswith("gcallbell-open://open?")
    assert len(captured["actions"]) == 2
    assert captured["actions"][0][1].startswith("gcallbell-open://open?")
    assert captured["actions"][1][1].startswith("gcallbell-open://open?")


def test_open_url_protocol_roundtrip_and_safety(monkeypatch):
    wrapped = open_url.build_profile_launch_url(
        "https://calendar.google.com/event?eid=abc",
        "Profile 2",
    )
    profile, target = open_url.parse_profile_launch_url(wrapped)
    assert profile == "Profile 2"
    assert target == "https://calendar.google.com/event?eid=abc"

    with pytest.raises(ValueError):
        open_url.parse_profile_launch_url("gcallbell-open://open?profile=Default&url=file:///C:/cmd.exe")

    opened = []
    monkeypatch.setattr(
        open_url,
        "open_url_in_chrome_profile",
        lambda url, profile_dir=None: opened.append((url, profile_dir)) or True,
    )
    assert open_url.main([wrapped]) == 0
    assert opened == [("https://calendar.google.com/event?eid=abc", "Profile 2")]


def test_publish_and_unpublish_os_commands(tmp_path, monkeypatch):
    reg_store: dict[str, dict[str, str]] = {}

    class FakeKey:
        def __init__(self, subkey: str):
            self.subkey = subkey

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
        def CreateKeyEx(_root, subkey, _res, _access):
            reg_store.setdefault(subkey, {})
            return FakeKey(subkey)

        @staticmethod
        def OpenKey(_root, subkey, _res, _access):
            if subkey not in reg_store:
                raise FileNotFoundError(subkey)
            return FakeKey(subkey)

        @staticmethod
        def SetValueEx(key, name, _res, _type, value):
            reg_store[key.subkey][name] = value

        @staticmethod
        def QueryValueEx(key, name):
            if name not in reg_store.get(key.subkey, {}):
                raise FileNotFoundError(name)
            return (reg_store[key.subkey][name], 1)

        @staticmethod
        def DeleteValue(key, name):
            if name not in reg_store.get(key.subkey, {}):
                raise FileNotFoundError(name)
            del reg_store[key.subkey][name]

        @staticmethod
        def DeleteKey(_root, subkey):
            if subkey not in reg_store:
                raise FileNotFoundError(subkey)
            del reg_store[subkey]

    monkeypatch.setattr(scheduler, "winreg", FakeWinreg)
    monkeypatch.setattr(scheduler, "is_scheduled_task_installed", lambda: False)
    monkeypatch.setattr(scheduler, "start_watcher_background", lambda _root: 5555)
    monkeypatch.setattr(scheduler, "stop_watcher_process", lambda _root: True)

    pub_res = scheduler.publish_to_os(tmp_path)
    assert pub_res["task_installed"] is True
    assert pub_res["watcher_pid"] == 5555
    assert scheduler.is_startup_entry_installed() is True
    assert scheduler.is_protocol_handler_installed() is True

    with Database(tmp_path / "test.db") as db:
        db.set_meta("watcher_pid", "5555")
        unpub_res = scheduler.unpublish_from_os(tmp_path, db=db)
        assert unpub_res["process_stopped"] is True
        assert unpub_res["task_removed"] is True
        assert db.get_meta("watcher_pid") == ""
        assert scheduler.is_startup_entry_installed() is False
        assert scheduler.is_protocol_handler_installed() is False
