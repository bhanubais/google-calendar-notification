"""Windows 11 native toast notifications for gcallbell."""

from __future__ import annotations

from datetime import datetime
from xml.sax.saxutils import escape

from winotify import Notification, audio

from gcallbell.open_url import build_profile_launch_url
from gcallbell.reminders import CalendarEvent
from gcallbell.scheduler import is_protocol_handler_installed


def _xml_escape(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def format_countdown(reminder_minutes: int, start_time: datetime) -> str:
    """Format a readable time-until-event string for toast messages."""
    local_start = start_time.astimezone()
    clock = local_start.strftime("%I:%M %p").lstrip("0")

    if reminder_minutes <= 0:
        return f"Starting now ({clock})"
    if reminder_minutes == 1:
        return f"Starts in 1 minute ({clock})"
    if reminder_minutes < 60:
        return f"Starts in {reminder_minutes} minutes ({clock})"

    hours, mins = divmod(reminder_minutes, 60)
    if mins == 0:
        unit = "hour" if hours == 1 else "hours"
        return f"Starts in {hours} {unit} ({clock})"
    return f"Starts in {hours}h {mins}m ({clock})"


def _resolve_launch_url(url: str, chrome_profile_dir: str, use_protocol: bool) -> str:
    if url and chrome_profile_dir and use_protocol:
        return build_profile_launch_url(url, chrome_profile_dir)
    return url


def send_event_notification(event: CalendarEvent, reminder_minutes: int) -> None:
    """Display a Windows 11 toast notification for an upcoming calendar event."""
    countdown = format_countdown(reminder_minutes, event.start_time)
    lines = [countdown, f"Calendar: {event.calendar_name}"]
    if event.location:
        lines.append(f"Location: {event.location}")

    use_protocol = bool(event.chrome_profile_dir) and is_protocol_handler_installed()
    raw_launch = event.meeting_link or event.html_link or ""
    launch_url = _resolve_launch_url(raw_launch, event.chrome_profile_dir, use_protocol)

    toast = Notification(
        app_id="Google Calendar Bell",
        title=_xml_escape(event.title),
        msg=_xml_escape("\n".join(lines)),
        duration="long",
        launch=_xml_escape(launch_url),
    )
    toast.set_audio(audio.Default, loop=False)

    if event.meeting_link:
        meeting_target = _resolve_launch_url(
            event.meeting_link, event.chrome_profile_dir, use_protocol
        )
        toast.add_actions(label="Join Meeting", launch=_xml_escape(meeting_target))
    if event.html_link and event.html_link != event.meeting_link:
        cal_target = _resolve_launch_url(
            event.html_link, event.chrome_profile_dir, use_protocol
        )
        toast.add_actions(label="Open in Calendar", launch=_xml_escape(cal_target))

    toast.show()


def send_test_notification() -> None:
    """Send a sample Windows 11 toast notification so the user can verify alerts."""
    toast = Notification(
        app_id="Google Calendar Bell",
        title="gcallbell Test Notification",
        msg="Windows 11 notifications are working! Your upcoming reminders will appear like this.",
        duration="short",
    )
    toast.set_audio(audio.Default, loop=False)
    toast.show()
