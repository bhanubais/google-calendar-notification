"""Portable filesystem path resolution for gcallbell."""

from __future__ import annotations

import os
from pathlib import Path


def get_project_root() -> Path:
    """Return the root directory of the gcallbell installation."""
    override = os.environ.get("GCALLBELL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    # src/gcallbell/paths.py -> project root is two levels up from src/gcallbell
    return Path(__file__).resolve().parent.parent.parent


def get_data_dir(root: Path | None = None) -> Path:
    """Return the data directory, creating it if missing."""
    base = root or get_project_root()
    data_dir = base / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_db_path(root: Path | None = None) -> Path:
    """Return the SQLite database file path."""
    return get_data_dir(root) / "gcallbell.db"


def get_credentials_path(root: Path | None = None) -> Path:
    """Return the Google OAuth client secrets file path."""
    return get_data_dir(root) / "credentials.json"


def get_log_path(root: Path | None = None) -> Path:
    """Return the background watcher log file path."""
    return get_data_dir(root) / "gcallbell.log"


def get_pid_path(root: Path | None = None) -> Path:
    """Return the watcher PID file path."""
    return get_data_dir(root) / "watcher.pid"
