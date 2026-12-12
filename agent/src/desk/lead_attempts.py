"""Project the effective attempt of each Lead Desk step from the journal."""

from collections.abc import Iterable

from src.swarm.models import SwarmEvent


def latest_attempts(events: Iterable[SwarmEvent]) -> dict[str, dict]:
    """Return the most recently started attempt and its current status per step.

    Args:
        events: Desk events in journal order.

    Returns:
        Latest attempt data keyed by playbook step ID.
    """
    latest = {}
    for event in events:
        if event.type not in {"desk.step.started", "desk.step.finished"}:
            continue
        attempt = event.data
        step = attempt["step_id"]
        current = latest.get(step)
        if current is None or current["attempt_id"] == attempt["attempt_id"] or (
            event.type == "desk.step.started" and attempt.get("generation", 0) >= current.get("generation", 0)
        ):
            latest[step] = attempt
    return latest
