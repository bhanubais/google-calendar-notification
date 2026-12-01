# gcallbell — Google Calendar Bell

Portable Windows 11 Google Calendar reminder CLI and silent background toast notifier.

## Quick Setup

1. Place your Google Cloud Desktop OAuth `credentials.json` inside `data/credentials.json`.
   (Create one in Google Cloud Console → APIs & Services → Credentials → OAuth client ID → Desktop app, with Google Calendar API enabled.)
2. Add this folder (`G:\google_calendar_notification`) to your Windows User `PATH` so `gcallbell` works from any terminal.
3. Run `gcallbell -help` to view the full manual.
4. Run `gcallbell add` to pick your Chrome profile, authenticate with Google, and add a calendar.
5. Run `gcallbell publish` (or confirm the prompt) to start the silent Windows 11 background watcher.
6. Run `gcallbell unpublish` anytime to stop the watcher and remove the scheduled Windows task.
