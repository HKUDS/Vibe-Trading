"""Swarm multi-agent system — run state persistence."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from src.config.accessor import get_env_config
from src.swarm.models import RunStatus, SwarmEvent, SwarmRun, SwarmTask
from src.tools.redaction import redact_internal_paths


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _last_event_timestamp(events_file: Path) -> datetime | None:
    """Return the timestamp of the last line in ``events.jsonl``."""
    if not events_file.exists():
        return None
    try:
        text = events_file.read_text(encoding="utf-8")
    except OSError:
        return None
    # JSONL records end at LF; U+2028/U+2029 inside event data are not record breaks.
    for line in reversed(text.split("\n")):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except ValueError:
            continue
        return _parse_iso(payload.get("timestamp"))
    return None


def swarm_runs_root() -> Path:
    """Resolve the configured swarm storage root.

    Returns:
        Directory under which swarm runs are persisted.
    """
    from src.config.paths import get_swarm_runs_dir

    return get_swarm_runs_dir()


_TRANSIENT_WINERRORS = (5, 32)  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION
_REPLACE_ATTEMPTS = 6
_REPLACE_BACKOFF = (0.025, 0.05, 0.1, 0.2, 0.4)  # seconds; len == attempts - 1

# Marker a foreign process leaves in a run directory to ask the owning
# process to stop the run. The active-run index (src/swarm/runtime.py) is
# process-local, so a separate `--swarm-cancel` process cannot reach it;
# this file is the only channel between the two processes. The owning
# runtime polls for it between layers (and in-flight workers see it through
# _LayerStop), setting its in-memory cancel event when it appears, so a
# cross-process request follows the same cooperative cancellation contract
# as an in-process one.
CANCEL_REQUESTED_FILENAME = "cancel.request"
_RUN_STATE_LOCK_FILENAME = ".run-state.lock"
_ACTIVE_RUN_STATUSES = (RunStatus.pending, RunStatus.running)


@contextmanager
def _lock_run_state(run_dir: Path) -> Iterator[None]:
    """Hold an exclusive lock on a stable file beside run.json."""
    with (run_dir / _RUN_STATE_LOCK_FILENAME).open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            # Windows can lock a range beyond EOF, so no sentinel is needed.
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _is_transient_windows_error(exc: OSError) -> bool:
    """True for the Windows access/sharing race on os.replace."""
    return getattr(exc, "winerror", None) in _TRANSIENT_WINERRORS


def _replace_with_retry(tmp: Path, target: Path) -> None:
    """``os.replace`` retried on the Windows concurrent-access race."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, target)
            return
        except OSError as exc:
            if not _is_transient_windows_error(exc):
                raise
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_BACKOFF[attempt])


class SwarmStore:
    """Store run snapshots and append-only event journals on disk.

    Args:
        base_dir: Storage root under which each run gets its own directory.
    """

    def __init__(self, base_dir: Path) -> None:
        """Initialize SwarmStore."""
        self.base_dir = base_dir
        self._write_lock = threading.Lock()

    def run_dir(self, run_id: str) -> Path:
        """Return the directory path for a given run.

        Args:
            run_id: Run ID expressed as a single directory name.

        Returns:
            Path to the run directory under the storage root.

        Raises:
            ValueError: If the ID is blank, absolute, or path-shaped.
        """
        candidate = Path(run_id)
        if (
            not run_id.strip()
            or candidate.is_absolute()
            or len(candidate.parts) != 1
            or any(part in {"", ".", ".."} for part in candidate.parts)
            or "/" in run_id
            or "\\" in run_id
        ):
            raise ValueError(f"run_id {run_id!r} must be a bare run directory name")
        return self.base_dir / candidate.name

    def create_run(self, run: SwarmRun) -> Path:
        """Create the directory structure for a new run and write initial state.

        Args:
            run: Initial run state to persist.

        Returns:
            Path to the created run directory.

        Raises:
            FileExistsError: If the run directory already exists.
        """
        rd = self.run_dir(run.id)
        rd.mkdir(parents=True, exist_ok=False)
        (rd / "tasks").mkdir()
        (rd / "inboxes").mkdir()
        (rd / "artifacts").mkdir()
        self._atomic_write(rd / "run.json", run.model_dump_json(indent=2))
        return rd

    def load_run(self, run_id: str) -> SwarmRun | None:
        """Load the state for a given run.

        Args:
            run_id: Run ID expressed as a single directory name.

        Returns:
            Persisted swarm run or None if run.json is absent.

        Raises:
            ValueError: If the run ID is invalid or its record does not validate after retries.
            OSError: If reading the record still fails after retries.
        """
        run_file = self.run_dir(run_id) / "run.json"
        if not run_file.exists():
            return None
        # Retry transient reads during a concurrent replace.
        last: Exception | None = None
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                return SwarmRun.model_validate_json(run_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                last = exc
                if attempt < len(_REPLACE_BACKOFF):
                    time.sleep(_REPLACE_BACKOFF[attempt])
        assert last is not None  # loop body sets `last` or returns
        if isinstance(last, ValueError):
            raise ValueError("Invalid swarm run record") from None
        raise type(last)(redact_internal_paths(str(last))) from None

    def request_cancel(self, run_id: str) -> bool:
        """Queue cancellation beside the run record for its owning process.

        Args:
            run_id: ID of the pending or running swarm to signal.

        Returns:
            True if a regular cancellation request file was created or already exists. False if the
            run is absent, terminal, symlinked, or the request cannot be recorded because its
            directory disappeared.
        """
        run_dir = self.run_dir(run_id)
        # Keep rejected requests read-only, including classic archives whose
        # terminal status is projected from tasks while run.json is still active.
        if run_dir.is_symlink() or not self._can_request_cancel(run_id):
            return False
        try:
            with _lock_run_state(run_dir):
                if not self._can_request_cancel(run_id):
                    return False
                request = run_dir / CANCEL_REQUESTED_FILENAME
                try:
                    with request.open("x"):
                        pass
                except FileExistsError:
                    return not request.is_symlink() and request.is_file()
        except FileNotFoundError:
            return False
        return True

    def _can_request_cancel(self, run_id: str) -> bool:
        """Check the stored state and, for classic runs, the read-only projection."""
        run = self.load_run(run_id)
        if run is None or run.status not in _ACTIVE_RUN_STATUSES:
            return False
        return run.kind == "desk" or self.reconcile_run(run, write=False).status in _ACTIVE_RUN_STATUSES

    def update_run(self, run: SwarmRun) -> None:
        """Atomically update run state, honoring an accepted cancellation at terminal commit.

        Args:
            run: Updated run state to write. If cancellation wins, the successful
                commit also updates this object's status and report flag.

        Raises:
            FileNotFoundError: If the run directory does not exist.
        """
        rd = self.run_dir(run.id)
        if not rd.exists():
            raise FileNotFoundError(f"Run directory not found: {rd.name}")
        run_file = rd / "run.json"
        if run.status in _ACTIVE_RUN_STATUSES:
            self._atomic_write(run_file, run.model_dump_json(indent=2))
            return
        with _lock_run_state(rd):
            if run.status is not RunStatus.cancelled and self.cancel_requested(run.id):
                cancelled = run.model_copy(update={"status": RunStatus.cancelled, "report_is_partial": True})
                self._atomic_write(run_file, cancelled.model_dump_json(indent=2))
                run.status = cancelled.status
                run.report_is_partial = cancelled.report_is_partial
            else:
                self._atomic_write(run_file, run.model_dump_json(indent=2))

    def cancel_requested(self, run_id: str) -> bool:
        """Check for a regular cancellation marker without following symlinks.

        Args:
            run_id: ID of the run whose owner is polling for cancellation.

        Returns:
            True if a regular marker exists in a non-symlinked run directory. Missing,
            invalid or unreadable paths return False.
        """
        try:
            run_dir = self.run_dir(run_id)
            marker = run_dir / CANCEL_REQUESTED_FILENAME
            return not run_dir.is_symlink() and not marker.is_symlink() and marker.is_file()
        except (OSError, ValueError):
            return False

    def list_runs(self, limit: int = 50) -> list[SwarmRun]:
        """List runs by descending creation time.

        Args:
            limit: Maximum number of runs to return. Pass a nonnegative count.

        Returns:
            Run snapshots newest first, omitting records that fail JSON parsing or validation.
        """
        if not self.base_dir.exists():
            return []

        runs: list[SwarmRun] = []
        for entry in self.base_dir.iterdir():
            if not entry.is_dir():
                continue
            run_file = entry / "run.json"
            if run_file.exists():
                try:
                    run = SwarmRun.model_validate_json(run_file.read_text(encoding="utf-8"))
                    runs.append(run)
                except (json.JSONDecodeError, ValueError):
                    continue

        runs.sort(key=lambda r: r.created_at, reverse=True)
        return runs[:limit]

    def append_event(self, run_id: str, event: SwarmEvent) -> None:
        """Append an event to events.jsonl.

        Args:
            run_id: ID of the run whose journal is updated.
            event: Event to append.

        Raises:
            FileNotFoundError: If the run directory does not exist.
        """
        self.append_event_if(run_id, event)

    def append_event_if(
        self,
        run_id: str,
        event: SwarmEvent,
        accept: Callable[[], bool] | None = None,
    ) -> bool:
        """Append an event if admitted under the journal lock.

        Args:
            run_id: ID of the run whose journal is updated.
            event: Event to append.
            accept: Optional zero-argument predicate evaluated under the lock.

        Returns:
            True if the event was written, or False if the predicate declined it.

        Raises:
            FileNotFoundError: If the run directory does not exist.
        """
        rd = self.run_dir(run_id)
        if not rd.exists():
            raise FileNotFoundError(f"Run directory not found: {rd.name}")
        events_file = rd / "events.jsonl"
        with self._write_lock:
            if accept is not None and not accept():
                return False
            with events_file.open("a", encoding="utf-8") as f:
                f.write(event.model_dump_json() + "\n")
        return True

    def read_events(self, run_id: str, after_index: int = 0) -> list[SwarmEvent]:
        """Read the event log with an optional offset for incremental streaming.

        Args:
            run_id: ID of the run whose journal is read.
            after_index: Zero-based line index at which reading starts.

        Returns:
            Parsed events in journal order. Returns an empty list if the journal is absent and skips
            a malformed JSON tail if it is unterminated.

        Raises:
            ValidationError: If an event record is invalid outside the tolerated partial-tail case.
        """
        events_file = self.run_dir(run_id) / "events.jsonl"
        if not events_file.exists():
            return []

        events: list[SwarmEvent] = []
        text = events_file.read_bytes()
        lines = text.splitlines()
        # Ignore an unterminated JSONL tail so partial writes cannot break SSE polling.
        tail_unterminated = bool(text) and not text.endswith(b"\n")
        for position, line in enumerate(lines[after_index:], start=after_index):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(SwarmEvent.model_validate_json(stripped))
            except ValidationError as exc:
                if (
                    tail_unterminated
                    and position == len(lines) - 1
                    and all(error["type"] == "json_invalid" for error in exc.errors())
                ):
                    break
                raise
        return events

    def hydrate_run(self, run: SwarmRun) -> SwarmRun:
        """Merge current task files into a run snapshot without changing storage.

        Args:
            run: Run snapshot loaded from storage.

        Returns:
            Copy with live task state and refreshed report information when task files exist, or the
            input run if none are available.
        """
        # TaskStore creates its directory on construction. Archives may lack one.
        tasks_dir = self.run_dir(run.id) / "tasks"
        live = [
            SwarmTask.model_validate_json(path.read_text(encoding="utf-8"))
            for path in sorted(tasks_dir.glob("task-*.json"))
        ]
        if not live:
            return run
        by_id = {task.id: task for task in live}
        merged = [by_id.get(task.id, task) for task in run.tasks]
        # Include tasks present only in the live store so changed task sets remain visible.
        seen = {task.id for task in merged}
        merged.extend(task for tid, task in by_id.items() if tid not in seen)
        from src.swarm.delivery import refresh_report
        from src.swarm.models import RunStatus
        from src.swarm.task_store import topological_layers

        hydrated = run.model_copy(update={"tasks": merged})
        layers = topological_layers(merged)
        if not hydrated.final_report or hydrated.status not in (RunStatus.completed, RunStatus.failed, RunStatus.cancelled):
            refresh_report(hydrated, layers[-1] if layers else [])
        else:
            hydrated.report_is_partial = hydrated.status != RunStatus.completed
        return hydrated

    def compute_stale_threshold(self, run: SwarmRun) -> float:
        """Compute how long a running swarm can go without an event.

        Args:
            run: Run whose agent timeouts and retries bound the silence budget.

        Returns:
            Threshold in seconds, based on the heartbeat interval and retry budget with a 60-second
            floor.
        """
        interval = get_env_config().swarm.swarm_heartbeat_interval_s
        heartbeat_floor = max(60.0, interval * 10.0)

        agent_budgets = [
            max(1, int(agent.timeout_seconds or 300)) * (max(0, int(agent.max_retries)) + 1)
            for agent in run.agents
        ]
        retry_ceiling = (max(agent_budgets) if agent_budgets else 300) + 60

        return float(max(60.0, min(heartbeat_floor, retry_ceiling)))

    def is_run_stale(self, run: SwarmRun, *, now: datetime | None = None) -> bool:
        """Check whether a running swarm has exceeded its silence threshold.

        Args:
            run: Run to inspect.
            now: Reference time. Defaults to the current UTC time.

        Returns:
            True if the run is running and its last event time, or creation time if no event
            timestamp is available, is older than the threshold.
        """
        from src.swarm.models import RunStatus

        if run.status != RunStatus.running:
            return False
        last_activity = _last_event_timestamp(self.run_dir(run.id) / "events.jsonl")
        last_activity = last_activity or _parse_iso(run.created_at)
        if last_activity is None:
            return False
        now = now or datetime.now(timezone.utc)
        return (now - last_activity).total_seconds() > self.compute_stale_threshold(run)

    def reconcile_run(self, run: SwarmRun, *, write: bool = True) -> SwarmRun:
        """Hydrate a run and recover its terminal status when possible.

        Args:
            run: The SwarmRun loaded from run.json.
            write: Whether to persist recovered terminal state and append a recovery event.

        Returns:
            Run view with live task state, a recovered status if every task is terminal, or failure
            state if the run is stale and still running.
        """
        projected, event = self.project_run(run)
        if write and event is not None:
            self._persist_recovery(projected, event)
        return projected

    def project_run(self, run: SwarmRun) -> tuple[SwarmRun, SwarmEvent | None]:
        """Derive a run view and its recovery event without changing the archive.

        Args:
            run: Snapshot loaded from storage.

        Returns:
            The hydrated snapshot and, when recovery is needed, its synthetic journal event.
        """
        from src.swarm.models import TaskStatus

        hydrated = self.hydrate_run(run)
        terminal_run = {RunStatus.completed, RunStatus.failed, RunStatus.cancelled}
        terminal_task = {TaskStatus.completed, TaskStatus.failed, TaskStatus.cancelled}

        if hydrated.status in terminal_run:
            return hydrated, None

        last_event = _last_event_timestamp(self.run_dir(run.id) / "events.jsonl")
        last_activity = last_event or _parse_iso(hydrated.created_at)
        all_terminal = bool(hydrated.tasks) and all(t.status in terminal_task for t in hydrated.tasks)
        if all_terminal:
            finished = max((t for task in hydrated.tasks if (t := _parse_iso(task.completed_at))), default=None)
            completed_at = finished or last_activity or datetime.fromtimestamp(0, tz=timezone.utc)
            recovered = self._recover_terminal(hydrated, now=completed_at)
            return recovered, SwarmEvent(
                type="run_recovered_terminal", data={"reason": "all tasks terminal"}, timestamp=recovered.completed_at,
            )

        if hydrated.status == RunStatus.running and last_activity is not None:
            threshold = self.compute_stale_threshold(hydrated)
            if (datetime.now(timezone.utc) - last_activity).total_seconds() > threshold:
                reaped = self._reap_stale(hydrated, now=last_activity, last_event_at=last_event, threshold=int(threshold))
                event = SwarmEvent(
                    type="run_reaped", timestamp=reaped.completed_at,
                    data={"reason": f"no event for >{int(threshold)}s; host process likely exited",
                          "stale_seconds": int(threshold)},
                )
                return reaped, event

        return hydrated, None

    def _recover_terminal(self, run: SwarmRun, *, now: datetime) -> SwarmRun:
        """Pure: derive a terminal SwarmRun from already-terminal tasks."""
        from src.swarm.models import RunStatus, TaskStatus

        statuses = {t.status for t in run.tasks}
        if statuses <= {TaskStatus.completed}:
            new_status = RunStatus.completed
        elif TaskStatus.failed in statuses:
            new_status = RunStatus.failed
        elif statuses <= {TaskStatus.cancelled, TaskStatus.completed}:
            new_status = RunStatus.cancelled
        else:
            new_status = RunStatus.failed

        from src.swarm.delivery import refresh_report
        from src.swarm.task_store import topological_layers

        recovered = run.model_copy(update={
            "status": new_status,
            "completed_at": run.completed_at or now.isoformat(),
        })
        layers = topological_layers(recovered.tasks)
        refresh_report(recovered, layers[-1] if layers else [])
        return recovered

    def _reap_stale(
        self, run: SwarmRun, *, now: datetime, last_event_at: datetime | None, threshold: int,
    ) -> SwarmRun:
        """Pure: mark non-terminal tasks failed; derive run status from tasks."""
        from src.swarm.models import TaskStatus

        terminal_task = {TaskStatus.completed, TaskStatus.failed, TaskStatus.cancelled}
        error_msg = (
            f"Run reaped: no event for >{threshold}s "
            f"(last event at {last_event_at.isoformat() if last_event_at else 'never'}); "
            "host process likely exited before completion."
        )

        updated_tasks = []
        for task in run.tasks:
            if task.status in terminal_task:
                updated_tasks.append(task)
            else:
                updated_tasks.append(
                    task.model_copy(
                        update={
                            "status": TaskStatus.failed,
                            "error": error_msg,
                            "completed_at": now.isoformat(),
                        }
                    )
                )

        # Preserve completion when all tasks finished before the host died.
        post = run.model_copy(update={"tasks": updated_tasks})
        return self._recover_terminal(post, now=now)

    def _persist_recovery(self, run: SwarmRun, event: SwarmEvent) -> None:
        """Write a reconciled SwarmRun back to disk and append a recovery event."""
        from src.swarm.task_store import TaskStore

        try:
            task_store = TaskStore(self.run_dir(run.id))
            for task in run.tasks:
                task_store.save_task(task)
            self.update_run(run)
        except Exception:  # pragma: no cover — best-effort sweep
            logger = __import__("logging").getLogger(__name__)
            logger.warning("Failed to persist reconciliation for run %s", run.id, exc_info=True)
            return

        existing = self.read_events(run.id)
        if any(e.type == event.type for e in existing):
            return
        try:
            self.append_event(run.id, event)
        except Exception:  # pragma: no cover
            pass

    def reap_stale_running_runs(self, *, exclude_run_id: str | None = None) -> list[str]:
        """Sweep stored running swarms and reconcile their status.

        Args:
            exclude_run_id: Optional source archive left untouched while a retry starts.

        Returns:
            IDs of runs recovered or reaped from running into a terminal state.
        """
        from src.swarm.models import RunStatus

        if not self.base_dir.exists():
            return []

        reaped: list[str] = []
        for entry in self.base_dir.iterdir():
            if entry.name == exclude_run_id or not entry.is_dir():
                continue
            run = self.load_run(entry.name)
            if run is None or run.status != RunStatus.running:
                continue
            reconciled = self.reconcile_run(run, write=True)
            if reconciled.status != RunStatus.running:
                reaped.append(run.id)
        return reaped

    def _atomic_write(self, path: Path, content: str) -> None:
        """Atomically write a file: write to .tmp then rename."""
        # Use unique temp files because concurrent store instances have separate locks.
        tmp_path = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        with self._write_lock:
            tmp_path.write_text(content, encoding="utf-8")
            _replace_with_retry(tmp_path, path)
