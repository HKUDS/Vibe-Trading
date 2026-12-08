"""Research journal: one line per finished turn, one file per UTC day.

Written without an LLM call from facts the turn already has. Never loaded
whole into context: a new session sees the last few lines, and recall can
search it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from src.memory.store import MemoryStore, find_sensitive, limit, tokenize, utc_now


def append(
    store: MemoryStore,
    question: str,
    *,
    status: str,
    symbols: Iterable[str] = (),
    run_dir: Optional[str] = None,
    session_id: str = "",
) -> Optional[Path]:
    """Append one line for a finished turn.

    Args:
        store: Memory store.
        question: The user's message.
        status: Terminal status of the turn.
        symbols: Instruments the turn was about.
        run_dir: Run directory, when the turn produced one.
        session_id: Session the turn belongs to.

    Returns:
        The journal file, or None when the question was empty or held a secret.
    """
    text = " ".join(question.split())
    if not text or find_sensitive(text):
        return None
    now = utc_now()
    cap = limit("journal_question_chars")
    parts = [now.strftime("%H:%M UTC"), session_id[:8] or "-", status, text[:cap] + ("…" if len(text) > cap else "")]
    tickers = sorted({s.upper() for s in symbols if s})
    if tickers:
        parts.append("symbols: " + ", ".join(tickers))
    if run_dir:
        parts.append(f"run: {run_dir}")
    path = store.journal_dir / f"{now.date().isoformat()}.md"
    with path.open("a", encoding="utf-8") as handle:
        handle.write("- " + " · ".join(parts) + "\n")
    return path


def _lines_newest_first(store: MemoryStore) -> Iterable[str]:
    for path in sorted(store.journal_dir.glob("*.md"), reverse=True):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in reversed(lines):
            if line.startswith("- "):
                yield f"{path.stem} {line[2:]}"


def recent(store: MemoryStore, count: Optional[int] = None) -> list[str]:
    """Return the newest journal lines, newest first.

    Args:
        store: Memory store.
        count: How many lines; defaults to ``recent_activity_lines``.

    Returns:
        Lines prefixed with their date.
    """
    count = count or limit("recent_activity_lines")
    lines: list[str] = []
    for line in _lines_newest_first(store):
        lines.append(line)
        if len(lines) >= count:
            break
    return lines


def search(store: MemoryStore, query: str, count: int = 5) -> list[str]:
    """Return journal lines sharing the most tokens with ``query``, newest first on ties.

    Args:
        store: Memory store.
        query: Search text.
        count: Maximum lines.

    Returns:
        Matching lines prefixed with their date.
    """
    wanted = tokenize(query)
    if not wanted:
        return []
    scored = [
        (len(wanted & tokenize(line)), -order, line)
        for order, line in enumerate(_lines_newest_first(store))
    ]
    return [line for score, _, line in sorted(scored, reverse=True) if score > 0][:count]
