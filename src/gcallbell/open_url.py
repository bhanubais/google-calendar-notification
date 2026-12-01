"""Custom URL protocol handler for opening toast links in a specific Chrome profile."""

from __future__ import annotations

import sys
from urllib.parse import parse_qs, urlencode, urlparse

from gcallbell.chrome_profiles import open_url_in_chrome_profile

PROTOCOL_SCHEME = "gcallbell-open"


def build_profile_launch_url(
    target_url: str,
    chrome_profile_dir: str | None,
) -> str:
    """Wrap an HTTP(S) URL in gcallbell-open:// if a Chrome profile is specified."""
    if not target_url or not chrome_profile_dir:
        return target_url
    query = urlencode({"profile": chrome_profile_dir, "url": target_url})
    return f"{PROTOCOL_SCHEME}://open?{query}"


def parse_profile_launch_url(protocol_url: str) -> tuple[str | None, str]:
    """Extract and validate `(chrome_profile_dir, target_url)` from a protocol URI."""
    parsed = urlparse(protocol_url.strip())
    if parsed.scheme.lower() != PROTOCOL_SCHEME:
        raise ValueError(f"Unsupported protocol scheme: {parsed.scheme!r}")

    params = parse_qs(parsed.query)
    raw_target = (params.get("url") or [""])[0].strip()
    target_parsed = urlparse(raw_target)
    if target_parsed.scheme.lower() not in ("http", "https") or not target_parsed.netloc:
        raise ValueError(f"Unsafe or invalid target URL: {raw_target!r}")

    profile = (params.get("profile") or [""])[0].strip() or None
    return profile, raw_target


def main(argv: list[str] | None = None) -> int:
    """Entry point invoked by Windows when a user clicks a notification action."""
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return 1
    try:
        profile_dir, target_url = parse_profile_launch_url(args[0])
    except ValueError:
        return 1
    open_url_in_chrome_profile(target_url, profile_dir=profile_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
