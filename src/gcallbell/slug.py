"""User-friendly short ID generation for calendars."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


_APOSTROPHE_RE = re.compile(r"['’]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_VALID_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def slugify_title(title: str, max_length: int = 24) -> str:
    """Convert a calendar title into a clean, short lowercase hyphenated slug."""
    normalized = unicodedata.normalize("NFKD", title or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    ascii_text = _APOSTROPHE_RE.sub("", ascii_text)
    slug = _NON_ALNUM_RE.sub("-", ascii_text).strip("-")
    if not slug:
        return "calendar"
    if len(slug) <= max_length:
        return slug

    # If the cut lands cleanly on a hyphen boundary, keep the full prefix.
    truncated = slug[:max_length]
    if slug[max_length] != "-" and "-" in truncated:
        word_cut = truncated.rsplit("-", 1)[0]
        if len(word_cut) >= 4:
            truncated = word_cut
    return truncated.strip("-") or "calendar"


def generate_friendly_id(
    title: str,
    existing_ids: Iterable[str],
    max_length: int = 24,
) -> str:
    """Generate a unique friendly ID like 'work-meetings' or 'work-meetings-1'."""
    taken = {item.lower() for item in existing_ids}
    base = slugify_title(title, max_length=max_length)
    if base not in taken:
        return base

    counter = 1
    while True:
        candidate = f"{base}-{counter}"
        if candidate not in taken:
            return candidate
        counter += 1


def validate_custom_id(calendar_id: str) -> str:
    """Validate and normalize a user-supplied custom calendar ID."""
    cleaned = calendar_id.strip().lower()
    if not cleaned or not _VALID_ID_RE.match(cleaned):
        raise ValueError(
            "Calendar ID must contain only lowercase letters, numbers, and hyphens "
            "(for example: 'work-meetings' or 'team-sync-1')."
        )
    return cleaned
