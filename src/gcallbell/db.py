"""SQLite storage layer for gcallbell."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(slots=True)
class CalendarRecord:
    """Represents a configured calendar row in SQLite."""

    id: str
    source_type: str
    account_email: str | None
    calendar_ref: str
    name: str
    description: str
    default_reminders: list[int]
    fallback_minutes: int
    status: str
    added_at: str
    last_checked_at: str | None


@dataclass(slots=True)
class AccountRecord:
    """Represents an authenticated Google account in SQLite."""

    email: str
    chrome_profile_dir: str | None
    chrome_profile_name: str | None
    token_json: str
    updated_at: str


class Database:
    """Lightweight SQLite wrapper managing calendars, tokens, and notification history."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        if str(self.db_path) != ":memory:":
            try:
                mode_row = self.conn.execute("PRAGMA journal_mode;").fetchone()
                if not mode_row or str(mode_row[0]).lower() != "wal":
                    self.conn.execute("PRAGMA journal_mode = WAL;")
            except sqlite3.OperationalError:
                pass
        self.init_schema()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def init_schema(self) -> None:
        """Create tables if they do not already exist."""
        existing = self.conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('accounts', 'calendars', 'notified_events', 'meta')"
        ).fetchone()
        if existing and int(existing[0]) == 4:
            return
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    email TEXT PRIMARY KEY,
                    chrome_profile_dir TEXT,
                    chrome_profile_name TEXT,
                    token_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS calendars (
                    id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL CHECK(source_type IN ('google', 'ics')),
                    account_email TEXT,
                    calendar_ref TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    default_reminders_json TEXT NOT NULL DEFAULT '[]',
                    fallback_minutes INTEGER NOT NULL DEFAULT 10,
                    status TEXT NOT NULL CHECK(status IN ('pending_add', 'active', 'pending_remove')),
                    added_at TEXT NOT NULL,
                    last_checked_at TEXT
                );

                CREATE TABLE IF NOT EXISTS notified_events (
                    calendar_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_start_iso TEXT NOT NULL,
                    reminder_minutes INTEGER NOT NULL,
                    notified_at TEXT NOT NULL,
                    PRIMARY KEY (calendar_id, event_id, event_start_iso, reminder_minutes)
                );

                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self.conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('published_version', '0')"
            )

    # --- Accounts -------------------------------------------------------------

    def upsert_account(
        self,
        email: str,
        token_json: str,
        chrome_profile_dir: str | None = None,
        chrome_profile_name: str | None = None,
    ) -> None:
        """Insert or update an authenticated Google account's OAuth token."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO accounts (email, chrome_profile_dir, chrome_profile_name, token_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(email) DO UPDATE SET
                    chrome_profile_dir = COALESCE(excluded.chrome_profile_dir, accounts.chrome_profile_dir),
                    chrome_profile_name = COALESCE(excluded.chrome_profile_name, accounts.chrome_profile_name),
                    token_json = excluded.token_json,
                    updated_at = excluded.updated_at
                """,
                (email, chrome_profile_dir, chrome_profile_name, token_json, utc_now_iso()),
            )

    def get_account(self, email: str) -> AccountRecord | None:
        """Fetch an account by email address."""
        row = self.conn.execute(
            "SELECT * FROM accounts WHERE LOWER(email) = LOWER(?)", (email,)
        ).fetchone()
        if row is None:
            return None
        return AccountRecord(
            email=row["email"],
            chrome_profile_dir=row["chrome_profile_dir"],
            chrome_profile_name=row["chrome_profile_name"],
            token_json=row["token_json"],
            updated_at=row["updated_at"],
        )

    def list_accounts(self) -> list[AccountRecord]:
        """List all saved Google accounts."""
        rows = self.conn.execute("SELECT * FROM accounts ORDER BY email").fetchall()
        return [
            AccountRecord(
                email=r["email"],
                chrome_profile_dir=r["chrome_profile_dir"],
                chrome_profile_name=r["chrome_profile_name"],
                token_json=r["token_json"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    # --- Calendars ------------------------------------------------------------

    @staticmethod
    def _row_to_calendar(row: sqlite3.Row) -> CalendarRecord:
        try:
            reminders = json.loads(row["default_reminders_json"] or "[]")
        except json.JSONDecodeError:
            reminders = []
        return CalendarRecord(
            id=row["id"],
            source_type=row["source_type"],
            account_email=row["account_email"],
            calendar_ref=row["calendar_ref"],
            name=row["name"],
            description=row["description"],
            default_reminders=[int(x) for x in reminders],
            fallback_minutes=int(row["fallback_minutes"]),
            status=row["status"],
            added_at=row["added_at"],
            last_checked_at=row["last_checked_at"],
        )

    def all_calendar_ids(self) -> list[str]:
        """Return all existing calendar IDs."""
        rows = self.conn.execute("SELECT id FROM calendars").fetchall()
        return [r["id"] for r in rows]

    def add_calendar(
        self,
        calendar_id: str,
        source_type: str,
        calendar_ref: str,
        name: str,
        description: str = "",
        account_email: str | None = None,
        default_reminders: list[int] | None = None,
        fallback_minutes: int = 10,
        status: str = "pending_add",
    ) -> CalendarRecord:
        """Stage (or insert) a new calendar."""
        now = utc_now_iso()
        reminders_json = json.dumps(default_reminders or [])
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO calendars (
                    id, source_type, account_email, calendar_ref, name, description,
                    default_reminders_json, fallback_minutes, status, added_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    calendar_id,
                    source_type,
                    account_email,
                    calendar_ref,
                    name,
                    description,
                    reminders_json,
                    fallback_minutes,
                    status,
                    now,
                ),
            )
        record = self.get_calendar(calendar_id)
        assert record is not None
        return record

    def get_calendar(self, calendar_id: str) -> CalendarRecord | None:
        """Retrieve a single calendar by friendly ID."""
        row = self.conn.execute(
            "SELECT * FROM calendars WHERE LOWER(id) = LOWER(?)", (calendar_id,)
        ).fetchone()
        return self._row_to_calendar(row) if row else None

    def find_calendar_by_ref(
        self, calendar_ref: str, account_email: str | None = None
    ) -> CalendarRecord | None:
        """Find an existing calendar matching the same Google calendar ref / URL."""
        if account_email:
            row = self.conn.execute(
                """
                SELECT * FROM calendars
                WHERE calendar_ref = ? AND LOWER(COALESCE(account_email, '')) = LOWER(?)
                """,
                (calendar_ref, account_email),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM calendars WHERE calendar_ref = ?", (calendar_ref,)
            ).fetchone()
        return self._row_to_calendar(row) if row else None

    def list_calendars(self, active_only: bool = False) -> list[CalendarRecord]:
        """List configured calendars."""
        if active_only:
            rows = self.conn.execute(
                "SELECT * FROM calendars WHERE status = 'active' ORDER BY added_at, id"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM calendars ORDER BY added_at, id"
            ).fetchall()
        return [self._row_to_calendar(r) for r in rows]

    def mark_calendar_for_removal(self, calendar_id: str) -> str:
        """Stage an active calendar for removal, or immediately drop an unpublished one.

        Returns 'deleted' if dropped immediately, or 'pending_remove' if staged.
        """
        cal = self.get_calendar(calendar_id)
        if cal is None:
            raise KeyError(f"Calendar '{calendar_id}' not found.")
        with self.conn:
            if cal.status == "pending_add":
                self.conn.execute("DELETE FROM calendars WHERE id = ?", (cal.id,))
                return "deleted"
            self.conn.execute(
                "UPDATE calendars SET status = 'pending_remove' WHERE id = ?", (cal.id,)
            )
        return "pending_remove"

    def restore_pending_removal(self, calendar_id: str) -> None:
        """Restore a calendar marked pending_remove back to active."""
        with self.conn:
            self.conn.execute(
                "UPDATE calendars SET status = 'active' WHERE id = ? AND status = 'pending_remove'",
                (calendar_id,),
            )

    def count_pending_changes(self) -> int:
        """Count calendars waiting to be published."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM calendars WHERE status IN ('pending_add', 'pending_remove')"
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def publish_changes(self) -> tuple[int, int, int]:
        """Commit pending additions and removals, and bump published_version.

        Returns (activated_count, removed_count, new_version).
        """
        with self.conn:
            cur_add = self.conn.execute(
                "UPDATE calendars SET status = 'active' WHERE status = 'pending_add'"
            )
            cur_rem = self.conn.execute(
                "DELETE FROM calendars WHERE status = 'pending_remove'"
            )
            current_ver = int(self.get_meta("published_version", "0") or "0")
            new_ver = current_ver + 1
            self.conn.execute(
                """
                INSERT INTO meta (key, value) VALUES ('published_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(new_ver),),
            )
            return cur_add.rowcount, cur_rem.rowcount, new_ver

    def update_calendar_sync(
        self,
        calendar_id: str,
        default_reminders: list[int] | None = None,
        name: str | None = None,
        description: str | None = None,
    ) -> None:
        """Update last_checked_at and optional metadata after syncing from upstream."""
        now = utc_now_iso()
        fields = ["last_checked_at = ?"]
        params: list[Any] = [now]
        if default_reminders is not None:
            fields.append("default_reminders_json = ?")
            params.append(json.dumps(default_reminders))
        if name is not None:
            fields.append("name = ?")
            params.append(name)
        if description is not None:
            fields.append("description = ?")
            params.append(description)
        params.append(calendar_id)
        with self.conn:
            self.conn.execute(
                f"UPDATE calendars SET {', '.join(fields)} WHERE id = ?",
                params,
            )

    # --- Notification deduplication ------------------------------------------

    def was_notified(
        self,
        calendar_id: str,
        event_id: str,
        event_start_iso: str,
        reminder_minutes: int,
    ) -> bool:
        """Check whether a notification has already fired for this occurrence."""
        row = self.conn.execute(
            """
            SELECT 1 FROM notified_events
            WHERE calendar_id = ? AND event_id = ? AND event_start_iso = ? AND reminder_minutes = ?
            """,
            (calendar_id, event_id, event_start_iso, reminder_minutes),
        ).fetchone()
        return row is not None

    def record_notification(
        self,
        calendar_id: str,
        event_id: str,
        event_start_iso: str,
        reminder_minutes: int,
    ) -> None:
        """Mark a specific event reminder as notified."""
        with self.conn:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO notified_events (
                    calendar_id, event_id, event_start_iso, reminder_minutes, notified_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (calendar_id, event_id, event_start_iso, reminder_minutes, utc_now_iso()),
            )

    def prune_old_notifications(self, older_than_days: int = 30) -> int:
        """Remove old notification history records."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=older_than_days)
        ).replace(microsecond=0).isoformat()
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM notified_events WHERE notified_at < ?", (cutoff,)
            )
            return cur.rowcount

    # --- Metadata -------------------------------------------------------------

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """Get a metadata value by key."""
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        """Upsert a metadata key-value pair."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
