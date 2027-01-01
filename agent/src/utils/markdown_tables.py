"""Pipe-table parsing and plain-text rendering shared by message surfaces."""

from __future__ import annotations

import re
import unicodedata

_CELL_FORMATTING = tuple(re.compile(pattern) for pattern in (
    r"\*\*(.+?)\*\*", r"__(.+?)__", r"~~(.+?)~~", r"`([^`]+)`",
))


def split_pipe_row(line: str) -> list[str]:
    """Split a pipe-delimited row while retaining empty edge cells.

    Args:
        line: A Markdown table row with optional outer pipes.

    Returns:
        Trimmed cells with only the row's outermost pipes removed.
    """
    # Odd runs escape the pipe. Each pair before it represents a literal slash.
    text = line.strip()
    parts = []
    start = 0
    fragments = []
    for match in re.finditer(r"\|", text):
        chunk = text[start:match.start()]
        plain = chunk.rstrip("\\")
        count = len(chunk) - len(plain)
        fragments.append(plain + "\\" * (count // 2))
        if count % 2:
            fragments.append("|")
        else:
            parts.append("".join(fragments))
            fragments.clear()
        start = match.end()
    parts.append("".join(fragments) + text[start:])
    if parts and parts[0] == "":
        parts = parts[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    return [cell.strip() for cell in parts]


def render_plain_table(table_lines: list[str]) -> str:
    """Align a Markdown table for Signal text or Telegram preformatted HTML.

    Args:
        table_lines: Contiguous pipe-table lines including their separator.

    Returns:
        Fixed-width text with CJK cell widths and inline formatting removed.
        Lines without a separator are returned unchanged.
    """
    def width(text: str) -> int:
        return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)

    rows: list[list[str]] = []
    has_separator = False
    for line in table_lines:
        raw_cells = split_pipe_row(line)
        if raw_cells and all(re.match(r"^:?-+:?$", cell) for cell in raw_cells):
            has_separator = True
            continue
        cells = raw_cells
        for pattern in _CELL_FORMATTING:
            cells = [pattern.sub(r"\1", cell) for cell in cells]
        cells = [cell.strip() for cell in cells]
        rows.append(cells)
    if not rows or not has_separator:
        return "\n".join(table_lines)

    columns = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (columns - len(row)))
    widths = [max(width(row[column]) for row in rows) for column in range(columns)]

    def render_row(cells: list[str]) -> str:
        return "  ".join(f"{cell}{' ' * (size - width(cell))}" for cell, size in zip(cells, widths))

    output = [render_row(rows[0]), "  ".join("─" * size for size in widths)]
    output.extend(render_row(row) for row in rows[1:])
    return "\n".join(output)
