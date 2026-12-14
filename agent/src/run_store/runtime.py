"""Cancellation index shared by Desk runs and session shutdown."""

import logging
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)


# Index in-flight runs by ID so another runtime can cancel them after the launching tool returns.
_ACTIVE_RUNS: dict[str, tuple[str, Callable[[], bool]]] = {}
_ACTIVE_RUNS_LOCK = threading.Lock()


def register_active_run(run_id: str, session_id: str, cancel: Callable[[], bool]) -> None:
    """Index a freshly started run under the session that owns it.

    Args:
        run_id: Run ID to index.
        session_id: ID of the owning session.
        cancel: Callback that signals cancellation and reports whether it succeeded.
    """
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[run_id] = (session_id, cancel)


def unregister_active_run(run_id: str) -> None:
    """Drop a run from the index once it is terminal or no longer ours.

    Args:
        run_id: Run ID to remove if present.
    """
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS.pop(run_id, None)


def cancel_indexed_run(run_id: str) -> bool:
    """Signal one indexed run regardless of which runtime started it.

    Args:
        run_id: Run ID to remove from the index and signal.

    Returns:
        True if the callback reports success. False if there was no entry or the callback failed or
        returned false.
    """
    with _ACTIVE_RUNS_LOCK:
        entry = _ACTIVE_RUNS.pop(run_id, None)
    if entry is None:
        return False
    try:
        return bool(entry[1]())
    except Exception:
        logger.warning("Swarm cancel callback failed for run %s", run_id, exc_info=True)
        return False


def cancel_runs_for_session(session_id: str) -> int:
    """Signal every indexed run a session started, including ones its launching tool left running.

    Args:
        session_id: ID of the owning session.

    Returns:
        How many runs accepted the cancellation signal.
    """
    with _ACTIVE_RUNS_LOCK:
        run_ids = [run_id for run_id, (owner, _) in _ACTIVE_RUNS.items() if owner == session_id]
    return sum(cancel_indexed_run(run_id) for run_id in run_ids)
