"""Goals and research projects (#2518).

Goals stay the work order for one session and live in ``sessions.db``. A goal
that completes in a session attached to a project leaves a Note snapshot of
its recap and evidence there, linked to the goal by an edge, so deleting the
session (which deletes its goals) leaves no dangling reference. Goals also
complete outside a turn, through the API and MCP, so the hook sits in
``GoalStore.update_status`` and reads the project from the session's thread
state rather than from a bound turn.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date
from typing import Any, Iterable

logger = logging.getLogger(__name__)

#: Characters of the objective kept in the note subject.
_SUBJECT_CHARS = 120


def _subject(goal: Any) -> str:
    objective = " ".join(str(goal.objective or "").split())
    if len(objective) > _SUBJECT_CHARS:
        objective = objective[: _SUBJECT_CHARS - 1].rstrip() + "…"
    return f"Goal: {objective or goal.goal_id}"


def _content(goal: Any, criteria: Iterable[Any]) -> str:
    lines = [f"# {_subject(goal)}", "", f"Goal `{goal.goal_id}` completed {goal.completed_at or ''}".rstrip() + "."]
    if goal.recap:
        lines += ["", "## Recap", "", str(goal.recap).strip()]
    rows = [c for c in criteria]
    if rows:
        lines += ["", "## Criteria", ""]
        lines += [f"- [{getattr(c, 'status', '')}] {getattr(c, 'text', '')}" for c in rows]
    return "\n".join(lines) + "\n"


def snapshot_completed_goal(goal: Any, *, criteria: Iterable[Any], evidence: Iterable[Any]) -> str | None:
    """Save a completed goal into its session's attached project.

    Args:
        goal: The completed goal record.
        criteria: Its criteria rows.
        evidence: Its evidence records.

    Returns:
        The note id, or None when the session has no attached project.
    """
    from src.config.paths import get_sessions_dir
    from src.projects.session import current, session_state_project
    from src.projects.shared import get_store

    attached = session_state_project(goal.session_id, get_sessions_dir())
    if attached is None:
        return None
    store = get_store()
    project_id = attached["id"]
    if store.get_project(project_id) is None:
        return None
    turn = current()
    # A goal completed by a tool call carries that turn; one completed through the API or MCP has none.
    turn_id = turn.turn_id if turn is not None and turn.session_id == goal.session_id else None
    records = [{k: v for k, v in asdict(row).items() if v not in (None, "", [], ())} for row in evidence]
    revision, _ = store.save_note(
        project_id=project_id,
        subject=_subject(goal),
        content=_content(goal, criteria),
        data_as_of=(goal.completed_at or date.today().isoformat())[:10],
        evidence=records,
        goal_id=goal.goal_id,
        session_id=goal.session_id,
        turn_id=turn_id,
    )
    store.add_edge(project_id, kind="goal", src=goal.goal_id, dst=revision.note_id, session_id=goal.session_id,
                   turn_id=turn_id)
    return revision.note_id


def on_goal_completed(store: Any, goal: Any) -> None:
    """Hook for ``GoalStore.update_status``; a failure never fails the goal update.

    Args:
        store: The goal store, to read criteria and evidence.
        goal: The goal just marked complete.
    """
    try:
        snapshot_completed_goal(goal, criteria=store.list_criteria(goal.goal_id),
                                evidence=store.list_evidence(goal.goal_id))
    except Exception:  # noqa: BLE001 - a project snapshot must never fail a goal update
        logger.warning("Could not save goal %s into its research project", goal.goal_id, exc_info=True)


def on_session_deleted(session_id: str, goal_ids: Iterable[str]) -> None:
    """Mark the project edges that point at a deleted session's goals as stale.

    Args:
        session_id: The deleted session.
        goal_ids: Its goals, now deleted.
    """
    try:
        from src.projects.shared import get_store

        get_store().mark_goals_stale(goal_ids)
    except Exception:  # noqa: BLE001 - deleting a session must not fail on the project index
        logger.warning("Could not mark goal edges of session %s stale", session_id, exc_info=True)
