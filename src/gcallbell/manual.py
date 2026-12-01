"""Man-page style manual for gcallbell."""

from __future__ import annotations

MANUAL_TEXT = """\
GCALLBELL(1)                 User Commands                 GCALLBELL(1)

NAME
    gcallbell - Google Calendar Bell for Windows 11

SYNOPSIS
    gcallbell <command> [arguments] [options]
    gcallbell -help | --help | -h | man

DESCRIPTION
    gcallbell monitors your Google Calendars (and optional .ics feeds) in
    the background and triggers native Windows 11 toast notifications using
    each event's Google Calendar popup reminder timing (falling back to 10
    minutes before the event when no popup reminder is configured).

    Configuration and notification history are stored locally in a portable
    SQLite database inside the installation's data/ folder.

COMMANDS
    setup [--reset]
        Run the interactive one-time Google OAuth setup wizard. Opens the
        exact Google Cloud Console pages inside your chosen Chrome profile
        and guides you through creating a Desktop App OAuth Client, or lets
        you paste a Client ID & Secret / import a JSON file. Saved in SQLite.
        (Also launches automatically on your first 'gcallbell add'.)

    list
        Show all configured calendars with their friendly ID, name,
        associated email address, description, added date/time, and status,
        followed by helpful next-step suggestions.

    show <id>
        Show detailed configuration for a single calendar, including linked
        Google account, reminder defaults, sync status, and upcoming events.

    add [url_or_id] [--id <custom-id>] [--reauth] [--fallback <minutes>]
        Add one or more Google Calendars, or a public .ics feed.
        - For Google Calendars: lists detected Chrome profiles and their
          email addresses so you can choose the exact Chrome profile to open
          for Google OAuth sign-in, then lets you select one or multiple
          calendars at once (e.g. 1, 1,3, 1-3, or 'all').
        - Automatically generates a short, friendly ID (e.g. 'work-meetings',
          or 'work-meetings-1' on duplicate titles) unless --id is given.
        - Automatically asks if you want to publish changes right away.

    remove <id> [<id2> ...] [--yes]
        Remove one or more configured calendars after asking for
        confirmation. Automatically asks if you want to publish changes.

    publish
        Commit pending additions/removals, update the Windows user startup
        entry ('GCallBellWatcher' in HKCU Run, no admin required) to point
        to the current folder, and start/restart the silent background watcher
        immediately.

    unpublish
        Cleanly remove gcallbell from Windows OS startup by stopping any
        running background watcher process and removing the 'GCallBellWatcher'
        Windows startup entry (and any legacy scheduled task). Keeps your
        local folder and SQLite database intact.

    status
        Show whether the background watcher is running, Windows startup task
        status, pending changes count, last sync time, and log file location.

    test
        Send a sample Windows 11 toast notification immediately to verify
        popups and sound.

    man | -help | --help | -h
        Display this manual.

OPTIONS
    -help, --help, -h
        Show this manual (or command-specific help when used after a command).

    --id <custom-id>
        (add) Override the auto-generated friendly calendar ID.

    --reauth
        (add) Force a fresh Google browser login even if an account token is
        already saved locally.

    --fallback <minutes>
        (add) Minutes before an event to notify when Google Calendar has no
        popup reminder set (default: 10).

    --yes, -y
        (remove) Skip the removal confirmation prompt.

    --reset
        (setup) Reconfigure or replace the saved Google OAuth client.

EXAMPLES
    gcallbell setup
        Run the guided one-time Google OAuth client wizard.

    gcallbell add
        Pick a Chrome profile/email, sign in with Google, and choose a calendar.

    gcallbell add "https://calendar.google.com/calendar/u/0?cid=..."
        Authenticate via a chosen Chrome profile and match the specified calendar.

    gcallbell list
        View all calendars and their friendly IDs.

    gcallbell show work-meetings
        Inspect details and upcoming events for 'work-meetings'.

    gcallbell remove work-meetings
        Confirm and remove 'work-meetings'.

    gcallbell publish
        Apply changes and ensure the background watcher is running on Windows.

    gcallbell unpublish
        Stop the background watcher and remove the Windows scheduled task.

FILES
    data/gcallbell.db       SQLite database (accounts, calendars, history)
    data/credentials.json   Google Desktop OAuth client secrets file
    data/gcallbell.log      Rotating log file for the background watcher
"""


def get_manual_text() -> str:
    """Return the formatted man-page style manual."""
    return MANUAL_TEXT
