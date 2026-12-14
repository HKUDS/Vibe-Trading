"""Project the effective attempt of each Lead Desk step from the journal."""

from collections.abc import Iterable

from src.run_store.models import SwarmEvent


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
    return _current_attempts(latest)


def _current_attempts(attempts: dict[str, dict]) -> dict[str, dict]:
    """Invalidate only descendants that read a superseded attempt, including skipped inputs."""
    current = attempts.copy()
    # Old journals did not bind their inputs. Preserve their recorded status.
    while True:
        changed = False
        for key, row in current.items():
            if row.get("needs_review") or row["status"] == "running":
                continue
            for parent, seen in row.get("input_attempts", {}).items():
                source = current.get(parent, {})
                if source.get("attempt_id") != seen or source.get("needs_review"):
                    current[key] = {
                        **row, "status": "partial", "needs_review": True,
                        "reason": f"Input {parent} changed. Repeat {key} with the current findings.",
                    }
                    changed = True
                    break
        if not changed:
            return current
