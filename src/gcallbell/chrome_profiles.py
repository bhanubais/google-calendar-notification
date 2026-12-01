"""Chrome profile discovery and targeted browser launching on Windows."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import webbrowser
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class ChromeProfile:
    """Represents a Google Chrome user profile."""

    profile_dir: str
    profile_name: str
    email: str
    gaia_name: str = ""

    def display_label(self) -> str:
        """Human-friendly label for selection prompts."""
        if self.email:
            return f"{self.email}  [{self.profile_name} / {self.profile_dir}]"
        return f"(No signed-in email)  [{self.profile_name} / {self.profile_dir}]"


def get_chrome_local_state_path() -> Path | None:
    """Return the default Windows path to Chrome's Local State JSON file."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    path = Path(local_app_data) / "Google" / "Chrome" / "User Data" / "Local State"
    return path if path.is_file() else None


def _profile_sort_key(profile: ChromeProfile) -> tuple[int, int, str]:
    has_email = 0 if profile.email else 1
    if profile.profile_dir == "Default":
        return (has_email, 0, "")
    match = re.match(r"^Profile\s+(\d+)$", profile.profile_dir)
    if match:
        return (has_email, int(match.group(1)), profile.profile_dir)
    return (has_email, 9999, profile.profile_dir.lower())


def discover_chrome_profiles(local_state_path: Path | None = None) -> list[ChromeProfile]:
    """Read Chrome's Local State file and return discovered profiles."""
    target = local_state_path if local_state_path is not None else get_chrome_local_state_path()
    if target is None or not target.is_file():
        return []

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    info_cache = data.get("profile", {}).get("info_cache")
    if not isinstance(info_cache, dict):
        return []

    profiles: list[ChromeProfile] = []
    for profile_dir, meta in info_cache.items():
        if not isinstance(meta, dict):
            continue
        profile_name = str(meta.get("name") or profile_dir).strip()
        email = str(meta.get("user_name") or "").strip()
        gaia_name = str(meta.get("gaia_name") or "").strip()
        profiles.append(
            ChromeProfile(
                profile_dir=str(profile_dir),
                profile_name=profile_name,
                email=email,
                gaia_name=gaia_name,
            )
        )

    profiles.sort(key=_profile_sort_key)
    return profiles


def find_chrome_executable() -> Path | None:
    """Locate chrome.exe on Windows."""
    which_path = shutil.which("chrome") or shutil.which("chrome.exe")
    if which_path:
        return Path(which_path)

    candidates: list[Path] = []
    for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_var)
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def open_url_in_chrome_profile(
    url: str,
    profile_dir: str | None = None,
    chrome_exe: Path | None = None,
) -> bool:
    """Open a URL in a specific Chrome profile, falling back to the default browser."""
    exe = chrome_exe if chrome_exe is not None else find_chrome_executable()
    if exe is not None and exe.is_file() and profile_dir:
        subprocess.Popen(
            [str(exe), f"--profile-directory={profile_dir}", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    webbrowser.open(url, new=1, autoraise=True)
    return False


class ChromeProfileBrowser(webbrowser.BaseBrowser):
    """webbrowser adapter that opens URLs in a chosen Chrome profile."""

    def __init__(self, profile_dir: str | None = None, chrome_exe: Path | None = None) -> None:
        super().__init__(name="chrome-profile")
        self.profile_dir = profile_dir
        self.chrome_exe = chrome_exe

    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:  # noqa: ARG002
        return open_url_in_chrome_profile(
            url, profile_dir=self.profile_dir, chrome_exe=self.chrome_exe
        )
