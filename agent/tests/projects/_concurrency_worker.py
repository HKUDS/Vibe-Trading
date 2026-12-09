"""Worker process for the multi-process write test."""

from __future__ import annotations

import os
import sys


def write(root: str, home: str, note_id: str, project_id: str, worker: int, rounds: int) -> None:
    """Append note revisions, ideas and edges from a separate process."""
    os.environ["VIBE_TRADING_HOME"] = home
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
    from src.projects import ProjectStore

    store = ProjectStore(root)
    for n in range(rounds):
        store.save_note(note_id=note_id, content=f"worker {worker} round {n}", data_as_of="2026-12-01")
        idea = store.create_idea(project_id, kind="hypothesis", title=f"w{worker}-{n}")
        store.add_edge(project_id, kind="goal", src=idea.idea_id, dst=f"goal-{worker}-{n}")
    store.close()
