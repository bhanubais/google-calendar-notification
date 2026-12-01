"""Unit tests for the gcallbell CLI commands."""

from pathlib import Path

from google.oauth2.credentials import Credentials

from gcallbell import cli
from gcallbell.chrome_profiles import ChromeProfile
from gcallbell.db import Database
from gcallbell.google_cal import RemoteCalendarInfo
from gcallbell.paths import get_db_path


def _run_cli(args, tmp_path: Path, monkeypatch, inputs=None):
    monkeypatch.setenv("GCALLBELL_HOME", str(tmp_path))
    outputs: list[str] = []
    answers = iter(inputs or [])

    def fake_input(prompt: str) -> str:
        outputs.append(prompt)
        return next(answers, "")

    def fake_output(text: str) -> None:
        outputs.append(text)

    code = cli.main(args, input_fn=fake_input, output_fn=fake_output)
    return code, "\n".join(outputs)


def test_help_and_man_commands(tmp_path, monkeypatch):
    for flag in (["-help"], ["--help"], ["-h"], ["man"]):
        code, out = _run_cli(flag, tmp_path, monkeypatch)
        assert code == 0
        assert "GCALLBELL(1)" in out
        assert "gcallbell unpublish" in out


def test_add_google_calendar_with_chrome_profile_and_auto_publish(tmp_path, monkeypatch):
    monkeypatch.setenv("GCALLBELL_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GCALLBELL_CLIENT_SECRET", "test-client-secret")
    fake_profiles = [
        ChromeProfile(profile_dir="Default", profile_name="Personal", email="me@gmail.com"),
        ChromeProfile(profile_dir="Profile 1", profile_name="Work", email="me@company.com"),
    ]
    monkeypatch.setattr("gcallbell.cli.discover_chrome_profiles", lambda: fake_profiles)

    creds_used = {}

    def fake_auth(
        credentials_path,  # noqa: ARG001
        chrome_profile_dir=None,
        login_hint=None,
        port=0,  # noqa: ARG001
        client_config=None,  # noqa: ARG001
    ):
        creds_used["profile_dir"] = chrome_profile_dir
        creds_used["login_hint"] = login_hint
        creds = Credentials(token="tok", refresh_token="ref", client_id="cid", client_secret="sec")
        return "me@company.com", creds

    monkeypatch.setattr("gcallbell.cli.authenticate_google_account", fake_auth)
    monkeypatch.setattr(
        "gcallbell.cli.list_remote_google_calendars",
        lambda _creds: [
            RemoteCalendarInfo(
                calendar_ref="me@company.com",
                name="Work Meetings",
                description="Company events",
                primary=True,
                default_reminders=[15],
            )
        ],
    )
    monkeypatch.setattr(
        "gcallbell.cli.publish_to_os",
        lambda _root: {
            "task_installed": True,
            "task_message": "Windows scheduled task 'GCallBellWatcher' updated.",
            "watcher_pid": 4321,
            "python_exe": "pythonw.exe",
        },
    )

    # Pick Chrome profile [2] (me@company.com), calendar [1], and accept auto-publish (Enter)
    code, out = _run_cli(["add"], tmp_path, monkeypatch, inputs=["2", "1", ""])
    assert code == 0
    assert creds_used == {"profile_dir": "Profile 1", "login_hint": "me@company.com"}
    assert "Added calendar 'work-meetings'" in out
    assert "Published configuration v1" in out

    # Verify list and show
    code_list, out_list = _run_cli(["list"], tmp_path, monkeypatch)
    assert code_list == 0
    assert "work-meetings" in out_list
    assert "active" in out_list

    code_show, out_show = _run_cli(["show", "work-meetings"], tmp_path, monkeypatch)
    assert code_show == 0
    assert "me@company.com" in out_show
    assert "15 min before" in out_show


def test_parse_selection_indices_and_multi_calendar_add(tmp_path, monkeypatch):
    assert cli._parse_selection_indices("1", 4) == [0]
    assert cli._parse_selection_indices("1, 3-4", 5) == [0, 2, 3]
    assert cli._parse_selection_indices("all", 3) == [0, 1, 2]

    monkeypatch.setenv("GCALLBELL_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GCALLBELL_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr("gcallbell.cli.discover_chrome_profiles", lambda: [])
    monkeypatch.setattr(
        "gcallbell.cli.authenticate_google_account",
        lambda *_a, **_kw: (
            "me@company.com",
            Credentials(token="t", refresh_token="r", client_id="c", client_secret="s"),
        ),
    )
    monkeypatch.setattr(
        "gcallbell.cli.list_remote_google_calendars",
        lambda _creds: [
            RemoteCalendarInfo(
                calendar_ref="cal-1",
                name="Team Sync",
                description="",
                primary=True,
                default_reminders=[10],
            ),
            RemoteCalendarInfo(
                calendar_ref="cal-2",
                name="Team Sync",
                description="Second team",
                primary=False,
                default_reminders=[15],
            ),
            RemoteCalendarInfo(
                calendar_ref="cal-3",
                name="Holidays",
                description="",
                primary=False,
                default_reminders=[],
            ),
        ],
    )

    # Select 1,2 and decline auto-publish ('n')
    code, out = _run_cli(["add"], tmp_path, monkeypatch, inputs=["1,2", "n"])
    assert code == 0
    assert "Added calendar 'team-sync'" in out
    assert "Added calendar 'team-sync-1'" in out
    assert "2 unpublished changes" in out


def test_add_ics_decline_publish_then_remove_and_unpublish(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "gcallbell.cli.fetch_ics_metadata",
        lambda url: ("Team Holidays", "Official holiday feed"),
    )
    monkeypatch.setattr(
        "gcallbell.cli.publish_to_os",
        lambda _root: {
            "task_installed": True,
            "task_message": "Task updated.",
            "watcher_pid": 9999,
            "python_exe": "pythonw.exe",
        },
    )
    monkeypatch.setattr(
        "gcallbell.cli.unpublish_from_os",
        lambda _root, db=None: {
            "process_stopped": True,
            "task_existed": True,
            "task_removed": True,
            "task_message": "Removed Windows scheduled task 'GCallBellWatcher'.",
        },
    )

    # Add .ics and say 'n' to auto-publish prompt
    code, out = _run_cli(
        ["add", "https://example.com/holidays.ics"],
        tmp_path,
        monkeypatch,
        inputs=["n"],
    )
    assert code == 0
    assert "Run 'gcallbell publish'" in out

    with Database(get_db_path(tmp_path)) as db:
        cal = db.get_calendar("team-holidays")
        assert cal is not None
        assert cal.status == "pending_add"

    # Publish explicitly
    code_pub, out_pub = _run_cli(["publish"], tmp_path, monkeypatch)
    assert code_pub == 0
    assert "activated: 1" in out_pub

    # Remove: first cancel ('n'), then confirm ('y') and auto-publish ('y')
    code_cancel, out_cancel = _run_cli(
        ["remove", "team-holidays"], tmp_path, monkeypatch, inputs=["n"]
    )
    assert code_cancel == 0
    assert "Removal cancelled." in out_cancel

    code_rem, out_rem = _run_cli(
        ["remove", "team-holidays"], tmp_path, monkeypatch, inputs=["y", "y"]
    )
    assert code_rem == 0
    assert "Published configuration v2" in out_rem

    # Unpublish cleans OS
    code_unpub, out_unpub = _run_cli(["unpublish"], tmp_path, monkeypatch)
    assert code_unpub == 0
    assert "Stopped running background watcher process." in out_unpub
    assert "Removed Windows scheduled task 'GCallBellWatcher'." in out_unpub


def test_list_columns_suggestions_typo_hint_and_multi_remove(tmp_path, monkeypatch):
    # Empty list shows suggestions
    code_empty, out_empty = _run_cli(["list"], tmp_path, monkeypatch)
    assert code_empty == 0
    assert "Suggestions:" in out_empty
    assert "gcallbell add" in out_empty

    # Bare gcallbell shows compact overview
    code_bare, out_bare = _run_cli([], tmp_path, monkeypatch)
    assert code_bare == 0
    assert "gcallbell -help" in out_bare

    with Database(get_db_path(tmp_path)) as db:
        db.add_calendar(
            calendar_id="work-meetings",
            source_type="google",
            calendar_ref="work@company.com",
            name="Work Meetings",
            description="Team syncs and reviews",
            account_email="bhanu@company.com",
            status="pending_add",
        )
        db.add_calendar(
            calendar_id="holidays",
            source_type="ics",
            calendar_ref="https://example.com/holidays.ics",
            name="Holidays",
            description="",
            status="active",
        )

    code_list, out_list = _run_cli(["list"], tmp_path, monkeypatch)
    assert code_list == 0
    assert "ID" in out_list
    assert "NAME" in out_list
    assert "EMAIL" in out_list
    assert "DESCRIPTION" in out_list
    assert "ADDED" not in out_list
    assert "bhanu@company.com" in out_list
    assert "(ics feed)" in out_list
    assert "Total: 2 calendars (1 active, 1 pending)" in out_list
    assert "Suggestions:" in out_list
    assert "gcallbell publish" in out_list
    assert "gcallbell remove <id>" in out_list

    # Typo on show suggests closest match
    code_typo, out_typo = _run_cli(["show", "work-meeting"], tmp_path, monkeypatch)
    assert code_typo == 1
    assert "Did you mean: work-meetings?" in out_typo

    # Multi-remove removes both calendars in one command
    code_rem, out_rem = _run_cli(
        ["remove", "work-meetings", "holidays", "--yes"],
        tmp_path,
        monkeypatch,
        inputs=["n"],
    )
    assert code_rem == 0
    assert "Removed unpublished calendar 'work-meetings'." in out_rem
    assert "Marked 'holidays' for removal." in out_rem
