"""Unit tests for Chrome profile discovery and targeted browser launch."""

import json

from gcallbell.chrome_profiles import (
    discover_chrome_profiles,
    open_url_in_chrome_profile,
)


def test_discover_chrome_profiles_parses_and_sorts(tmp_path):
    local_state = tmp_path / "Local State"
    payload = {
        "profile": {
            "info_cache": {
                "Profile 2": {
                    "name": "Side Project",
                    "user_name": "",
                },
                "Profile 1": {
                    "name": "Work",
                    "user_name": "bhanu@company.com",
                    "gaia_name": "Bhanu",
                },
                "Default": {
                    "name": "Personal",
                    "user_name": "bhanu@gmail.com",
                    "gaia_name": "Bhanu Personal",
                },
            }
        }
    }
    local_state.write_text(json.dumps(payload), encoding="utf-8")

    profiles = discover_chrome_profiles(local_state)
    assert [p.profile_dir for p in profiles] == ["Default", "Profile 1", "Profile 2"]
    assert profiles[0].email == "bhanu@gmail.com"
    assert profiles[1].profile_name == "Work"
    assert profiles[2].email == ""


def test_discover_chrome_profiles_handles_missing_or_corrupt_file(tmp_path):
    assert discover_chrome_profiles(tmp_path / "does-not-exist") == []
    bad = tmp_path / "Local State"
    bad.write_text("{not valid json", encoding="utf-8")
    assert discover_chrome_profiles(bad) == []


def test_open_url_in_chrome_profile_uses_profile_flag(tmp_path, monkeypatch):
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("", encoding="utf-8")

    launched = []

    def fake_popen(cmd, **_kwargs):
        launched.append(cmd)
        return None

    monkeypatch.setattr("gcallbell.chrome_profiles.subprocess.Popen", fake_popen)

    used_chrome = open_url_in_chrome_profile(
        "https://accounts.google.com/o/oauth2/auth",
        profile_dir="Profile 1",
        chrome_exe=fake_chrome,
    )
    assert used_chrome is True
    assert launched == [
        [
            str(fake_chrome),
            "--profile-directory=Profile 1",
            "https://accounts.google.com/o/oauth2/auth",
        ]
    ]
