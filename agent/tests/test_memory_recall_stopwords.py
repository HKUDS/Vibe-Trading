"""Recall stopwords load as strings (#2523: unquoted YAML 1.1 ``no``/``on`` became booleans)."""

from __future__ import annotations

from pathlib import Path

from src.memory import store
from src.memory.recall import relevant_notes
from src.memory.store import MemoryStore


def test_every_configured_stopword_loads_as_a_string() -> None:
    words = store.settings()["recall_stopwords"]
    assert [w for w in words if not isinstance(w, str)] == []
    assert {"no", "on"} <= set(words)


def test_a_stopword_only_overlap_recalls_nothing(tmp_path: Path) -> None:
    mem = MemoryStore(tmp_path / "memory")
    mem.save("Holiday calendar", "US markets are closed on 2026-12-25 for Christmas.", "context", source="user")
    assert "on" not in store.tokenize("How do I turn on dark mode?")
    assert relevant_notes(mem, "How do I turn on dark mode?") == []
    assert [n.name for n in relevant_notes(mem, "Are markets closed for Christmas?")] == ["Holiday calendar"]
