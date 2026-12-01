"""Interactive guided Google Cloud OAuth setup wizard for gcallbell."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from gcallbell.chrome_profiles import (
    ChromeProfile,
    discover_chrome_profiles,
    open_url_in_chrome_profile,
)
from gcallbell.db import Database
from gcallbell.google_cal import (
    build_desktop_client_config,
    parse_client_config_json,
    save_oauth_client_config,
)

CALENDAR_API_URL = "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
CONSENT_SCREEN_URL = "https://console.cloud.google.com/auth/audience"
CREDENTIALS_URL = "https://console.cloud.google.com/apis/credentials"

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]
BrowserOpenFn = Callable[[str, str | None], bool]


def _default_open_url(url: str, profile_dir: str | None = None) -> bool:
    return open_url_in_chrome_profile(url, profile_dir=profile_dir)


def _clean_dragged_path(raw: str) -> str:
    """Normalize a file path pasted or dragged into a Windows terminal."""
    text = raw.strip()
    if text.startswith("& "):
        text = text[2:].strip()
    text = text.strip('"').strip("'")
    if text.lower().startswith("file:///"):
        text = text[8:].replace("/", "\\")
    return text


def _prompt_json_file(
    input_fn: InputFn,
    output_fn: OutputFn,
    initial_hint: str | None = None,
) -> dict[str, Any] | None:
    raw = initial_hint
    while True:
        if raw is None:
            raw = input_fn("Enter path to downloaded JSON file (or leave blank to cancel): ")
        cleaned = _clean_dragged_path(raw)
        raw = None
        if not cleaned:
            output_fn("Setup cancelled.")
            return None
        path = Path(cleaned).expanduser()
        if not path.is_file():
            output_fn(f"Error: File not found: {path}")
            continue
        try:
            config = parse_client_config_json(path.read_text(encoding="utf-8"))
            output_fn(f"Loaded OAuth client file: {path.name}")
            return config
        except Exception as exc:
            output_fn(f"Error reading OAuth client JSON: {exc}")
            continue


def _prompt_client_id_and_secret(
    input_fn: InputFn,
    output_fn: OutputFn,
) -> dict[str, Any] | None:
    client_id = input_fn("Paste Google OAuth Client ID: ").strip()
    if not client_id:
        output_fn("Setup cancelled (empty Client ID).")
        return None
    client_secret = input_fn("Paste Google OAuth Client Secret: ").strip()
    if not client_secret:
        output_fn("Setup cancelled (empty Client Secret).")
        return None
    try:
        return build_desktop_client_config(client_id, client_secret)
    except ValueError as exc:
        output_fn(f"Error: {exc}")
        return None


def _pick_profile_if_needed(
    selected_profile: ChromeProfile | None,
    profiles_override: list[ChromeProfile] | None,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> ChromeProfile | None:
    if selected_profile is not None:
        return selected_profile
    profiles = (
        profiles_override
        if profiles_override is not None
        else discover_chrome_profiles()
    )
    if not profiles:
        return None

    output_fn("\nSelect which Chrome profile to open Google Cloud Console in:")
    for idx, prof in enumerate(profiles, start=1):
        output_fn(f"  [{idx}] {prof.display_label()}")
    fallback_idx = len(profiles) + 1
    output_fn(f"  [{fallback_idx}] Default system browser")

    while True:
        raw = input_fn(f"Enter choice [1-{fallback_idx}]: ").strip()
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(profiles):
                return profiles[num - 1]
            if num == fallback_idx:
                return None
        output_fn(f"Please enter a number between 1 and {fallback_idx}.")


def run_oauth_setup_wizard(
    db: Database,
    selected_profile: ChromeProfile | None = None,
    profiles_override: list[ChromeProfile] | None = None,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
    open_url_fn: BrowserOpenFn = _default_open_url,
) -> dict[str, Any] | None:
    """Guide the user through one-time Google OAuth client setup and save to SQLite."""
    output_fn(
        "\n=== One-Time Google OAuth Setup ===\n"
        "Google requires a Desktop App OAuth Client once. Once saved, every Chrome\n"
        "profile can sign in with just a couple of clicks.\n"
        "\nHow would you like to configure it?\n"
        "  [1] Guided browser setup (opens Google Cloud Console step-by-step)\n"
        "  [2] Paste existing Client ID & Client Secret\n"
        "  [3] Import an existing credentials JSON file\n"
        "  [4] Cancel"
    )

    choice = ""
    while choice not in ("1", "2", "3", "4"):
        choice = input_fn("Choose an option [1-4]: ").strip()
        if choice not in ("1", "2", "3", "4"):
            output_fn("Please enter 1, 2, 3, or 4.")

    if choice == "4":
        output_fn("OAuth setup cancelled.")
        return None

    config: dict[str, Any] | None = None
    if choice == "2":
        config = _prompt_client_id_and_secret(input_fn, output_fn)
    elif choice == "3":
        config = _prompt_json_file(input_fn, output_fn)
    else:
        profile = _pick_profile_if_needed(
            selected_profile, profiles_override, input_fn, output_fn
        )
        profile_dir = profile.profile_dir if profile else None

        output_fn(
            "\n--- Step 1 of 3: Enable Google Calendar API ---\n"
            f"Opening: {CALENDAR_API_URL}\n"
            "In Chrome:\n"
            "  1. Create or select a Project (e.g., 'gcallbell').\n"
            "  2. Click the blue 'Enable' button."
        )
        open_url_fn(CALENDAR_API_URL, profile_dir)
        input_fn("Press Enter once Google Calendar API is enabled...")

        output_fn(
            "\n--- Step 2 of 3: Configure Consent Screen & Add Test Users ---\n"
            f"Opening: {CONSENT_SCREEN_URL}\n"
            "In Chrome:\n"
            "  1. If prompted with 'Google Auth Platform not configured yet', click 'Get started':\n"
            "     - App name:           gcallbell\n"
            "     - User support email: your email address\n"
            "     - Audience:           External\n"
            "  2. On the 'Audience' page, scroll to 'Test users' -> '+ Add users'.\n"
            "  3. Add EVERY Gmail/Google email from the Chrome profiles you will use,\n"
            "     then click 'Save' (otherwise Google blocks sign-in with Error 403)."
        )
        open_url_fn(CONSENT_SCREEN_URL, profile_dir)
        input_fn("Press Enter once the consent screen and test users are saved...")

        output_fn(
            "\n--- Step 3 of 3: Create Desktop App OAuth Client ---\n"
            f"Opening: {CREDENTIALS_URL}\n"
            "In Chrome:\n"
            "  1. Click '+ Create Credentials' -> 'OAuth client ID'\n"
            "  2. Application type: Desktop app\n"
            "  3. Name:             gcallbell-desktop\n"
            "  4. Click 'Create', then click 'Download JSON' (or copy Client ID & Secret)."
        )
        open_url_fn(CREDENTIALS_URL, profile_dir)

        entry = input_fn(
            "\nDrag/paste the downloaded JSON path here (or press Enter to paste Client ID & Secret): "
        )
        if entry.strip():
            config = _prompt_json_file(input_fn, output_fn, initial_hint=entry)
        else:
            config = _prompt_client_id_and_secret(input_fn, output_fn)

    if config is None:
        return None

    save_oauth_client_config(db, config)
    section = config.get("installed") or config.get("web") or {}
    cid = str(section.get("client_id", ""))
    masked = f"{cid[:12]}...{cid[-12:]}" if len(cid) > 28 else cid
    output_fn(
        "\nGoogle OAuth setup complete!\n"
        f"  Client ID: {masked}\n"
        "  Saved in:  gcallbell.db"
    )
    return config
