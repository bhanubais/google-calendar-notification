"""Google Calendar API + optional ICS feed client."""

from __future__ import annotations

import json
import os
import re
import webbrowser
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from icalendar import Calendar as ICalParser

from gcallbell.chrome_profiles import ChromeProfileBrowser
from gcallbell.db import CalendarRecord, Database
from gcallbell.reminders import CalendarEvent, extract_google_reminder_minutes

SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]


@dataclass(slots=True)
class RemoteCalendarInfo:
    """Metadata for a Google Calendar returned by calendarList()."""

    calendar_ref: str
    name: str
    description: str
    primary: bool
    default_reminders: list[int]


def is_ics_url(value: str) -> bool:
    """Return True if the supplied string looks like an HTTP(S) .ics feed URL."""
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https"):
        return False
    return parsed.path.lower().endswith(".ics")


def extract_calendar_id_from_url(value: str) -> str:
    """Extract a Google Calendar ID from a Google Calendar URL, or return raw value."""
    raw = value.strip()
    if not raw.startswith(("http://", "https://")):
        return raw

    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    if "cid" in qs and qs["cid"]:
        return unquote(qs["cid"][0])
    if "src" in qs and qs["src"]:
        return unquote(qs["src"][0])

    # Handle /calendar/ical/<id>/public/basic.ics style URLs if someone pasted it
    match = re.search(r"/calendar/ical/([^/]+)/", parsed.path)
    if match:
        return unquote(match.group(1))
    return raw


def _parse_popup_defaults(entry: dict[str, Any]) -> list[int]:
    defaults: list[int] = []
    for item in entry.get("defaultReminders") or []:
        if item.get("method") == "popup" and item.get("minutes") is not None:
            val = int(item["minutes"])
            if val >= 0:
                defaults.append(val)
    return sorted(set(defaults), reverse=True)


OAUTH_CLIENT_META_KEY = "oauth_client_json"


def build_desktop_client_config(client_id: str, client_secret: str) -> dict[str, Any]:
    """Build a standard Google Installed/Desktop OAuth client config dictionary."""
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not csec:
        raise ValueError("Both Client ID and Client Secret are required.")
    return {
        "installed": {
            "client_id": cid,
            "client_secret": csec,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": ["http://localhost"],
        }
    }


def parse_client_config_json(raw_json: str) -> dict[str, Any]:
    """Validate and normalize a Google OAuth client secrets JSON string."""
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError("Client secrets JSON must be a JSON object.")
    section = data.get("installed") or data.get("web")
    if not isinstance(section, dict) or not section.get("client_id") or not section.get("client_secret"):
        raise ValueError(
            "Invalid OAuth client JSON: expected an 'installed' (Desktop App) block "
            "containing 'client_id' and 'client_secret'."
        )
    return data


def load_oauth_client_config(
    db: Database | None = None,
    credentials_path: Path | None = None,
) -> dict[str, Any] | None:
    """Resolve OAuth client config from env vars, SQLite meta, or credentials.json."""
    env_id = os.environ.get("GCALLBELL_CLIENT_ID", "").strip()
    env_secret = os.environ.get("GCALLBELL_CLIENT_SECRET", "").strip()
    if env_id and env_secret:
        return build_desktop_client_config(env_id, env_secret)

    if db is not None:
        stored = db.get_meta(OAUTH_CLIENT_META_KEY)
        if stored:
            try:
                return parse_client_config_json(stored)
            except (json.JSONDecodeError, ValueError):
                pass

    if credentials_path is not None and credentials_path.is_file():
        return parse_client_config_json(credentials_path.read_text(encoding="utf-8"))

    return None


def save_oauth_client_config(db: Database, client_config: dict[str, Any]) -> None:
    """Persist validated OAuth client config inside the SQLite database."""
    normalized = parse_client_config_json(json.dumps(client_config))
    db.set_meta(OAUTH_CLIENT_META_KEY, json.dumps(normalized))


def authenticate_google_account(
    credentials_path: Path | None = None,
    chrome_profile_dir: str | None = None,
    login_hint: str | None = None,
    port: int = 0,
    client_config: dict[str, Any] | None = None,
) -> tuple[str, Credentials]:
    """Run Desktop OAuth flow, optionally in a specific Chrome profile, and return (email, creds)."""
    if client_config is not None:
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    elif credentials_path is not None and credentials_path.is_file():
        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
    else:
        raise FileNotFoundError(
            "Google OAuth client configuration not found. "
            "Run 'gcallbell setup' to configure it."
        )

    browser_key: str | None = None
    if chrome_profile_dir:
        browser_key = "_gcallbell_chrome_profile"
        webbrowser.register(
            browser_key,
            None,
            ChromeProfileBrowser(profile_dir=chrome_profile_dir),
            preferred=True,
        )

    auth_kwargs: dict[str, Any] = {
        "access_type": "offline",
        "prompt": "consent",
    }
    if login_hint:
        auth_kwargs["login_hint"] = login_hint

    creds = flow.run_local_server(
        port=port,
        browser=browser_key,
        authorization_prompt_message=(
            "Opening browser for Google Calendar sign-in...\n"
            "If it did not open, visit:\n  {url}"
        ),
        success_message=(
            "Authentication complete! You may close this tab and return to gcallbell."
        ),
        **auth_kwargs,
    )

    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    primary = service.calendarList().get(calendarId="primary").execute()
    email = str(primary.get("id") or login_hint or "unknown@google").strip()
    return email, creds


def get_valid_credentials(db: Database, email: str) -> Credentials:
    """Load and refresh Google OAuth credentials for a stored account."""
    account = db.get_account(email)
    if account is None:
        raise RuntimeError(f"No stored authentication found for '{email}'. Run 'gcallbell add --reauth'.")

    info = json.loads(account.token_json)
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        db.upsert_account(email=account.email, token_json=creds.to_json())
    elif not creds.valid:
        raise RuntimeError(
            f"Stored Google token for '{email}' is no longer valid. "
            "Run 'gcallbell add --reauth' to sign in again."
        )
    return creds


def list_remote_google_calendars(creds: Credentials) -> list[RemoteCalendarInfo]:
    """Fetch all calendars visible to the authenticated Google account."""
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    items: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        resp = service.calendarList().list(pageToken=page_token).execute()
        items.extend(resp.get("items") or [])
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    result: list[RemoteCalendarInfo] = []
    for entry in items:
        result.append(
            RemoteCalendarInfo(
                calendar_ref=str(entry["id"]),
                name=str(entry.get("summaryOverride") or entry.get("summary") or entry["id"]),
                description=str(entry.get("description") or ""),
                primary=bool(entry.get("primary", False)),
                default_reminders=_parse_popup_defaults(entry),
            )
        )
    result.sort(key=lambda c: (0 if c.primary else 1, c.name.lower()))
    return result


def _parse_google_dt(
    dt_obj: dict[str, Any], local_tz: timezone | Any
) -> tuple[datetime | None, bool]:
    if "dateTime" in dt_obj:
        raw = str(dt_obj["dateTime"])
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=local_tz)
        return parsed.astimezone(local_tz), False
    if "date" in dt_obj:
        d = date.fromisoformat(str(dt_obj["date"]))
        return datetime.combine(d, time.min, tzinfo=local_tz), True
    return None, False


def _extract_meeting_link(item: dict[str, Any]) -> str:
    if item.get("hangoutLink"):
        return str(item["hangoutLink"])
    conf = item.get("conferenceData") or {}
    for entry in conf.get("entryPoints") or []:
        if entry.get("entryPointType") == "video" and entry.get("uri"):
            return str(entry["uri"])
    return ""


def fetch_google_events(
    creds: Credentials,
    calendar: CalendarRecord,
    now: datetime,
    lookahead_hours: int = 24,
    chrome_profile_dir: str = "",
) -> tuple[list[CalendarEvent], list[int]]:
    """Fetch upcoming events from Google Calendar API for the next `lookahead_hours`."""
    local_tz = now.tzinfo or datetime.now().astimezone().tzinfo
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)

    # Refresh default reminders from the upstream calendarList entry when possible
    default_reminders = list(calendar.default_reminders)
    try:
        cal_meta = service.calendarList().get(calendarId=calendar.calendar_ref).execute()
        default_reminders = _parse_popup_defaults(cal_meta)
    except Exception:
        pass

    time_min = (now - timedelta(minutes=30)).astimezone(timezone.utc).isoformat()
    time_max = (now + timedelta(hours=lookahead_hours)).astimezone(timezone.utc).isoformat()

    items: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        resp = (
            service.events()
            .list(
                calendarId=calendar.calendar_ref,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                pageToken=page_token,
            )
            .execute()
        )
        items.extend(resp.get("items") or [])
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    events: list[CalendarEvent] = []
    for item in items:
        if item.get("status") == "cancelled":
            continue
        start_dt, is_all_day = _parse_google_dt(item.get("start") or {}, local_tz)
        if start_dt is None:
            continue
        end_dt, _ = _parse_google_dt(item.get("end") or {}, local_tz)

        reminder_mins = extract_google_reminder_minutes(
            item,
            calendar_default_reminders=default_reminders,
            fallback_minutes=calendar.fallback_minutes,
            is_all_day=is_all_day,
        )
        events.append(
            CalendarEvent(
                event_id=str(item.get("id") or ""),
                calendar_id=calendar.id,
                calendar_name=calendar.name,
                title=str(item.get("summary") or "(No title)"),
                start_time=start_dt,
                end_time=end_dt,
                is_all_day=is_all_day,
                location=str(item.get("location") or ""),
                html_link=str(item.get("htmlLink") or ""),
                meeting_link=_extract_meeting_link(item),
                chrome_profile_dir=chrome_profile_dir,
                reminder_minutes=reminder_mins,
            )
        )
    return events, default_reminders


def fetch_ics_metadata(url: str, timeout: int = 15) -> tuple[str, str]:
    """Fetch an .ics feed URL and extract calendar name and description."""
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    cal = ICalParser.from_ical(resp.content)
    name = str(cal.get("X-WR-CALNAME") or urlparse(url).netloc or "ICS Calendar")
    description = str(cal.get("X-WR-CALDESC") or "")
    return name, description


def parse_ics_events(
    ics_bytes: bytes,
    calendar: CalendarRecord,
    now: datetime,
    lookahead_hours: int = 24,
) -> list[CalendarEvent]:
    """Parse upcoming VEVENT items from raw .ics bytes."""
    local_tz = now.tzinfo or datetime.now().astimezone().tzinfo
    cal = ICalParser.from_ical(ics_bytes)
    window_start = now - timedelta(minutes=30)
    window_end = now + timedelta(hours=lookahead_hours)

    events: list[CalendarEvent] = []
    for component in cal.walk("VEVENT"):
        dtstart_prop = component.get("DTSTART")
        if dtstart_prop is None:
            continue
        raw_start = dtstart_prop.dt
        if isinstance(raw_start, datetime):
            start_dt = (
                raw_start.replace(tzinfo=local_tz)
                if raw_start.tzinfo is None
                else raw_start.astimezone(local_tz)
            )
            is_all_day = False
        elif isinstance(raw_start, date):
            start_dt = datetime.combine(raw_start, time.min, tzinfo=local_tz)
            is_all_day = True
        else:
            continue

        if start_dt < window_start or start_dt > window_end:
            continue

        end_dt: datetime | None = None
        dtend_prop = component.get("DTEND")
        if dtend_prop is not None:
            raw_end = dtend_prop.dt
            if isinstance(raw_end, datetime):
                end_dt = (
                    raw_end.replace(tzinfo=local_tz)
                    if raw_end.tzinfo is None
                    else raw_end.astimezone(local_tz)
                )
            elif isinstance(raw_end, date):
                end_dt = datetime.combine(raw_end, time.min, tzinfo=local_tz)

        # Check VALARM DISPLAY triggers if present
        reminders: list[int] = []
        for sub in component.subcomponents:
            if sub.name == "VALARM":
                trigger = sub.get("TRIGGER")
                if trigger is not None and isinstance(trigger.dt, timedelta):
                    mins = int((-trigger.dt).total_seconds() // 60)
                    if mins >= 0:
                        reminders.append(mins)
        if not reminders:
            reminders = [] if is_all_day else [calendar.fallback_minutes]

        events.append(
            CalendarEvent(
                event_id=str(component.get("UID") or f"ics-{start_dt.isoformat()}"),
                calendar_id=calendar.id,
                calendar_name=calendar.name,
                title=str(component.get("SUMMARY") or "(No title)"),
                start_time=start_dt,
                end_time=end_dt,
                is_all_day=is_all_day,
                location=str(component.get("LOCATION") or ""),
                html_link=str(component.get("URL") or ""),
                meeting_link="",
                reminder_minutes=sorted(set(reminders), reverse=True),
            )
        )
    return events


def fetch_ics_events(
    calendar: CalendarRecord,
    now: datetime,
    lookahead_hours: int = 24,
    timeout: int = 15,
) -> list[CalendarEvent]:
    """Download and parse upcoming events from an .ics feed."""
    resp = requests.get(calendar.calendar_ref, timeout=timeout)
    resp.raise_for_status()
    return parse_ics_events(resp.content, calendar, now, lookahead_hours=lookahead_hours)
