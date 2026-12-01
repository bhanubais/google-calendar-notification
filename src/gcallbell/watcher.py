"""Silent background daemon that polls calendars and fires Windows 11 notifications."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import time
from collections.abc import Callable
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from gcallbell.db import CalendarRecord, Database, utc_now_iso
from gcallbell.google_cal import (
    fetch_google_events,
    fetch_ics_events,
    get_valid_credentials,
)
from gcallbell.notifier import send_event_notification
from gcallbell.paths import get_db_path, get_log_path, get_pid_path, get_project_root
from gcallbell.reminders import CalendarEvent, find_due_reminders

logger = logging.getLogger("gcallbell.watcher")


EventFetcher = Callable[[CalendarRecord, datetime, int], tuple[list[CalendarEvent], list[int] | None]]
EventNotifier = Callable[[CalendarEvent, int], None]


def default_event_fetcher(
    db: Database,
    calendar: CalendarRecord,
    now: datetime,
    lookahead_hours: int,
) -> tuple[list[CalendarEvent], list[int] | None]:
    """Fetch upcoming events for either a Google Calendar or an ICS feed."""
    if calendar.source_type == "google":
        if not calendar.account_email:
            raise RuntimeError(f"Google calendar '{calendar.id}' has no linked account email.")
        creds = get_valid_credentials(db, calendar.account_email)
        account = db.get_account(calendar.account_email)
        profile_dir = (account.chrome_profile_dir or "") if account else ""
        events, default_reminders = fetch_google_events(
            creds,
            calendar,
            now,
            lookahead_hours=lookahead_hours,
            chrome_profile_dir=profile_dir,
        )
        return events, default_reminders
    if calendar.source_type == "ics":
        events = fetch_ics_events(calendar, now, lookahead_hours=lookahead_hours)
        return events, None
    raise ValueError(f"Unsupported calendar source_type: {calendar.source_type}")


class Watcher:
    """Polls active calendars and fires deduplicated Windows toast reminders."""

    def __init__(
        self,
        db: Database,
        notifier: EventNotifier = send_event_notification,
        fetcher: EventFetcher | None = None,
        poll_interval_seconds: int = 60,
        sync_interval_seconds: int = 300,
        lookahead_hours: int = 24,
        catchup_grace_minutes: int = 15,
    ) -> None:
        self.db = db
        self.notifier = notifier
        self.fetcher = fetcher or (
            lambda cal, now, hours: default_event_fetcher(self.db, cal, now, hours)
        )
        self.poll_interval_seconds = poll_interval_seconds
        self.sync_interval_seconds = sync_interval_seconds
        self.lookahead_hours = lookahead_hours
        self.catchup_grace_minutes = catchup_grace_minutes

        self._last_published_version: str | None = None
        self._last_sync_epoch: float = 0.0
        self._cached_events: list[CalendarEvent] = []
        self._stop_requested = False

    def request_stop(self) -> None:
        """Signal the loop to exit cleanly after the current cycle."""
        self._stop_requested = True

    def sync_events(self, now: datetime) -> None:
        """Refresh upcoming events from all active calendars into memory."""
        calendars = self.db.list_calendars(active_only=True)
        collected: list[CalendarEvent] = []

        for cal in calendars:
            try:
                events, updated_defaults = self.fetcher(cal, now, self.lookahead_hours)
                collected.extend(events)
                self.db.update_calendar_sync(cal.id, default_reminders=updated_defaults)
            except Exception as exc:
                logger.exception("Failed syncing calendar '%s': %s", cal.id, exc)

        self._cached_events = collected
        self.db.set_meta("last_sync_at", utc_now_iso())

    def run_once(self, now: datetime | None = None, monotonic_now: float | None = None) -> int:
        """Execute one check cycle. Returns the number of notifications sent."""
        current_dt = now or datetime.now().astimezone()
        mono = monotonic_now if monotonic_now is not None else time.monotonic()

        published_version = self.db.get_meta("published_version", "0")
        version_changed = published_version != self._last_published_version
        sync_due = (mono - self._last_sync_epoch) >= self.sync_interval_seconds

        if version_changed or sync_due or self._last_sync_epoch == 0.0:
            self.sync_events(current_dt)
            self._last_published_version = published_version
            self._last_sync_epoch = mono
            self.db.prune_old_notifications(older_than_days=30)

        due_items = find_due_reminders(
            self._cached_events,
            current_dt,
            catchup_grace_minutes=self.catchup_grace_minutes,
        )

        sent_count = 0
        for event, reminder_min in due_items:
            start_iso = event.start_time.isoformat()
            if self.db.was_notified(event.calendar_id, event.event_id, start_iso, reminder_min):
                continue
            try:
                self.notifier(event, reminder_min)
                self.db.record_notification(
                    event.calendar_id, event.event_id, start_iso, reminder_min
                )
                sent_count += 1
                logger.info(
                    "Notified [%s] '%s' (%dm before %s)",
                    event.calendar_id,
                    event.title,
                    reminder_min,
                    start_iso,
                )
            except Exception as exc:
                logger.exception(
                    "Failed sending notification for '%s': %s", event.title, exc
                )

        self.db.set_meta("watcher_heartbeat", utc_now_iso())
        return sent_count

    def run_forever(self) -> None:
        """Run the polling loop until stopped."""
        logger.info("gcallbell watcher started (PID=%s)", os.getpid())
        while not self._stop_requested:
            try:
                self.run_once()
            except Exception as exc:
                logger.exception("Unexpected error in watcher cycle: %s", exc)

            # Sleep in 1-second increments so stop signals respond quickly
            for _ in range(self.poll_interval_seconds):
                if self._stop_requested:
                    break
                time.sleep(1)
        logger.info("gcallbell watcher stopped cleanly.")


def _configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    handler.setFormatter(formatter)
    root_logger = logging.getLogger("gcallbell")
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the background gcallbell watcher daemon."""
    parser = argparse.ArgumentParser(prog="gcallbell-watcher", add_help=False)
    parser.add_argument("--home", type=str, default=None)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)

    if args.home:
        os.environ["GCALLBELL_HOME"] = args.home

    project_root = get_project_root()
    _configure_logging(get_log_path(project_root))

    pid_path = get_pid_path(project_root)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")

    with Database(get_db_path(project_root)) as db:
        db.set_meta("watcher_pid", str(os.getpid()))
        watcher = Watcher(db=db)

        def _handle_stop(signum: int, _frame: object) -> None:
            logger.info("Received signal %s; shutting down.", signum)
            watcher.request_stop()

        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)

        try:
            if args.once:
                watcher.run_once()
            else:
                watcher.run_forever()
        finally:
            try:
                pid_path.unlink(missing_ok=True)
            except OSError:
                pass
            db.set_meta("watcher_pid", "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
