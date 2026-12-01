"""Windows Task Scheduler and background watcher process management."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

if os.name == "nt":
    import winreg
else:
    winreg = None  # type: ignore[assignment]

from gcallbell.db import Database
from gcallbell.open_url import PROTOCOL_SCHEME
from gcallbell.paths import get_pid_path

TASK_NAME = "GCallBellWatcher"
_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_PROTOCOL_KEY_PATH = rf"Software\Classes\{PROTOCOL_SCHEME}"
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


def is_startup_entry_installed() -> bool:
    """Return True if the HKCU Windows Run startup entry exists."""
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, TASK_NAME)
            return True
    except OSError:
        return False


def install_startup_entry(project_root: Path, python_exe: Path) -> str:
    """Register gcallbell watcher in the current user's Windows Startup Run key (no admin needed)."""
    if os.name != "nt" or winreg is None:
        return "Startup registration skipped (non-Windows OS)."
    cmd = f'"{python_exe}" -m gcallbell.watcher --home "{project_root}"'
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, TASK_NAME, 0, winreg.REG_SZ, cmd)
    return f"Windows startup entry '{TASK_NAME}' updated (HKCU Run, no admin required)."


def remove_startup_entry() -> bool:
    """Remove the HKCU Windows Run startup entry if present. Returns True if removed."""
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, TASK_NAME)
            return True
    except FileNotFoundError:
        return False


def is_protocol_handler_installed() -> bool:
    """Return True if the gcallbell-open:// HKCU protocol handler is registered."""
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"{_PROTOCOL_KEY_PATH}\shell\open\command",
            0,
            winreg.KEY_READ,
        ) as key:
            winreg.QueryValueEx(key, "")
            return True
    except OSError:
        return False


def install_protocol_handler(python_exe: Path) -> None:
    """Register gcallbell-open:// under HKCU\\Software\\Classes (no admin needed)."""
    if os.name != "nt" or winreg is None:
        return
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, _PROTOCOL_KEY_PATH, 0, winreg.KEY_SET_VALUE
    ) as root_key:
        winreg.SetValueEx(root_key, "", 0, winreg.REG_SZ, "URL:gcallbell Open Protocol")
        winreg.SetValueEx(root_key, "URL Protocol", 0, winreg.REG_SZ, "")

    cmd = f'"{python_exe}" -m gcallbell.open_url "%1"'
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        rf"{_PROTOCOL_KEY_PATH}\shell\open\command",
        0,
        winreg.KEY_SET_VALUE,
    ) as cmd_key:
        winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)


def remove_protocol_handler() -> bool:
    """Remove the gcallbell-open:// HKCU protocol handler if present."""
    if os.name != "nt" or winreg is None:
        return False
    removed = False
    for subkey in (
        rf"{_PROTOCOL_KEY_PATH}\shell\open\command",
        rf"{_PROTOCOL_KEY_PATH}\shell\open",
        rf"{_PROTOCOL_KEY_PATH}\shell",
        _PROTOCOL_KEY_PATH,
    ):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
            removed = True
        except FileNotFoundError:
            continue
        except OSError:
            pass
    return removed


def is_scheduled_task_installed() -> bool:
    """Return True if a legacy GCallBellWatcher scheduled task exists in Windows."""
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
    """Register/update the Windows logon startup entry and restart the watcher."""
    stop_watcher_process(project_root)

    python_exe = find_silent_python(project_root)
    task_installed = False
    task_message = ""

    if os.name == "nt":
        try:
            task_message = install_startup_entry(project_root, python_exe)
            install_protocol_handler(python_exe)
            task_installed = True
        except OSError as exc:
            task_message = f"Could not register Windows startup entry ({exc})."

    new_pid = start_watcher_background(project_root)
    return {
        "task_installed": task_installed,
        "task_message": task_message,
        "watcher_pid": new_pid,
        "python_exe": str(python_exe),
    }


def unpublish_from_os(project_root: Path, db: Database | None = None) -> dict[str, Any]:
    """Stop the background watcher and remove Windows startup registration cleanly."""
    process_stopped = stop_watcher_process(project_root)

    reg_removed = remove_startup_entry()
    proto_removed = remove_protocol_handler()
    task_removed = False
    task_existed = is_scheduled_task_installed()

    messages: list[str] = []
    if reg_removed:
        messages.append(f"Removed Windows startup entry '{TASK_NAME}'.")
    if proto_removed:
        messages.append(f"Removed '{PROTOCOL_SCHEME}://' browser protocol handler.")

    if os.name == "nt" and task_existed:
        res = subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            task_removed = True
            messages.append(f"Removed Windows scheduled task '{TASK_NAME}'.")
        else:
            detail = (res.stderr or res.stdout or "Unknown error").strip()
            messages.append(f"Failed to remove scheduled task '{TASK_NAME}': {detail}")

    if not messages:
        messages.append("No Windows startup entry was registered.")

    if db is not None:
        db.set_meta("watcher_pid", "")

    return {
        "process_stopped": process_stopped,
        "task_existed": reg_removed or proto_removed or task_existed,
        "task_removed": reg_removed or proto_removed or task_removed,
        "task_message": " ".join(messages),
    }


def get_watcher_status(project_root: Path) -> dict[str, Any]:
    """Return current OS watcher process and Windows startup status."""
    pid = read_running_watcher_pid(project_root)
    startup_installed = is_startup_entry_installed() or is_scheduled_task_installed()
    return {
        "running": pid is not None,
        "pid": pid,
        "task_installed": startup_installed,
        "task_name": TASK_NAME,
    }
