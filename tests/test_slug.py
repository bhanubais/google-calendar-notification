"""Unit tests for friendly ID generation."""

import pytest

from gcallbell.slug import generate_friendly_id, slugify_title, validate_custom_id


def test_slugify_basic_and_punctuation():
    assert slugify_title("Work Meetings") == "work-meetings"
    assert slugify_title("Bhanu's Team Sync (Daily)!") == "bhanus-team-sync-daily"
    assert slugify_title("   ") == "calendar"
    assert slugify_title("🎉📅") == "calendar"


def test_slugify_truncates_on_word_boundary():
    slug = slugify_title("Engineering Architecture Review Weekly Sync", max_length=24)
    assert len(slug) <= 24
    assert slug == "engineering-architecture"


def test_generate_friendly_id_appends_incrementing_integers():
    existing = []
    first = generate_friendly_id("Team Sync", existing)
    assert first == "team-sync"
    existing.append(first)

    second = generate_friendly_id("Team Sync", existing)
    assert second == "team-sync-1"
    existing.append(second)

    third = generate_friendly_id("Team Sync", existing)
    assert third == "team-sync-2"


def test_validate_custom_id():
    assert validate_custom_id("Work-Main-1") == "work-main-1"
    with pytest.raises(ValueError):
        validate_custom_id("bad id with spaces")
    with pytest.raises(ValueError):
        validate_custom_id("")
