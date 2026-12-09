"""Scheduled research jobs that target a research project (#2518).

The job's session is created attached to the project and pinned
(``api/scheduled_routes.py``). When a run finishes, its briefing becomes a new
revision of one note per job in that project; the note id is kept on the job.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def save_briefing(job: Any, session_id: str, text: str, now_ms: int) -> str | None:
    """Save a finished run's briefing into the job's project.

    Args:
        job: The scheduled job, with ``project_id`` set.
        session_id: Session the run used.
        text: The briefing the run produced.
        now_ms: Epoch milliseconds of the record.

    Returns:
        The job's note id, or None when nothing was saved (a failure never
        fails the job's bookkeeping; it is logged).
    """
    from src.projects.shared import get_store

    if not text or not text.strip():
        return None
    try:
        store = get_store()
        note_id = job.project_note_id
        if note_id and store.note_project(note_id) != job.project_id:
            note_id = None
        as_of = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
        revision, _ = store.save_note(
            content=text,
            data_as_of=as_of,
            project_id=None if note_id else job.project_id,
            note_id=note_id,
            subject=None if note_id else f"Scheduled: {job.title or job.id}",
            session_id=session_id,
        )
        return revision.note_id
    except Exception:  # noqa: BLE001 - the job's verdict must be recorded regardless
        logger.warning("Could not save scheduled job %s briefing into project %s", job.id, job.project_id,
                       exc_info=True)
        return None
