"""What memory puts in front of the model.

The system prompt gets the user's profile and the index, which rarely change
and so stay in the prompt cache. Each user message gets the notes that match
it, the theses of instruments it names, and on a new session the latest
journal lines. Every recalled item says when it was saved, by whom, and from
what inputs, under a header saying memory is not evidence.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

from src.memory.journal import recent
from src.memory.store import MemoryStore, Note, limit, tokenize, utc_now
from src.memory.theses import list_theses

_META_WEIGHT = 2

RECALL_HEADER = (
    '<recalled-memories note="Saved notes, not evidence from this turn. '
    'Re-fetch any price or figure before using it; STALE notes need re-checking.">'
)


def system_section(store: MemoryStore) -> str:
    """Return the memory part of the system prompt, or ''.

    Args:
        store: Memory store.

    Returns:
        Profile and index text.
    """
    parts = []
    profile = store.profile()
    if profile:
        parts.append(
            "## About the user (USER.md, written by the user)\n\n"
            "Follow the rules listed here in every analysis and say when a request conflicts with one.\n\n"
            + profile
        )
    index = store.index()
    if index:
        parts.append("## Memory index (cross-session; use `remember` to recall or save)\n\n" + index)
    return "\n\n".join(parts) + ("\n\n" if parts else "")


_EDGE = r"(?<![A-Za-z0-9]){}(?![A-Za-z0-9.\-])"


def _symbol_patterns(symbol: str) -> tuple[re.Pattern[str], ...]:
    patterns = [re.compile(_EDGE.format(re.escape(symbol)), re.IGNORECASE)]
    base = symbol.rsplit(".", 1)[0] if "." in symbol else ""
    if base and base != symbol:
        # A one- or two-letter base ("A" of A.US) is only a ticker in capitals.
        flags = re.IGNORECASE if base.isdigit() or len(base) > 2 else 0
        patterns.append(re.compile(_EDGE.format(re.escape(base)), flags))
    return tuple(patterns)


def mentioned_symbols(text: str, symbols: set[str]) -> set[str]:
    """Return the known symbols ``text`` names.

    A listing also matches by its bare code: ``600519`` for ``600519.SH``,
    ``AAPL`` for ``AAPL.US``; a base of one or two letters only in capitals.

    Args:
        text: User message.
        symbols: Symbols that have a thesis or a note.

    Returns:
        The subset named in the text.
    """
    return {s for s in symbols if any(p.search(text) for p in _symbol_patterns(s))}


def _label(note: Note, today: date) -> str:
    bits = [note.kind, f"saved {note.updated_at.date().isoformat()}", f"by {note.source}"]
    if note.inputs:
        bits.append("after " + ", ".join(note.inputs))
    if note.stale(today):
        bits.append("STALE")
    return " · ".join(bits)


def relevant_notes(store: MemoryStore, query: str, symbols: set[str] = frozenset(), count: Optional[int] = None) -> list[Note]:
    """Rank notes by shared tokens, name and description counting double; notes on named symbols first.

    Args:
        store: Memory store.
        query: Search text.
        symbols: Symbols named in the query.
        count: Maximum notes; defaults to ``recall_results``.

    Returns:
        Best notes, highest score first, newest first on ties.
    """
    count = count or limit("recall_results")
    wanted = tokenize(query)
    scored = []
    for note in store.notes():
        score = len(wanted & note.meta_tokens) * _META_WEIGHT + len(wanted & note.body_tokens)
        if symbols & set(note.symbols):
            score += 100
        if score > 0:
            scored.append((score, note.updated_at, note))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [note for _, _, note in scored[:count]]


def recall_block(store: MemoryStore, message: str, *, new_session: bool, today: Optional[date] = None) -> str:
    """Build the block prepended to a user message, or ''.

    Args:
        store: Memory store.
        message: The user's message.
        new_session: Whether this is the first turn of a session.
        today: Reference date for staleness and due reviews.

    Returns:
        The recall block text.
    """
    today = today or utc_now().date()
    theses = {t.symbol: t for t in list_theses(store)}
    notes = store.notes()
    known = set(theses) | {s for note in notes for s in note.symbols}
    named = mentioned_symbols(message, known)
    preview = limit("recall_preview_chars")
    lines = [
        f"- [{_label(note, today)}] {note.name}: {note.body[:preview]}"
        for note in relevant_notes(store, message, named)
    ]
    lines += [
        theses[symbol].recall_text(today, limit("thesis_review_lines"))
        for symbol in sorted(named) if symbol in theses
    ]
    block = ""
    if lines:
        block = f"{RECALL_HEADER}\n" + "\n".join(lines) + "\n</recalled-memories>\n\n"
    if new_session:
        activity = recent(store)
        if activity:
            block += "<recent-activity>\n" + "\n".join(f"- {line}" for line in activity) + "\n</recent-activity>\n\n"
    return block

