"""Lightweight terminal formatting and optional ANSI styling helpers."""

from __future__ import annotations

import os
import sys

import colorama


class TerminalStyle:
    """Applies subtle ANSI colors only when writing to an interactive TTY."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        if enabled:
            colorama.just_fix_windows_console()

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)


def detect_tty_color() -> bool:
    """Return True if stdout is an interactive terminal and NO_COLOR is not set."""
    if os.environ.get("NO_COLOR"):
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def truncate_text(text: str, max_len: int) -> str:
    """Collapse newlines/whitespace and truncate with an ellipsis if needed."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 3:
        return cleaned[:max_len]
    return cleaned[: max_len - 3] + "..."


def format_table(
    headers: list[str],
    rows: list[list[str]],
    style: TerminalStyle | None = None,
    cell_stylers: list[object] | None = None,
) -> str:
    """Render an aligned plain-text table with optional header/cell styling."""
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    sep = "  "
    header_line = sep.join(h.ljust(widths[i]) for i, h in enumerate(headers))
    rule_line = sep.join("-" * widths[i] for i in range(len(headers)))
    if style is not None:
        header_line = style.bold(style.cyan(header_line))
        rule_line = style.dim(rule_line)

    lines = [header_line, rule_line]
    for row in rows:
        rendered_cells: list[str] = []
        for idx, cell in enumerate(row):
            padded = cell.ljust(widths[idx])
            if cell_stylers and idx < len(cell_stylers) and callable(cell_stylers[idx]):
                padded = cell_stylers[idx](cell, padded)
            rendered_cells.append(padded)
        lines.append(sep.join(rendered_cells))
    return "\n".join(lines)
