"""Command-line interface for gcallbell."""

from __future__ import annotations

import argparse
import difflib
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from gcallbell.chrome_profiles import ChromeProfile, discover_chrome_profiles
from gcallbell.db import Database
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
from gcallbell.ui import TerminalStyle, detect_tty_color, format_table, truncate_text


InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]

_CANCEL_SENTINEL = object()


def _default_input(prompt: str) -> str:
    return input(prompt)


def _default_output(text: str) -> None:
    print(text)


def _make_style(output_fn: OutputFn) -> TerminalStyle:
    return TerminalStyle(enabled=(output_fn is _default_output and detect_tty_color()))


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


def _format_added_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_str


def _suggest_similar_ids(db: Database, missing_id: str) -> str:
    matches = difflib.get_close_matches(missing_id.lower(), db.all_calendar_ids(), n=3, cutoff=0.45)
    if not matches:
        return "Run 'gcallbell list' to see available IDs."
    return f"Did you mean: {', '.join(matches)}? (Run 'gcallbell list' to see all IDs.)"


def _prompt_publish_if_needed(
    db: Database,
    project_root: Path,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> None:
    pending = db.count_pending_changes()
    if pending == 0:
        return
    style = _make_style(output_fn)
    noun = "change" if pending == 1 else "changes"
    if _prompt_yes_no(
        f"\nYou have {pending} unpublished {noun}. Publish to the background watcher now? [Y/n]: ",
        default=True,
        input_fn=input_fn,
        output_fn=output_fn,
    ):
        cmd_publish(db, project_root, output_fn=output_fn)
    else:
        output_fn(
            style.yellow(
                "Changes saved as pending. Run 'gcallbell publish' when ready to activate them."
            )
        )


def _choose_chrome_profile(
    profiles: list[ChromeProfile],
    input_fn: InputFn,
    output_fn: OutputFn,
    signed_in_emails: set[str] | None = None,
) -> ChromeProfile | None | object:
    style = _make_style(output_fn)
    if not profiles:
        output_fn("No Chrome profiles detected; opening default system browser for Google login.")
        return None

    signed_in = {e.lower() for e in (signed_in_emails or set())}
    output_fn(style.bold("\nSelect a Chrome profile / email for Google authentication:"))
    for idx, prof in enumerate(profiles, start=1):
        suffix = ""
        if prof.email and prof.email.lower() in signed_in:
            suffix = style.green("  (already signed in)")
        output_fn(f"  [{idx}] {prof.display_label()}{suffix}")
    fallback_idx = len(profiles) + 1
    output_fn(f"  [{fallback_idx}] Default system browser / another account")
    output_fn(style.dim("  [q] Cancel"))

    while True:
        choice = input_fn(f"Enter choice [1-{fallback_idx} or q]: ").strip()
        if choice.lower() in ("q", "quit", "cancel"):
            return _CANCEL_SENTINEL
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(profiles):
                return profiles[num - 1]
            if num == fallback_idx:
                return None
        output_fn(f"Please enter a number between 1 and {fallback_idx} (or 'q' to cancel).")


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
    style = _make_style(output_fn)
    output_fn(style.bold("\nAvailable Google Calendars:"))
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
    output_fn(style.dim("  [q] Cancel"))

    prompt = (
        f"Select calendar(s) to add [1-{len(calendars)}] (e.g. 1, 1,3, 1-3, 'all', or 'q'): "
        if allow_multiple
        else f"Select calendar to add [1-{len(calendars)} or 'q']: "
    )

    while True:
        choice = input_fn(prompt).strip()
        if choice.lower() in ("q", "quit", "cancel"):
            return []
        try:
            indices = _parse_selection_indices(choice, len(calendars))
        except ValueError as exc:
            output_fn(f"{exc} Try again.")
            continue
        if not allow_multiple and len(indices) > 1:
            output_fn("Only one calendar can be selected when using --id.")
            continue
        return [calendars[i] for i in indices]


def _render_suggestions(
    output_fn: OutputFn,
    style: TerminalStyle,
    suggestions: list[tuple[str, str]],
) -> None:
    output_fn("")
    output_fn(style.bold("Suggestions:"))
    width = max(len(cmd) for cmd, _ in suggestions) + 2
    for cmd, desc in suggestions:
        output_fn(f"  {style.cyan(cmd.ljust(width))}{style.dim(desc)}")


def cmd_list(db: Database, output_fn: OutputFn = _default_output) -> int:
    """List all configured calendars."""
    style = _make_style(output_fn)
    calendars = db.list_calendars()
    if not calendars:
        output_fn("No calendars configured yet.")
        _render_suggestions(
            output_fn,
            style,
            [
                ("gcallbell add", "Add your Google Calendars (or an .ics URL)"),
                ("gcallbell setup", "Run the one-time Google OAuth setup wizard"),
                ("gcallbell test", "Send a sample Windows 11 notification"),
                ("gcallbell -help", "Read the full gcallbell manual"),
            ],
        )
        return 0

    rows: list[list[str]] = []
    active_count = 0
    pending_count = 0

    for cal in calendars:
        if cal.status == "active":
            active_count += 1
        else:
            pending_count += 1

        email_display = truncate_text(cal.account_email or "(ics feed)", 32)
        name_display = truncate_text(cal.name, 28)
        desc_display = truncate_text(cal.description, 36) or "-"
        status_label = {
            "active": "active",
            "pending_add": "pending add",
            "pending_remove": "pending remove",
        }.get(cal.status, cal.status)
        rows.append(
            [
                cal.id,
                name_display,
                email_display,
                desc_display,
                _format_added_time(cal.added_at),
                status_label,
            ]
        )

    def _style_id(_raw: str, padded: str) -> str:
        return style.bold(padded)

    def _style_status(raw: str, padded: str) -> str:
        if raw == "active":
            return style.green(padded)
        if raw == "pending add":
            return style.yellow(padded)
        if raw == "pending remove":
            return style.red(padded)
        return padded

    output_fn(
        format_table(
            ["ID", "NAME", "EMAIL", "DESCRIPTION", "ADDED", "STATUS"],
            rows,
            style=style,
            cell_stylers=[_style_id, None, None, None, None, _style_status],
        )
    )

    summary_parts = [f"{active_count} active"]
    if pending_count:
        summary_parts.append(f"{pending_count} pending")
    noun = "calendar" if len(calendars) == 1 else "calendars"
    output_fn(f"\nTotal: {len(calendars)} {noun} ({', '.join(summary_parts)})")

    suggestions: list[tuple[str, str]] = []
    if pending_count:
        suggestions.append(
            ("gcallbell publish", f"Apply {pending_count} pending change(s) to the watcher")
        )
    suggestions.extend(
        [
            ("gcallbell add", "Add more Google Calendars (or an .ics URL)"),
            ("gcallbell show <id>", "View details and upcoming events for a calendar"),
            ("gcallbell remove <id>", "Remove one or more calendars"),
            ("gcallbell status", "Check background watcher and Windows startup status"),
            ("gcallbell -help", "View all commands and options"),
        ]
    )
    _render_suggestions(output_fn, style, suggestions)
    return 0


def cmd_show(
    db: Database,
    calendar_id: str,
    output_fn: OutputFn = _default_output,
) -> int:
    """Show detailed information about a configured calendar."""
    style = _make_style(output_fn)
    cal = db.get_calendar(calendar_id)
    if cal is None:
        output_fn(style.red(f"Error: Calendar '{calendar_id}' not found."))
        output_fn(_suggest_similar_ids(db, calendar_id))
        return 1

    reminders_desc = (
        ", ".join(f"{m} min before" for m in cal.default_reminders)
        if cal.default_reminders
        else f"None in Google (uses {cal.fallback_minutes} min fallback)"
    )

    output_fn(style.bold(f"=== Calendar: {cal.id} ==="))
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
            output_fn(style.bold("\nUpcoming Events (next 24h):"))
            for ev in events[:5]:
                when = ev.start_time.strftime("%Y-%m-%d %I:%M %p")
                rem_str = (
                    ", ".join("at start" if m == 0 else f"{m}m before" for m in ev.reminder_minutes)
                    or "none"
                )
                output_fn(f"  - {when} | {ev.title} (notify: {rem_str})")
        else:
            output_fn("\nUpcoming Events (next 24h): None")
    except Exception as exc:
        output_fn(style.yellow(f"\nUpcoming events preview unavailable ({exc})."))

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
    """Authenticate (if needed) and add one or more Google Calendars or an .ics feed."""
    style = _make_style(output_fn)
    if fallback_minutes < 0:
        output_fn(style.red("Error: --fallback must be 0 or greater."))
        return 1

    existing_ids = db.all_calendar_ids()
    if custom_id:
        try:
            chosen_id = validate_custom_id(custom_id)
        except ValueError as exc:
            output_fn(style.red(f"Error: {exc}"))
            return 1
        if chosen_id in {cid.lower() for cid in existing_ids}:
            output_fn(style.red(f"Error: Calendar ID '{chosen_id}' already exists."))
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
            output_fn(style.red(f"Error fetching .ics calendar from '{ics_url}': {exc}"))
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
        output_fn(style.green(f"Added .ics calendar '{cal.id}' ({cal.name})."))
        _prompt_publish_if_needed(db, project_root, input_fn, output_fn)
        return 0

    # Case 2: Google Calendar via Chrome profile picker + OAuth
    profiles = (
        chrome_profiles_override
        if chrome_profiles_override is not None
        else discover_chrome_profiles()
    )
    signed_in_emails = {acct.email for acct in db.list_accounts()}
    chosen_profile = _choose_chrome_profile(
        profiles, input_fn, output_fn, signed_in_emails=signed_in_emails
    )
    if chosen_profile is _CANCEL_SENTINEL:
        output_fn("Cancelled.")
        return 0
    selected_profile = chosen_profile if isinstance(chosen_profile, ChromeProfile) else None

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
            output_fn(style.red(f"Error during Google authentication: {exc}"))
            if "access_denied" in str(exc).lower():
                output_fn(
                    style.yellow(
                        "Hint: If your Google OAuth app is in 'Testing' mode, add your email under:\n"
                        "  Google Cloud Console -> Google Auth Platform -> Audience -> Test users\n"
                        "  (https://console.cloud.google.com/auth/audience)"
                    )
                )
            return 1

        db.upsert_account(
            email=account_email,
            token_json=creds.to_json(),
            chrome_profile_dir=selected_profile.profile_dir if selected_profile else None,
            chrome_profile_name=selected_profile.profile_name if selected_profile else None,
        )
        output_fn(style.green(f"Authenticated successfully as {account_email}."))

    try:
        remote_calendars = list_remote_google_calendars(creds)
    except Exception as exc:
        output_fn(style.red(f"Error listing Google Calendars for {account_email}: {exc}"))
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
        if not selected_cals:
            output_fn("Cancelled.")
            return 0

    for target_cal in selected_cals:
        existing_cal = db.find_calendar_by_ref(target_cal.calendar_ref, account_email=account_email)
        if existing_cal is not None:
            if existing_cal.status == "pending_remove":
                db.restore_pending_removal(existing_cal.id)
                output_fn(style.green(f"Restored calendar '{existing_cal.id}' ({existing_cal.name})."))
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
        output_fn(style.green(f"Added calendar '{cal.id}' ({cal.name})."))

    _prompt_publish_if_needed(db, project_root, input_fn, output_fn)
    return 0


def cmd_remove(
    db: Database,
    project_root: Path,
    calendar_id: str | Sequence[str],
    assume_yes: bool = False,
    input_fn: InputFn = _default_input,
    output_fn: OutputFn = _default_output,
) -> int:
    """Confirm and remove one or more calendars."""
    style = _make_style(output_fn)
    ids = [calendar_id] if isinstance(calendar_id, str) else list(calendar_id)

    targets = []
    for cid in ids:
        cal = db.get_calendar(cid)
        if cal is None:
            output_fn(style.red(f"Error: Calendar '{cid}' not found."))
            output_fn(_suggest_similar_ids(db, cid))
            return 1
        targets.append(cal)

    if not assume_yes:
        if len(targets) == 1:
            prompt = f"Are you sure you want to remove '{targets[0].id}' ({targets[0].name})? [y/N]: "
        else:
            names = ", ".join(c.id for c in targets)
            prompt = f"Are you sure you want to remove {len(targets)} calendars ({names})? [y/N]: "
        confirmed = _prompt_yes_no(
            prompt,
            default=False,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if not confirmed:
            output_fn("Removal cancelled.")
            return 0

    for cal in targets:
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
    """Publish pending calendar changes and sync the Windows background watcher."""
    style = _make_style(output_fn)
    activated, removed, new_ver = db.publish_changes()
    os_result = publish_to_os(project_root)
    db.set_meta("watcher_pid", str(os_result["watcher_pid"]))

    output_fn(
        style.green(
            f"Published configuration v{new_ver} "
            f"(activated: {activated}, removed: {removed})."
        )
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
    """Stop the background watcher and remove the Windows startup registration."""
    style = _make_style(output_fn)
    result = unpublish_from_os(project_root, db=db)
    if result["process_stopped"]:
        output_fn("Stopped running background watcher process.")
    else:
        output_fn("Background watcher was not running.")

    output_fn(result["task_message"])
    output_fn(
        style.dim(
            "\nOS cleanup complete. Your local folder and SQLite database were kept intact.\n"
            f"If you want to uninstall completely, you can also delete:\n  {project_root}"
        )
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
    """Display background watcher, Windows startup, and database status."""
    style = _make_style(output_fn)
    status = get_watcher_status(project_root)
    active_count = len(db.list_calendars(active_only=True))
    pending_count = db.count_pending_changes()
    pub_ver = db.get_meta("published_version", "0")
    last_sync = db.get_meta("last_sync_at")
    heartbeat = db.get_meta("watcher_heartbeat")
    oauth_configured = load_oauth_client_config(db, get_credentials_path(project_root)) is not None

    watcher_str = (
        style.green(f"Running (PID {status['pid']})")
        if status["running"]
        else style.yellow("Stopped")
    )
    startup_str = (
        style.green(f"Installed ({status['task_name']})")
        if status["task_installed"]
        else style.yellow("Not installed")
    )
    oauth_str = (
        style.green("Configured")
        if oauth_configured
        else style.yellow("Not configured (run gcallbell setup)")
    )

    output_fn(style.bold("=== gcallbell Status ==="))
    lines = [
        f"OAuth Client:     {oauth_str}",
        f"Watcher Process:  {watcher_str}",
        f"Windows Startup:  {startup_str}",
        f"Published Ver:    v{pub_ver}",
        f"Active Calendars: {active_count}",
        f"Pending Changes:  {pending_count}",
        f"Last Sync:        {_format_added_time(last_sync) if last_sync else 'Never'}",
        f"Last Heartbeat:   {_format_added_time(heartbeat) if heartbeat else 'Never'}",
        f"Database Path:    {get_db_path(project_root)}",
        f"Log File:         {get_log_path(project_root)}",
    ]
    output_fn("\n".join(lines))

    suggestions: list[tuple[str, str]] = []
    if not status["running"] or pending_count:
        suggestions.append(("gcallbell publish", "Start watcher and apply any pending changes"))
    suggestions.extend(
        [
            ("gcallbell list", "View configured calendars"),
            ("gcallbell test", "Send a test Windows 11 notification"),
        ]
    )
    _render_suggestions(output_fn, style, suggestions)
    return 0


def _render_quick_overview(output_fn: OutputFn) -> None:
    style = _make_style(output_fn)
    output_fn(style.bold("gcallbell — Google Calendar Bell for Windows 11"))
    _render_suggestions(
        output_fn,
        style,
        [
            ("gcallbell list", "List configured calendars"),
            ("gcallbell add", "Add Google Calendars or an .ics feed"),
            ("gcallbell show <id>", "Show details & upcoming events"),
            ("gcallbell remove <id>", "Remove one or more calendars"),
            ("gcallbell publish", "Apply changes & enable Windows startup"),
            ("gcallbell unpublish", "Stop watcher & remove Windows startup"),
            ("gcallbell setup", "Run one-time Google OAuth setup"),
            ("gcallbell status", "Check watcher & sync status"),
            ("gcallbell test", "Send a test Windows 11 notification"),
            ("gcallbell -help", "Show the full manual"),
        ],
    )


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
    rem_p.add_argument("ids", nargs="+")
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

    if not args_list:
        _render_quick_overview(output_fn)
        return 0

    if any(flag in args_list for flag in ("-help", "--help", "-h")):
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
                calendar_id=ns.ids,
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

    _render_quick_overview(output_fn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
