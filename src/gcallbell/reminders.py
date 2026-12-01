"""Event models, Google reminder extraction, and due-notification logic."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


@dataclass(slots=True)
class CalendarEvent:
    """Normalized upcoming calendar event across Google Calendar and ICS sources."""

    event_id: str
    calendar_id: str
    calendar_name: str
    title: str
    start_time: datetime
    end_time: datetime | None = None
    is_all_day: bool = False
    location: str = ""
    html_link: str = ""
    meeting_link: str = ""
    chrome_profile_dir: str = ""
    reminder_minutes: list[int] = field(default_factory=list)


def extract_google_reminder_minutes(
    event_dict: dict[str, Any],
    calendar_default_reminders: list[int],
    fallback_minutes: int = 10,
    is_all_day: bool = False,
) -> list[int]:
    """Determine popup reminder offsets (in minutes) for a Google Calendar event.

    Priority:
    1. Event-level popup reminder overrides (if useDefault is False).
    2. Calendar-level default popup reminders (if useDefault is True).
    3. Fallback to `fallback_minutes` (10 min by default) for timed events.
       All-day events without explicit popup reminders return [] to avoid
       noisy 23:50 midnight alerts.
    """
    reminders = event_dict.get("reminders") or {}
    use_default = bool(reminders.get("useDefault", True))

    minutes: list[int] = []
    if use_default:
        minutes = [int(m) for m in calendar_default_reminders if m is not None and int(m) >= 0]
    else:
        for item in reminders.get("overrides") or []:
            if item.get("method") == "popup" and item.get("minutes") is not None:
                val = int(item["minutes"])
                if val >= 0:
                    minutes.append(val)

    if not minutes:
        if is_all_day:
            return []
        return [fallback_minutes]

    # Deduplicate and sort descending (earlier alerts first)
    return sorted(set(minutes), reverse=True)


def find_due_reminders(
    events: Iterable[CalendarEvent],
    now: datetime,
    catchup_grace_minutes: int = 15,
) -> list[tuple[CalendarEvent, int]]:
    """Return `(event, reminder_minutes)` pairs that are due at `now`.

    Handles wake-from-sleep catch-up within `catchup_grace_minutes` as long as
    the event hasn't already started (or within 2 minutes for 0-minute reminders).
    """
    due: list[tuple[CalendarEvent, int]] = []
    grace = timedelta(minutes=catchup_grace_minutes)

    for event in events:
        for minutes in event.reminder_minutes:
            trigger_at = event.start_time - timedelta(minutes=minutes)
            # For 0-minute ("at start") alerts, allow a small 2-minute window after start.
            latest_cutoff = (
                event.start_time + timedelta(minutes=2)
                if minutes == 0
                else event.start_time
            )
            if now < trigger_at:
                continue
            if now >= latest_cutoff:
                continue
            if now - trigger_at > grace:
                continue
            due.append((event, minutes))

    return due
