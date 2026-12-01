"""Windows Task Scheduler and background watcher process management."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from gcallbell.db import Database
from gcallbell.paths import get_pid_path

TASK_NAME = "GCallBellWatcher"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)


def find_silent_python(project_root: Path) -> Path:
    """Locate pythonw.exe inside the project's .venv, falling back to python.exe."""
    candidates = [
        project_root / ".venv" / "Scripts" / "pythonw.exe",
        project_root / ".venv" / "Scripts" / "python.exe",
        Path(sys.executable).with_name("pythonw.exe"),
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def is_pid_running(pid: int) -> bool:
    """Return True if a process with the given PID is currently active on Windows."""
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_running_watcher_pid(project_root: Path) -> int | None:
    """Return the PID of the currently running watcher, or None if not running."""
    pid_path = get_pid_path(project_root)
    if not pid_path.is_file():
        return None
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if is_pid_running(pid):
        return pid
    # Clean up stale PID file
    try:
        pid_path.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def stop_watcher_process(project_root: Path) -> bool:
    """Stop any running background watcher process. Returns True if a process was stopped."""
    pid = read_running_watcher_pid(project_root)
    pid_path = get_pid_path(project_root)
    if pid is None:
        return False

    stopped = False
    if os.name == "nt":
        res = subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        stopped = res.returncode == 0
    else:
        try:
            os.kill(pid, 15)
            stopped = True
        except OSError:
            stopped = False

    try:
        pid_path.unlink(missing_ok=True)
    except OSError:
        pass
    return stopped


def is_scheduled_task_installed() -> bool:
    """Return True if the GCallBellWatcher scheduled task exists in Windows."""
    if os.name != "nt":
        return False
    res = subprocess.run(
        ["schtasks", "/Query", "/TN", TASK_NAME],
        capture_output=True,
        text=True,
        creationflags=_CREATE_NO_WINDOW,
    )
    return res.returncode == 0


def start_watcher_background(project_root: Path) -> int:
    """Launch the background watcher silently with no console window and return its PID."""
    python_exe = find_silent_python(project_root)
    env = os.environ.copy()
    env["GCALLBELL_HOME"] = str(project_root)

    proc = subprocess.Popen(
        [str(python_exe), "-m", "gcallbell.watcher"],
        cwd=str(project_root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_DETACHED_PROCESS | _CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    return proc.pid


def publish_to_os(project_root: Path) -> dict[str, Any]:
    """Register/update the Windows Task Scheduler logon task and restart the watcher."""
    stop_watcher_process(project_root)

    python_exe = find_silent_python(project_root)
    task_installed = False
    task_message = ""

    if os.name == "nt":
        task_cmd = f'"{python_exe}" -m gcallbell.watcher --home "{project_root}"'
        res = subprocess.run(
            [
                "schtasks",
                "/Create",
                "/TN",
                TASK_NAME,
                "/TR",
                task_cmd,
                "/SC",
                "ONLOGON",
                "/RL",
                "LIMITED",
                "/F",
            ],
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            task_installed = True
            task_message = f"Windows scheduled task '{TASK_NAME}' updated for logon startup."
        else:
            detail = (res.stderr or res.stdout or "Unknown schtasks error").strip()
            task_message = f"Could not register Windows logon task ({detail})."

    new_pid = start_watcher_background(project_root)
    return {
        "task_installed": task_installed,
        "task_message": task_message,
        "watcher_pid": new_pid,
        "python_exe": str(python_exe),
    }


def unpublish_from_os(project_root: Path, db: Database | None = None) -> dict[str, Any]:
    """Stop the background watcher and remove the Windows scheduled task cleanly."""
    process_stopped = stop_watcher_process(project_root)

    task_removed = False
    task_existed = is_scheduled_task_installed()
    task_message = "No Windows scheduled task was registered."

    if os.name == "nt" and task_existed:
        res = subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            task_removed = True
            task_message = f"Removed Windows scheduled task '{TASK_NAME}'."
        else:
            detail = (res.stderr or res.stdout or "Unknown error").strip()
            task_message = f"Failed to remove scheduled task '{TASK_NAME}': {detail}"

    if db is not None:
        db.set_meta("watcher_pid", "")

    return {
        "process_stopped": process_stopped,
        "task_existed": task_existed,
        "task_removed": task_removed,
        "task_message": task_message,
    }


def get_watcher_status(project_root: Path) -> dict[str, Any]:
    """Return current OS watcher process and scheduled task status."""
    pid = read_running_watcher_pid(project_root)
    return {
        "running": pid is not None,
        "pid": pid,
        "task_installed": is_scheduled_task_installed(),
        "task_name": TASK_NAME,
    }
