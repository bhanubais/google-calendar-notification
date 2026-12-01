# gcallbell — Google Calendar Bell for Windows 11

**gcallbell** is a lightweight, portable Windows 11 CLI and silent background daemon that delivers native Windows 11 toast notifications for your upcoming Google Calendar events (and optional `.ics` feeds).

It honors each event's Google Calendar popup reminder timing (or calendar defaults) and automatically falls back to **10 minutes before** an event when no popup reminder is configured.

---

## Features

- **Native Windows 11 Toast Notifications**: Shows event title, countdown, calendar name, sound, and quick **Join Meeting** / **Open in Calendar** buttons that open in the calendar's associated Chrome profile.
- **Chrome Profile Picker**: Automatically detects your Google Chrome profiles and their email addresses (`Default`, `Profile 1`, etc.) so OAuth opens in the *exact* Google account you choose.
- **Guided One-Time OAuth Setup**: `gcallbell setup` (also auto-triggered on your first `gcallbell add`) opens Google Cloud Console step-by-step in your chosen Chrome profile and saves the client inside SQLite.
- **Multi-Calendar & Multi-Account Support**: Select one or multiple calendars at once (`1,3`, `1-3`, or `all`) across multiple Google accounts or public `.ics` URLs.
- **Friendly Short IDs**: Auto-generates readable IDs from calendar names (`work-meetings`, `work-meetings-1`).
- **Silent Windows Startup & Clean Uninstall**: `gcallbell publish` registers a silent `pythonw.exe` background watcher in Windows user Startup (`HKCU\...\Run`, no Administrator rights required); `gcallbell unpublish` stops it and removes the startup entry cleanly.
- **Portable Folder Design**: All state (`gcallbell.db`, logs, PID) stays inside `data/`. Move the folder anytime, update `PATH`, and re-run `gcallbell publish`.

---

## Requirements

- **Windows 11** (Windows 10 also works for toast notifications)
- **[uv](https://docs.astral.sh/uv/)** (manages Python 3.11+ and dependencies cleanly)
- **Google Chrome** *(optional, recommended for multi-profile account picking; falls back to your default browser)*

---

## Installation

1. **Clone the repository**:
   ```powershell
   git clone https://github.com/<your-username>/google_calendar_notification.git
   cd google_calendar_notification
   ```

2. **Install dependencies with `uv`**:
   ```powershell
   uv sync
   ```

3. **Add the project folder to your Windows User `PATH`** so you can run `gcallbell` from any terminal:
   - Open **Start** → search **"Edit environment variables for your account"** → edit **Path** → add the full folder path (e.g. `G:\google_calendar_notification`), then open a new terminal.
   - Or run in PowerShell:
     ```powershell
     $folder = (Get-Location).Path
     $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
     [Environment]::SetEnvironmentVariable("Path", "$userPath;$folder", "User")
     ```
     *(Open a new terminal window after updating `PATH`.)*

4. **Verify installation & notifications**:
   ```powershell
   gcallbell -help
   gcallbell test
   ```

---

## Quick Start

### 1. Run `gcallbell add` (or `gcallbell setup`)
On your first run, `gcallbell` launches a **one-time guided setup wizard**:
1. Pick which Chrome profile / email to use.
2. Follow the 3 guided browser tabs that open automatically:
   - **Step 1**: Enable the **Google Calendar API**.
   - **Step 2**: Configure the OAuth Consent Screen (**Audience: External**) and **add every Gmail/Google email** you plan to use under **Audience → Test users**.
     > **Important:** Skipping **Test users** causes Google to block login with `Error 403: access_denied` while your app is in Testing mode.
   - **Step 3**: Create a **Desktop app** OAuth Client ID and download the JSON file (or copy Client ID & Secret).
3. Drag/paste the downloaded `.json` file path into the terminal (or paste Client ID & Secret).

### 2. Select Your Calendar(s) & Publish
After signing in with Google, `gcallbell` lists all calendars in that account:
```text
Available Google Calendars:
  [1] Personal (Primary) — reminders: 10m
  [2] Work Meetings — reminders: 15m, 5m
  [3] Team Holidays — reminders: 10m fallback
Select calendar(s) to add [1-3] (e.g. 1, 1,3, 1-3, or 'all'): 1,2
```
Confirm the prompt to **publish** immediately—your background watcher is now running silently and registered for Windows logon!

### Adding a Public `.ics` Feed (No Google Login Required)
```powershell
gcallbell add "https://example.com/calendar.ics"
```

---

## CLI Command Reference

| Command | Description |
| --- | --- |
| `gcallbell -help` / `man` | Display the full `man`-style manual |
| `gcallbell setup [--reset]` | Run (or reconfigure) the guided one-time Google OAuth client wizard |
| `gcallbell add [url] [--id <id>] [--reauth] [--fallback <min>]` | Authenticate via Chrome profile and add one or more calendars (or `.ics` URL) |
| `gcallbell list` | List all calendars with ID, name, email, description, and status |
| `gcallbell show <id>` | Show detailed config, reminder defaults, and next 24h events for `<id>` |
| `gcallbell remove <id> [<id2> ...] [--yes]` | Confirm and remove one or more calendars, then prompt to publish |
| `gcallbell publish` | Commit pending changes, update Windows startup entry, and start/restart watcher |
| `gcallbell unpublish` | Stop the background watcher and remove `GCallBellWatcher` from Windows startup |
| `gcallbell status` | Show OAuth status, watcher PID, Windows task status, sync times, and log path |
| `gcallbell test` | Send an immediate test Windows 11 toast notification |

---

## Moving the Folder Later

Because `gcallbell.cmd` and `data/gcallbell.db` resolve paths relative to the folder:
1. Run `gcallbell unpublish` before moving (optional, or just publish after).
2. Move the folder to its new location and update your Windows `PATH` entry.
3. Run `gcallbell publish` in a new terminal to update the Windows Scheduled Task to the new path.

---

## Development & Unit Tests

Run the offline test suite (all Google API calls, browser launches, toast notifications, and Windows Task Scheduler commands are mocked):

```powershell
uv run pytest -v
```
