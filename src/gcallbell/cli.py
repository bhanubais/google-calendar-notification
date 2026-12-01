"""Command-line interface for gcallbell."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from gcallbell.chrome_profiles import ChromeProfile, discover_chrome_profiles
from gcallbell.db import CalendarRecord, Database
from gcallbell.google_cal import (
    RemoteCalendarInfo,
    authenticate_google_account,
    extract_calendar_id_from_url,
    fetch_google_events,
    fetch_ics_events,
    fetch_ics_metadata,
    get_valid_credentials,
    is_ics_url,
    list_remote_google_calendars,
    load_oauth_client_config,
)
from gcallbell.manual import get_manual_text
from gcallbell.notifier import send_test_notification
from gcallbell.paths import (
    get_credentials_path,
    get_db_path,
    get_log_path,
    get_project_root,
)
from gcallbell.scheduler import get_watcher_status, publish_to_os, unpublish_from_os
from gcallbell.setup_wizard import run_oauth_setup_wizard
from gcallbell.slug import generate_friendly_id, validate_custom_id


InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]


def _default_input(prompt: str) -> str:
    return input(prompt)


def _default_output(text: str) -> None:
    print(text)


def _prompt_yes_no(
    prompt: str,
    default: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> bool:
    while True:
        raw = input_fn(prompt).strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        output_fn("Please answer 'y' or 'n'.")


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))
    sep = "  "
    lines = [
        sep.join(h.ljust(widths[i]) for i, h in enumerate(headers)),
        sep.join("-" * widths[i] for i in range(len(headers))),
    ]
    for row in rows:
        lines.append(sep.join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _format_added_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_str


def _prompt_publish_if_needed(
    db: Database,
    project_root: Path,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> None:
    pending = db.count_pending_changes()
    if pending == 0:
        return
    noun = "change" if pending == 1 else "changes"
    if _prompt_yes_no(
        f"\nYou have {pending} unpublished {noun}. Publish to the background watcher now? [Y/n]: ",
        default=True,
        input_fn=input_fn,
        output_fn=output_fn,
    ):
        cmd_publish(db, project_root, output_fn=output_fn)
    else:
        output_fn("Changes saved as pending. Run 'gcallbell publish' when ready to activate them.")


def _choose_chrome_profile(
    profiles: list[ChromeProfile],
    input_fn: InputFn,
    output_fn: OutputFn,
) -> ChromeProfile | None:
    if not profiles:
        output_fn("No Chrome profiles detected; opening default system browser for Google login.")
        return None

    output_fn("\nSelect a Chrome profile / email for Google authentication:")
    for idx, prof in enumerate(profiles, start=1):
        output_fn(f"  [{idx}] {prof.display_label()}")
    fallback_idx = len(profiles) + 1
    output_fn(f"  [{fallback_idx}] Default system browser / another account")

    while True:
        choice = input_fn(f"Enter choice [1-{fallback_idx}]: ").strip()
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(profiles):
                return profiles[num - 1]
            if num == fallback_idx:
                return None
        output_fn(f"Please enter a number between 1 and {fallback_idx}.")


def _parse_selection_indices(raw: str, total: int) -> list[int]:
    """Parse user selection like '1', '1,3', '1-3', or 'all' into 0-based unique indices."""
    text = raw.strip().lower()
    if not text:
        raise ValueError("Selection cannot be empty.")
    if text in ("all", "*"):
        return list(range(total))

    indices: list[int] = []
    seen: set[int] = set()
    for part in text.replace(" ", ",").split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise ValueError(f"Invalid range '{token}'.")
            start, end = int(bounds[0]), int(bounds[1])
            if start < 1 or end > total or start > end:
                raise ValueError(f"Range '{token}' must be within 1-{total}.")
            for num in range(start, end + 1):
                idx = num - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
        elif token.isdigit():
            num = int(token)
            if num < 1 or num > total:
                raise ValueError(f"Choice '{num}' must be between 1 and {total}.")
            idx = num - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)
        else:
            raise ValueError(f"Unrecognized selection '{token}'.")

    if not indices:
        raise ValueError("Please select at least one calendar.")
    return indices


def _choose_remote_calendars(
    calendars: list[RemoteCalendarInfo],
    input_fn: InputFn,
    output_fn: OutputFn,
    already_added_refs: set[str] | None = None,
    allow_multiple: bool = True,
) -> list[RemoteCalendarInfo]:
    output_fn("\nAvailable Google Calendars:")
    added_refs = already_added_refs or set()
    for idx, cal in enumerate(calendars, start=1):
        tags: list[str] = []
        if cal.primary:
            tags.append("Primary")
        if cal.calendar_ref in added_refs:
            tags.append("already added")
        tag_str = f" ({', '.join(tags)})" if tags else ""
        reminders_str = (
            ", ".join(f"{m}m" for m in cal.default_reminders)
            if cal.default_reminders
            else "10m fallback"
        )
        output_fn(f"  [{idx}] {cal.name}{tag_str} — reminders: {reminders_str}")

    prompt = (
        f"Select calendar(s) to add [1-{len(calendars)}] (e.g. 1, 1,3, 1-3, or 'all'): "
        if allow_multiple
        else f"Select calendar to add [1-{len(calendars)}]: "
    )

    while True:
        choice = input_fn(prompt).strip()
        try:
            indices = _parse_selection_indices(choice, len(calendars))
        except ValueError as exc:
            output_fn(f"{exc} Try again.")
            continue
        if not allow_multiple and len(indices) > 1:
            output_fn("Only one calendar can be selected when using --id.")
            continue
        return [calendars[i] for i in indices]


def cmd_list(db: Database, output_fn: OutputFn = _default_output) -> int:
    """List all configured calendars."""
    calendars = db.list_calendars()
    if not calendars:
        output_fn("No calendars configured yet. Run 'gcallbell add' to add one.")
        return 0

    rows: list[list[str]] = []
    for cal in calendars:
        desc = cal.description.replace("\n", " ").strip()
        if len(desc) > 40:
            desc = desc[:37] + "..."
        status_label = {
            "active": "active",
            "pending_add": "pending add",
            "pending_remove": "pending remove",
        }.get(cal.status, cal.status)
        rows.append(
            [
                cal.id,
                cal.name,
                desc or "-",
                _format_added_time(cal.added_at),
                status_label,
            ]
        )
    output_fn(_format_table(["ID", "NAME", "DESCRIPTION", "ADDED", "STATUS"], rows))
    pending = db.count_pending_changes()
    if pending:
        output_fn(f"\n({pending} unpublished change(s). Run 'gcallbell publish' to apply.)")
    return 0


def cmd_show(
    db: Database,
    calendar_id: str,
    output_fn: OutputFn = _default_output,
) -> int:
    """Show detailed information about a configured calendar."""
    cal = db.get_calendar(calendar_id)
    if cal is None:
        output_fn(f"Error: Calendar '{calendar_id}' not found. Run 'gcallbell list' to see IDs.")
        return 1

    reminders_desc = (
        ", ".join(f"{m} min before" for m in cal.default_reminders)
        if cal.default_reminders
        else f"None in Google (uses {cal.fallback_minutes} min fallback)"
    )

    lines = [
        f"ID:               {cal.id}",
        f"Name:             {cal.name}",
        f"Description:      {cal.description or '(none)'}",
        f"Source Type:      {cal.source_type}",
        f"Account Email:    {cal.account_email or '(none)'}",
        f"Calendar Ref:     {cal.calendar_ref}",
        f"Default Alerts:   {reminders_desc}",
        f"Fallback Alert:   {cal.fallback_minutes} min before event",
        f"Status:           {cal.status}",
        f"Added At:         {_format_added_time(cal.added_at)}",
        f"Last Synced:      {_format_added_time(cal.last_checked_at) if cal.last_checked_at else 'Never'}",
    ]
    output_fn("\n".join(lines))

    # Best-effort preview of next upcoming events
    try:
        now = datetime.now().astimezone()
        if cal.source_type == "google" and cal.account_email:
            creds = get_valid_credentials(db, cal.account_email)
            events, _ = fetch_google_events(creds, cal, now, lookahead_hours=24)
        elif cal.source_type == "ics":
            events = fetch_ics_events(cal, now, lookahead_hours=24)
        else:
            events = []

        if events:
            output_fn("\nUpcoming events (next 24h):")
            for ev in events[:5]:
                when = ev.start_time.strftime("%Y-%m-%d %I:%M %p")
                rem_str = ", ".join(f"{m}m" for m in ev.reminder_minutes) or "none"
                output_fn(f"  - {when} | {ev.title} (notify: {rem_str})")
        else:
            output_fn("\nUpcoming events (next 24h): None")
    except Exception as exc:
        output_fn(f"\nUpcoming events preview unavailable ({exc}).")

    return 0


def cmd_add(
    db: Database,
    project_root: Path,
    url_or_id: str | None = None,
    custom_id: str | None = None,
    reauth: bool = False,
    fallback_minutes: int = 10,
    input_fn: InputFn = _default_input,
    output_fn: OutputFn = _default_output,
    chrome_profiles_override: list[ChromeProfile] | None = None,
) -> int:
    """Authenticate (if needed) and add a Google Calendar or .ics feed."""
    if fallback_minutes < 0:
        output_fn("Error: --fallback must be 0 or greater.")
        return 1

    existing_ids = db.all_calendar_ids()
    if custom_id:
        try:
            chosen_id = validate_custom_id(custom_id)
        except ValueError as exc:
            output_fn(f"Error: {exc}")
            return 1
        if chosen_id in {cid.lower() for cid in existing_ids}:
            output_fn(f"Error: Calendar ID '{chosen_id}' already exists.")
            return 1
    else:
        chosen_id = ""

    # Case 1: Direct public/secret .ics feed URL
    if url_or_id and is_ics_url(url_or_id):
        ics_url = url_or_id.strip()
        existing = db.find_calendar_by_ref(ics_url)
        if existing is not None:
            output_fn(f"Calendar '{existing.id}' already points to this .ics URL.")
            return 0
        try:
            name, description = fetch_ics_metadata(ics_url)
        except Exception as exc:
            output_fn(f"Error fetching .ics calendar from '{ics_url}': {exc}")
            return 1

        final_id = chosen_id or generate_friendly_id(name, existing_ids)
        cal = db.add_calendar(
            calendar_id=final_id,
            source_type="ics",
            calendar_ref=ics_url,
            name=name,
            description=description,
            fallback_minutes=fallback_minutes,
            status="pending_add",
        )
        output_fn(f"Added .ics calendar '{cal.id}' ({cal.name}).")
        _prompt_publish_if_needed(db, project_root, input_fn, output_fn)
        return 0

    # Case 2: Google Calendar via Chrome profile picker + OAuth
    profiles = (
        chrome_profiles_override
        if chrome_profiles_override is not None
        else discover_chrome_profiles()
    )
    selected_profile = _choose_chrome_profile(profiles, input_fn, output_fn)

    creds = None
    account_email: str | None = None

    if selected_profile and selected_profile.email and not reauth:
        existing_acct = db.get_account(selected_profile.email)
        if existing_acct is not None:
            try:
                creds = get_valid_credentials(db, selected_profile.email)
                account_email = selected_profile.email
                output_fn(
                    f"Using saved Google authentication for {account_email} "
                    "(use --reauth to sign in again)."
                )
            except Exception:
                creds = None

    if creds is None:
        credentials_path = get_credentials_path(project_root)
        client_config = load_oauth_client_config(db, credentials_path)
        if client_config is None:
            client_config = run_oauth_setup_wizard(
                db,
                selected_profile=selected_profile,
                profiles_override=profiles,
                input_fn=input_fn,
                output_fn=output_fn,
            )
            if client_config is None:
                return 1
        try:
            account_email, creds = authenticate_google_account(
                credentials_path=credentials_path,
                chrome_profile_dir=selected_profile.profile_dir if selected_profile else None,
                login_hint=(selected_profile.email or None) if selected_profile else None,
                client_config=client_config,
            )
        except Exception as exc:
            output_fn(f"Error during Google authentication: {exc}")
            if "access_denied" in str(exc).lower():
                output_fn(
                    "Hint: If your Google OAuth app is in 'Testing' mode, add your email under:\n"
                    "  Google Cloud Console -> Google Auth Platform -> Audience -> Test users\n"
                    "  (https://console.cloud.google.com/auth/audience)"
                )
            return 1

        db.upsert_account(
            email=account_email,
            token_json=creds.to_json(),
            chrome_profile_dir=selected_profile.profile_dir if selected_profile else None,
            chrome_profile_name=selected_profile.profile_name if selected_profile else None,
        )
        output_fn(f"Authenticated successfully as {account_email}.")

    try:
        remote_calendars = list_remote_google_calendars(creds)
    except Exception as exc:
        output_fn(f"Error listing Google Calendars for {account_email}: {exc}")
        return 1

    if not remote_calendars:
        output_fn(f"No calendars found in Google account {account_email}.")
        return 1

    selected_cals: list[RemoteCalendarInfo] = []
    if url_or_id:
        extracted = extract_calendar_id_from_url(url_or_id)
        for rc in remote_calendars:
            if rc.calendar_ref.lower() == extracted.lower() or rc.name.lower() == extracted.lower():
                selected_cals = [rc]
                break
        if not selected_cals:
            output_fn(
                f"Could not find a calendar matching '{url_or_id}' in {account_email}. "
                "Choose from your available calendars below:"
            )

    if not selected_cals:
        already_refs = {
            c.calendar_ref
            for c in db.list_calendars()
            if c.source_type == "google"
            and (c.account_email or "").lower() == (account_email or "").lower()
            and c.status != "pending_remove"
        }
        selected_cals = _choose_remote_calendars(
            remote_calendars,
            input_fn,
            output_fn,
            already_added_refs=already_refs,
            allow_multiple=not bool(chosen_id),
        )

    for target_cal in selected_cals:
        existing_cal = db.find_calendar_by_ref(target_cal.calendar_ref, account_email=account_email)
        if existing_cal is not None:
            if existing_cal.status == "pending_remove":
                db.restore_pending_removal(existing_cal.id)
                output_fn(f"Restored calendar '{existing_cal.id}' ({existing_cal.name}).")
            else:
                output_fn(
                    f"Skipped '{existing_cal.name}' — already added as '{existing_cal.id}'."
                )
            continue

        final_id = chosen_id or generate_friendly_id(target_cal.name, existing_ids)
        existing_ids.append(final_id)
        cal = db.add_calendar(
            calendar_id=final_id,
            source_type="google",
            calendar_ref=target_cal.calendar_ref,
            name=target_cal.name,
            description=target_cal.description,
            account_email=account_email,
            default_reminders=target_cal.default_reminders,
            fallback_minutes=fallback_minutes,
            status="pending_add",
        )
        output_fn(f"Added calendar '{cal.id}' ({cal.name}).")

    _prompt_publish_if_needed(db, project_root, input_fn, output_fn)
    return 0


def cmd_remove(
    db: Database,
    project_root: Path,
    calendar_id: str,
    assume_yes: bool = False,
    input_fn: InputFn = _default_input,
    output_fn: OutputFn = _default_output,
) -> int:
    """Confirm and remove a calendar."""
    cal = db.get_calendar(calendar_id)
    if cal is None:
        output_fn(f"Error: Calendar '{calendar_id}' not found. Run 'gcallbell list' to see IDs.")
        return 1

    if not assume_yes:
        confirmed = _prompt_yes_no(
            f"Are you sure you want to remove '{cal.id}' ({cal.name})? [y/N]: ",
            default=False,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if not confirmed:
            output_fn("Removal cancelled.")
            return 0

    outcome = db.mark_calendar_for_removal(cal.id)
    if outcome == "deleted":
        output_fn(f"Removed unpublished calendar '{cal.id}'.")
    else:
        output_fn(f"Marked '{cal.id}' for removal.")

    _prompt_publish_if_needed(db, project_root, input_fn, output_fn)
    return 0


def cmd_publish(
    db: Database,
    project_root: Path,
    output_fn: OutputFn = _default_output,
) -> int:
    """Publish pending calendar changes and sync the Windows background task."""
    activated, removed, new_ver = db.publish_changes()
    os_result = publish_to_os(project_root)
    db.set_meta("watcher_pid", str(os_result["watcher_pid"]))

    output_fn(
        f"Published configuration v{new_ver} "
        f"(activated: {activated}, removed: {removed})."
    )
    if os_result["task_message"]:
        output_fn(os_result["task_message"])
    output_fn(f"Background watcher started silently (PID: {os_result['watcher_pid']}).")
    return 0


def cmd_unpublish(
    db: Database,
    project_root: Path,
    output_fn: OutputFn = _default_output,
) -> int:
    """Stop the background watcher and remove the Windows scheduled task."""
    result = unpublish_from_os(project_root, db=db)
    if result["process_stopped"]:
        output_fn("Stopped running background watcher process.")
    else:
        output_fn("Background watcher was not running.")

    output_fn(result["task_message"])
    output_fn(
        "\nOS cleanup complete. Your local folder and SQLite database were kept intact.\n"
        f"If you want to uninstall completely, you can also delete:\n  {project_root}"
    )
    return 0


def cmd_setup(
    db: Database,
    project_root: Path,
    reset: bool = False,
    input_fn: InputFn = _default_input,
    output_fn: OutputFn = _default_output,
) -> int:
    """Run one-time Google OAuth client configuration wizard."""
    credentials_path = get_credentials_path(project_root)
    existing = load_oauth_client_config(db, credentials_path)
    if existing is not None and not reset:
        if not _prompt_yes_no(
            "Google OAuth client is already configured. Reconfigure it? [y/N]: ",
            default=False,
            input_fn=input_fn,
            output_fn=output_fn,
        ):
            output_fn("Keeping existing Google OAuth client configuration.")
            return 0

    result = run_oauth_setup_wizard(
        db,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if result is None:
        return 1

    if _prompt_yes_no(
        "\nWould you like to add your Google Calendars now? [Y/n]: ",
        default=True,
        input_fn=input_fn,
        output_fn=output_fn,
    ):
        return cmd_add(db, project_root, input_fn=input_fn, output_fn=output_fn)

    output_fn("Next step: run 'gcallbell add' whenever you're ready to add calendars.")
    return 0


def cmd_status(
    db: Database,
    project_root: Path,
    output_fn: OutputFn = _default_output,
) -> int:
    """Display background watcher, Windows task, and database status."""
    status = get_watcher_status(project_root)
    active_count = len(db.list_calendars(active_only=True))
    pending_count = db.count_pending_changes()
    pub_ver = db.get_meta("published_version", "0")
    last_sync = db.get_meta("last_sync_at")
    heartbeat = db.get_meta("watcher_heartbeat")
    oauth_configured = load_oauth_client_config(db, get_credentials_path(project_root)) is not None

    lines = [
        f"OAuth Client:     {'Configured' if oauth_configured else 'Not configured (run gcallbell setup)'}",
        f"Watcher Process:  {'Running (PID ' + str(status['pid']) + ')' if status['running'] else 'Stopped'}",
        f"Windows Startup:  {'Installed (' + status['task_name'] + ')' if status['task_installed'] else 'Not installed'}",
        f"Published Ver:    v{pub_ver}",
        f"Active Calendars: {active_count}",
        f"Pending Changes:  {pending_count}",
        f"Last Sync:        {_format_added_time(last_sync) if last_sync else 'Never'}",
        f"Last Heartbeat:   {_format_added_time(heartbeat) if heartbeat else 'Never'}",
        f"Database Path:    {get_db_path(project_root)}",
        f"Log File:         {get_log_path(project_root)}",
    ]
    output_fn("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="gcallbell",
        add_help=False,
        description="Google Calendar Bell for Windows 11",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("list", add_help=False)

    show_p = subparsers.add_parser("show", add_help=False)
    show_p.add_argument("id")

    add_p = subparsers.add_parser("add", add_help=False)
    add_p.add_argument("url", nargs="?", default=None)
    add_p.add_argument("--id", dest="custom_id", default=None)
    add_p.add_argument("--reauth", action="store_true")
    add_p.add_argument("--fallback", type=int, default=10)

    rem_p = subparsers.add_parser("remove", add_help=False)
    rem_p.add_argument("id")
    rem_p.add_argument("--yes", "-y", action="store_true")

    setup_p = subparsers.add_parser("setup", add_help=False)
    setup_p.add_argument("--reset", action="store_true")

    subparsers.add_parser("publish", add_help=False)
    subparsers.add_parser("unpublish", add_help=False)
    subparsers.add_parser("status", add_help=False)
    subparsers.add_parser("test", add_help=False)
    subparsers.add_parser("man", add_help=False)
    subparsers.add_parser("help", add_help=False)

    return parser


def main(
    argv: Sequence[str] | None = None,
    input_fn: InputFn = _default_input,
    output_fn: OutputFn = _default_output,
) -> int:
    """Main CLI entry point."""
    args_list = list(sys.argv[1:] if argv is None else argv)

    if not args_list or any(flag in args_list for flag in ("-help", "--help", "-h")):
        output_fn(get_manual_text())
        return 0

    if args_list[0] in ("man", "help"):
        output_fn(get_manual_text())
        return 0

    parser = build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit:
        output_fn("Invalid usage. Run 'gcallbell -help' to read the manual.")
        return 2

    project_root = get_project_root()
    with Database(get_db_path(project_root)) as db:
        if ns.command == "list":
            return cmd_list(db, output_fn=output_fn)
        if ns.command == "show":
            return cmd_show(db, ns.id, output_fn=output_fn)
        if ns.command == "add":
            return cmd_add(
                db,
                project_root,
                url_or_id=ns.url,
                custom_id=ns.custom_id,
                reauth=ns.reauth,
                fallback_minutes=ns.fallback,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        if ns.command == "remove":
            return cmd_remove(
                db,
                project_root,
                calendar_id=ns.id,
                assume_yes=ns.yes,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        if ns.command == "setup":
            return cmd_setup(
                db,
                project_root,
                reset=ns.reset,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        if ns.command == "publish":
            return cmd_publish(db, project_root, output_fn=output_fn)
        if ns.command == "unpublish":
            return cmd_unpublish(db, project_root, output_fn=output_fn)
        if ns.command == "status":
            return cmd_status(db, project_root, output_fn=output_fn)
        if ns.command == "test":
            send_test_notification()
            output_fn("Sent test Windows 11 notification.")
            return 0

    output_fn(get_manual_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
