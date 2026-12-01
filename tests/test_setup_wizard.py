"""Unit tests for OAuth client config storage and the guided setup wizard."""

import json

import pytest
from google.oauth2.credentials import Credentials

from gcallbell import cli, setup_wizard
from gcallbell.chrome_profiles import ChromeProfile
from gcallbell.db import Database
from gcallbell.google_cal import (
    RemoteCalendarInfo,
    build_desktop_client_config,
    load_oauth_client_config,
    parse_client_config_json,
    save_oauth_client_config,
)
from gcallbell.paths import get_db_path


def test_oauth_client_config_helpers_and_priority(tmp_path, monkeypatch):
    monkeypatch.delenv("GCALLBELL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GCALLBELL_CLIENT_SECRET", raising=False)

    cfg = build_desktop_client_config("cid-123", "csec-456")
    assert cfg["installed"]["client_id"] == "cid-123"
    assert cfg["installed"]["client_secret"] == "csec-456"

    with pytest.raises(ValueError):
        parse_client_config_json('{"installed": {"client_id": "only-id"}}')

    creds_file = tmp_path / "credentials.json"
    with Database(tmp_path / "test.db") as db:
        assert load_oauth_client_config(db, creds_file) is None

        # File fallback works
        creds_file.write_text(json.dumps(build_desktop_client_config("file-id", "file-sec")), encoding="utf-8")
        loaded_file = load_oauth_client_config(db, creds_file)
        assert loaded_file is not None
        assert loaded_file["installed"]["client_id"] == "file-id"

        # SQLite meta takes precedence over file
        save_oauth_client_config(db, build_desktop_client_config("db-id", "db-sec"))
        loaded_db = load_oauth_client_config(db, creds_file)
        assert loaded_db is not None
        assert loaded_db["installed"]["client_id"] == "db-id"


def test_guided_browser_setup_opens_urls_in_selected_profile_and_saves_json(tmp_path):
    opened: list[tuple[str, str | None]] = []
    profile = ChromeProfile(profile_dir="Profile 1", profile_name="Work", email="me@company.com")

    downloaded_json = tmp_path / "client_secret_123.json"
    downloaded_json.write_text(
        json.dumps(build_desktop_client_config("guided-cid", "guided-csec")),
        encoding="utf-8",
    )

    # Option [1] guided browser -> Enter, Enter -> drag/paste JSON path with quotes
    answers = iter(["1", "", "", f'"{downloaded_json}"'])
    outputs: list[str] = []

    with Database(tmp_path / "test.db") as db:
        result = setup_wizard.run_oauth_setup_wizard(
            db,
            selected_profile=profile,
            input_fn=lambda _p: next(answers),
            output_fn=outputs.append,
            open_url_fn=lambda url, prof_dir: opened.append((url, prof_dir)) or True,
        )
        assert result is not None
        assert result["installed"]["client_id"] == "guided-cid"
        assert [item[0] for item in opened] == [
            setup_wizard.CALENDAR_API_URL,
            setup_wizard.CONSENT_SCREEN_URL,
            setup_wizard.CREDENTIALS_URL,
        ]
        assert all(item[1] == "Profile 1" for item in opened)

        saved = load_oauth_client_config(db)
        assert saved is not None
        assert saved["installed"]["client_secret"] == "guided-csec"


def test_add_auto_triggers_setup_wizard_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.delenv("GCALLBELL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GCALLBELL_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("GCALLBELL_HOME", str(tmp_path))

    fake_profiles = [
        ChromeProfile(profile_dir="Default", profile_name="Personal", email="me@gmail.com"),
    ]
    monkeypatch.setattr("gcallbell.cli.discover_chrome_profiles", lambda: fake_profiles)

    auth_configs = []

    def fake_auth(
        credentials_path,  # noqa: ARG001
        chrome_profile_dir=None,  # noqa: ARG001
        login_hint=None,  # noqa: ARG001
        port=0,  # noqa: ARG001
        client_config=None,
    ):
        auth_configs.append(client_config)
        creds = Credentials(token="tok", refresh_token="ref", client_id="cid", client_secret="sec")
        return "me@gmail.com", creds

    monkeypatch.setattr("gcallbell.cli.authenticate_google_account", fake_auth)
    monkeypatch.setattr(
        "gcallbell.cli.list_remote_google_calendars",
        lambda _creds: [
            RemoteCalendarInfo(
                calendar_ref="me@gmail.com",
                name="Personal",
                description="",
                primary=True,
                default_reminders=[10],
            )
        ],
    )

    # Flow:
    # 1. Pick Chrome profile [1]
    # 2. Setup auto-launches -> pick [2] paste Client ID & Secret
    # 3. Paste Client ID -> "pasted-cid"
    # 4. Paste Client Secret -> "pasted-sec"
    # 5. Pick calendar [1]
    # 6. Decline auto-publish -> "n"
    answers = iter(["1", "2", "pasted-cid", "pasted-sec", "1", "n"])
    outputs: list[str] = []

    code = cli.main(
        ["add"],
        input_fn=lambda _p: next(answers),
        output_fn=outputs.append,
    )
    assert code == 0
    assert len(auth_configs) == 1
    assert auth_configs[0]["installed"]["client_id"] == "pasted-cid"

    with Database(get_db_path(tmp_path)) as db:
        assert db.get_calendar("personal") is not None
        assert load_oauth_client_config(db)["installed"]["client_id"] == "pasted-cid"


def test_setup_command_prompts_to_add_calendars_and_handles_ps_drag_path(tmp_path, monkeypatch):
    monkeypatch.delenv("GCALLBELL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GCALLBELL_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("GCALLBELL_HOME", str(tmp_path))

    downloaded_json = tmp_path / "client_secret.json"
    downloaded_json.write_text(
        json.dumps(build_desktop_client_config("drag-cid-123456789", "drag-csec")),
        encoding="utf-8",
    )

    # Run `gcallbell setup`, choose [3] import JSON, drag path with PowerShell `& '...'` prefix,
    # then say 'n' to "Would you like to add your Google Calendars now?"
    answers = iter(["3", f"& '{downloaded_json}'", "n"])
    outputs: list[str] = []

    code = cli.main(
        ["setup"],
        input_fn=lambda p: (outputs.append(p), next(answers))[1],
        output_fn=outputs.append,
    )
    joined = "\n".join(outputs)
    assert code == 0
    assert "Google OAuth setup complete!" in joined
    assert "Next step: run 'gcallbell add'" in joined

    with Database(get_db_path(tmp_path)) as db:
        saved = load_oauth_client_config(db)
        assert saved is not None
        assert saved["installed"]["client_id"] == "drag-cid-123456789"
