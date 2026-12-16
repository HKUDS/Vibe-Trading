"""Swarm multi-agent system — run state persistence."""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import stat
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError

from src.config.accessor import get_env_config
from src.run_store.models import RunStatus, SwarmEvent, SwarmRun, SwarmTask
from src.tools.redaction import redact_internal_paths


_LOG = logging.getLogger(__name__)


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
# process to stop the run. The active-run index (src/run_store/runtime.py) is
# process-local, so a separate `desk cancel` process cannot reach it;
# this file is the only channel between the two processes. The owning
# runtime polls for it between layers (and in-flight workers see it through
# _LayerStop), setting its in-memory cancel event when it appears, so a
# cross-process request follows the same cooperative cancellation contract
# as an in-process one.
CANCEL_REQUESTED_FILENAME = "cancel.request"
_RUN_STATE_LOCK_FILENAME = ".run-state.lock"
_RUN_STATE_LOCK_TIMEOUT_SECONDS = 5.0
_RUN_STATE_LOCK_POLL_SECONDS = 0.025
_RUN_STATE_LOCK_CONTENTION = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}
_RUN_STATE_LOCK_OWNER = threading.local()
_ACTIVE_RUN_STATUSES = (RunStatus.pending, RunStatus.running)
_USAGE_TOTALS = ("total_input_tokens", "total_output_tokens", "cache_read_tokens", "cache_creation_tokens")
_DESK_LEASE = "lead-lease.lock"
_DESK_REPORT_ARTIFACT = "report.md"
_DESK_REPORT_VERSIONS = "desk/report-versions"


class _RunStateLockError(ValueError):
    """Report lock refusal through the existing cancellation error interface."""


def _reject_run_state_reentry() -> None:
    if getattr(_RUN_STATE_LOCK_OWNER, "held", False):
        raise _RunStateLockError("Cannot re-enter a swarm run state lock on the same thread")


def _wait_for_run_state_lock(acquire: Callable[[], None]) -> None:
    deadline = time.monotonic() + _RUN_STATE_LOCK_TIMEOUT_SECONDS
    while True:
        try:
            acquire()
            return
        except OSError as exc:
            if exc.errno not in _RUN_STATE_LOCK_CONTENTION:
                raise
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(remaining, _RUN_STATE_LOCK_POLL_SECONDS))
        if time.monotonic() >= deadline:
            raise _RunStateLockError("Could not acquire swarm run state lock: timed out; retry the operation")


def _check_windows_lock_attributes(attributes: int, *, directory: bool) -> None:
    if (
        attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DEVICE)
        or bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != directory
    ):
        raise OSError("Invalid run state lock path")


@contextmanager
def _open_windows_run_lock(run_dir: Path, filename: str = _RUN_STATE_LOCK_FILENAME) -> Iterator[int]:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    get_info = kernel.GetFileInformationByHandleEx
    get_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    get_info.restype = wintypes.BOOL
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    open_reparse_point = 0x00200000
    backup_semantics = 0x02000000
    share_read_write = 0x3  # Omit FILE_SHARE_DELETE to pin the directory and the lock.
    def open_checked(path: Path, cleanup: ExitStack, *, directory: bool) -> int:
        access = 0x80 if directory else 0xC0000000  # FILE_READ_ATTRIBUTES or GENERIC_READ | GENERIC_WRITE
        disposition = 3 if directory else 4  # OPEN_EXISTING or OPEN_ALWAYS
        handle = create_file(
            str(path), access, share_read_write, None, disposition,
            open_reparse_point | (backup_semantics if directory else 0), None,
        )
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        cleanup.callback(close_handle, handle)
        info = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        if not get_info(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        _check_windows_lock_attributes(info[0], directory=directory)
        return handle

    with ExitStack() as directory_cleanup, ExitStack() as file_cleanup:
        open_checked(run_dir, directory_cleanup, directory=True)
        handle = open_checked(run_dir / filename, file_cleanup, directory=False)
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        file_cleanup.pop_all()  # The CRT descriptor now owns the file handle.
        try:
            yield fd
        finally:
            os.close(fd)


@contextmanager
def _open_posix_run_lock(run_dir: Path, filename: str = _RUN_STATE_LOCK_FILENAME) -> Iterator[int]:
    dir_fd = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(filename, flags, dir_fd=dir_fd)
        except FileNotFoundError:
            # With concurrent first opens, macOS can return ENOENT for a
            # nonexclusive O_CREAT | O_NOFOLLOW. Elect one creator explicitly.
            try:
                fd = os.open(filename, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd)
            except FileExistsError:
                fd = os.open(filename, flags, dir_fd=dir_fd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("Invalid run state lock file")
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


@contextmanager
def _lock_run_state(run_dir: Path) -> Iterator[None]:
    """Hold an exclusive lock on a stable file beside run.json."""
    _reject_run_state_reentry()
    with ExitStack() as stack:
        try:
            if os.name == "nt":
                import msvcrt

                fd = stack.enter_context(_open_windows_run_lock(run_dir))
                # Windows can lock byte zero beyond EOF, so no sentinel is needed.
                _wait_for_run_state_lock(lambda: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1))
            else:
                import fcntl

                fd = stack.enter_context(_open_posix_run_lock(run_dir))
                _wait_for_run_state_lock(lambda: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB))
        except FileNotFoundError:
            raise
        except OSError:
            raise _RunStateLockError("Could not acquire swarm run state lock") from None
        _RUN_STATE_LOCK_OWNER.held = True
        try:
            yield
        finally:
            _RUN_STATE_LOCK_OWNER.held = False


@contextmanager
def _desk_lease(run_dir: Path) -> Iterator[bool]:
    """Hold a process-lifetime Desk lease without waiting on a live owner."""
    if os.name == "nt":
        import msvcrt

        opener = _open_windows_run_lock

        def acquire(fd: int) -> None:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        opener = _open_posix_run_lock

        def acquire(fd: int) -> None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with opener(run_dir, _DESK_LEASE) as fd:
        try:
            acquire(fd)
        except OSError as exc:
            if exc.errno not in _RUN_STATE_LOCK_CONTENTION:
                raise
            yield False
        else:
            yield True


def _read_matching_report_node(payload: str, node_id: str, markdown: str) -> dict | None:
    from src.desk.nodes import CitedText

    try:
        node = json.loads(payload)
        body = CitedText.from_payload(node["outputs"]["report_md"], stored=True).text
        if node["result"]["node_id"] == node_id and body == markdown:
            return node
    except (KeyError, TypeError, ValueError):
        pass
    return None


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

    def create_run(self, run: SwarmRun, *, desk_lease: ExitStack | None = None) -> Path:
        """Create the directory structure for a new run and write initial state.

        Args:
            run: Initial run state to persist.
            desk_lease: Optional lease owner retained by the Desk worker until terminal commit.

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
        if desk_lease is not None and not desk_lease.enter_context(_desk_lease(rd)):
            raise RuntimeError("Could not acquire new Desk run lease")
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

        Raises:
            ValueError: If the run ID, run record, or state lock is invalid, or locking fails.
        """
        _reject_run_state_reentry()
        run_dir = self.run_dir(run_id)
        # Keep rejected requests read-only, including classic archives whose
        # terminal status is projected from tasks while run.json is still active.
        try:
            info = run_dir.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not self._can_request_cancel(run_id)
            ):
                return False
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
        if run.kind == "desk":
            if (self.run_dir(run_id) / _DESK_LEASE).is_file():
                return not any(event.type == "desk.finished" for event in self.read_events(run_id))
            return True
        return self.reconcile_run(run, write=False).status in _ACTIVE_RUN_STATUSES

    def update_run(
        self, run: SwarmRun, *, finalize: Callable[[SwarmRun], None] | None = None,
    ) -> None:
        """Atomically advance run state under the cancellation lock.

        Args:
            run: Updated run state to write. If cancellation wins, the successful
                commit also updates this object's status and report flag. An
                existing terminal commit retains its status and report.
            finalize: Optional callback to populate the final report, task
                summaries and artifacts on the adjudicated terminal snapshot.
                Runs under the state lock before first terminal publication.
                The callback must not acquire the state lock or change the verdict.

        Raises:
            FileNotFoundError: If the run record or directory does not exist.
            ValueError: If the state lock is invalid, re-entered or unavailable
                by the deadline, or the prepared Desk node differs from its report.
        """
        rd = self.run_dir(run.id)
        with _lock_run_state(rd):
            current = self.load_run(run.id)
            if current is None:
                raise FileNotFoundError(f"Run record not found: {rd.name}")
            if current.status not in _ACTIVE_RUN_STATUSES:
                if run.status is current.status and run.completed_at == current.completed_at:
                    # Late accounting adds cumulative usage to this terminal commit.
                    usage = {key: max(getattr(current, key), getattr(run, key)) for key in _USAGE_TOTALS}
                    usage.update(
                        provider=current.provider or run.provider, model=current.model or run.model,
                        token_source="estimated" if run.token_source == "estimated" else current.token_source or run.token_source,
                    )
                    settled = current.model_copy(update=usage)
                    if settled != current:
                        self._atomic_write(rd / "run.json", settled.model_dump_json(indent=2))
                    for key, value in usage.items():
                        setattr(run, key, value)
                run.status = current.status
                run.completed_at = current.completed_at
                run.report_is_partial = current.report_is_partial
                run.final_report = current.final_report
                if finalize is not None:
                    run.tasks = current.tasks
                return
            if current.status is RunStatus.running and run.status is RunStatus.pending:
                return
            self._commit_run_locked(run, rd / "run.json", finalize=finalize)

    def _commit_run_locked(
        self, run: SwarmRun, run_file: Path, *, finalize: Callable[[SwarmRun], None] | None = None,
    ) -> None:
        terminal = run.status not in _ACTIVE_RUN_STATUSES
        prepare = terminal and finalize is not None
        committed = run.model_copy(deep=True) if prepare else run
        if terminal and run.status is not RunStatus.cancelled and self.cancel_requested(run.id):
            if not prepare:
                committed = run.model_copy()
            committed.status = RunStatus.cancelled
            committed.report_is_partial = True
        if terminal and finalize is not None:
            finalize(committed)
            if committed.kind == "desk" and committed.final_report:
                self._stage_desk_report_node(committed, run_file.parent)
        self._atomic_write(run_file, committed.model_dump_json(indent=2))
        if committed is not run:
            run.status = committed.status
            run.report_is_partial = committed.report_is_partial
            run.final_report = committed.final_report
            run.tasks = committed.tasks

    def _stage_desk_report_node(self, run: SwarmRun, run_dir: Path) -> None:
        """Pin the node written by the Desk callback to the terminal snapshot."""
        report = next((task for task in run.tasks if _DESK_REPORT_ARTIFACT in task.artifacts), None)
        if report is None or "/" in report.id or "\\" in report.id:
            raise ValueError("Desk terminal report is missing its node")
        payload = (run_dir / "desk" / "nodes" / f"{report.id}.json").read_text(encoding="utf-8")
        if _read_matching_report_node(payload, report.id, run.final_report) is None:
            raise ValueError("Desk report node does not match the terminal Markdown")
        digest = sha256(payload.encode("utf-8")).hexdigest()
        locator = f"{_DESK_REPORT_VERSIONS}/{digest}.json"
        version = run_dir / locator
        version.parent.mkdir(exist_ok=True)
        self._atomic_write(version, payload)
        report.artifacts.append(locator)

    def read_desk_report_node(self, run: SwarmRun, node_id: str) -> dict | None:
        """Read a report node paired with a persisted terminal Desk snapshot.

        Args:
            run: Snapshot loaded directly from the run record.
            node_id: ID of the report node in the frozen definition.

        Returns:
            The matching node payload, or None if the report is uncommitted or
            the node is missing or inconsistent with the record.

        Raises:
            OSError: If the node cannot be read for a reason other than absence.
        """
        markdown = self.committed_desk_report(run)
        if not markdown or "/" in node_id or "\\" in node_id:
            return None
        run_dir = self.run_dir(run.id)
        artifacts = next((task.artifacts for task in run.tasks if task.id == node_id), ())
        version = next((path for path in artifacts if path.startswith(f"{_DESK_REPORT_VERSIONS}/")), None)
        digest = None
        if version is not None:
            match = re.fullmatch(rf"{_DESK_REPORT_VERSIONS}/([0-9a-f]{{64}})\.json", version)
            if match is None:
                return None
            digest = match[1]
            path = run_dir / version
        else:
            # Older terminals did not pin the node's bytes in the run record.
            path = run_dir / "desk" / "nodes" / f"{node_id}.json"
        try:
            payload = path.read_text(encoding="utf-8")
        except (FileNotFoundError, UnicodeError):
            return None
        if digest is not None and sha256(payload.encode("utf-8")).hexdigest() != digest:
            return None
        return _read_matching_report_node(payload, node_id, markdown)

    @staticmethod
    def committed_desk_report(run: SwarmRun) -> str | None:
        """Read the Markdown admitted by a terminal Desk record.

        Args:
            run: Snapshot loaded directly from the run record.

        Returns:
            Markdown for a committed Desk report, or None.
        """
        if run.kind == "desk" and run.status not in _ACTIVE_RUN_STATUSES:
            return run.final_report
        return None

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
        # Desk publishes its task state and its report in the same run record.
        if run.kind == "desk":
            if run.status in _ACTIVE_RUN_STATUSES and run.final_report is not None:
                return run.model_copy(update={"final_report": None})
            return run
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
        from src.run_store.delivery import refresh_report
        from src.run_store.models import RunStatus
        from src.run_store.task_store import topological_layers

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
        from src.run_store.models import RunStatus

        if run.status != RunStatus.running:
            return False
        last_activity = _last_event_timestamp(self.run_dir(run.id) / "events.jsonl")
        last_activity = last_activity or _parse_iso(run.created_at)
        if last_activity is None:
            return False
        now = now or datetime.now(timezone.utc)
        return (now - last_activity).total_seconds() > self.compute_stale_threshold(run)

    def recover_desk_runs(self) -> None:
        """Recover orphaned Lead runs from a previous host process."""
        if self.base_dir.exists():
            for entry in self.base_dir.iterdir():
                if (entry / _DESK_LEASE).is_file() or (entry / "lead.json").is_file():
                    try:
                        self.recover_desk_run(entry.name)
                    except (OSError, ValueError, TypeError, KeyError):
                        _LOG.warning("Could not recover archived Desk run %s", entry.name, exc_info=True)

    def recover_desk_run(self, run_id: str) -> SwarmRun | None:
        """Persist an orphaned Lead run's terminal result under its state lock.

        Args:
            run_id: Run to recover if its process lease is free.

        Returns:
            Latest stored run, if it exists.
        """
        rd = self.run_dir(run_id)
        if rd.is_symlink():
            return None
        run = self.load_run(run_id)
        if run is None or run.kind != "desk" or run.status not in _ACTIVE_RUN_STATUSES:
            return run
        leased = (rd / _DESK_LEASE).is_file()
        if not leased and (not (rd / "lead.json").is_file() or (
            run.status is RunStatus.running and not self.is_run_stale(run)
        )):
            return run
        with _desk_lease(rd) as acquired:
            if not acquired:
                return run
            with _lock_run_state(rd):
                run = self.load_run(run_id)
                if run is not None and run.status in _ACTIVE_RUN_STATUSES:
                    self._recover_desk_locked(run, rd)
                return run

    def _recover_desk_locked(self, run: SwarmRun, rd: Path) -> None:
        usage_file = rd / "lead-usage.json"
        usage = json.loads(usage_file.read_text(encoding="utf-8")) if usage_file.is_file() else {}
        journal = usage.get("request_ledger", {})
        unknown = [entry for entry in journal.values() if entry["status"] == "pending"]
        unknown_tokens = usage.get("unknown_tokens", 0)
        for entry in unknown:
            reserved_input = entry["input_upper_bound"] if "input_upper_bound" in entry else entry["estimated_input"]
            reserved = reserved_input + entry["max_tokens"]
            entry.update(status="unknown", token_source="unavailable", charged_tokens=reserved,
                         version=entry.get("version", 1) + 1)
            unknown_tokens += reserved
        usage["requests"] = usage.get("requests", 0) + len(unknown)
        usage["unavailable_requests"] = usage.get("unavailable_requests", 0) + len(unknown)
        usage["unknown_tokens"] = unknown_tokens
        usage["charged_tokens"] = usage.get("total_tokens", 0) + unknown_tokens
        run.total_input_tokens = usage.get("input_tokens", 0)
        run.total_output_tokens = usage.get("output_tokens", 0)
        run.cache_read_tokens = usage.get("cache_read_tokens", 0)
        run.cache_creation_tokens = usage.get("cache_creation_tokens", 0)
        uncertain = bool(usage["unavailable_requests"])
        run.token_source = "unavailable" if uncertain else "provider" if usage["requests"] else None
        from src.desk.lead_attempts import latest_attempts

        events = self.read_events(run.id)
        meta_path = rd / "lead.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        result_path = rd / "lead-result.json"
        try:
            staged = json.loads(result_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            staged = {}
        if not self._is_staged_desk_lead(staged):
            reason = "Desk host exited before finishing: report not committed"
            if uncertain:
                reason += "; provider charges may be unknown"
            latest = latest_attempts(events)
            staged = {
                "report_markdown": None, "status": "failed", "summary": "", "error": reason,
                "missing_steps": [key for key in meta.get("required", [])
                                  if latest.get(key, {}).get("status") != "complete"],
                "unverified_count": 0, "proposed_count": 0, "derived_count": 0, "citations": [],
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }
        run.status = RunStatus.completed if staged["status"] in {"complete", "partial"} else RunStatus.failed
        run.completed_at = staged["completed_at"]
        run.report_is_partial = staged["status"] != "complete"
        self._atomic_write(usage_file, json.dumps(usage))
        self._commit_run_locked(
            run, rd / "run.json",
            finalize=lambda committed: self._finalize_desk_lead(committed, rd, meta.get("title", ""), staged),
        )

    @staticmethod
    def _is_staged_desk_lead(result: dict) -> bool:
        return isinstance(result, dict) and {
            "report_markdown", "status", "summary", "error", "missing_steps", "unverified_count",
            "proposed_count", "derived_count", "citations", "completed_at",
        } <= result.keys() and isinstance(result["completed_at"], str) and _parse_iso(result["completed_at"]) is not None and (
            result["status"] == "failed" and result["report_markdown"] is None or
            result["status"] in {"complete", "partial"} and isinstance(result["report_markdown"], str)
            and bool(result["report_markdown"].strip())
        )

    def _finalize_desk_lead(self, run: SwarmRun, rd: Path, title: str, staged: dict) -> dict:
        """Publish a Lead result after the shared state lock adjudicates cancellation."""
        from src.tools.redaction import RESULT_SINK, redact_payload

        result = dict(staged)
        report = rd / "lead-report.md"
        if run.status is not RunStatus.completed:
            error = result["error"]
            if run.status is RunStatus.cancelled and not (error and "report not committed" in error):
                error = "Desk run cancelled"
            result.update(
                report_markdown=None, status="failed", summary="", error=error,
                unverified_count=0, proposed_count=0, derived_count=0, citations=[],
            )
        self._atomic_write(rd / "lead-result.json", json.dumps(result))
        if result["report_markdown"]:
            self._atomic_write(report, result["report_markdown"])
        else:
            report.unlink(missing_ok=True)
        public = {key: value for key, value in result.items() if key not in {"report_markdown", "completed_at"}}
        data = redact_payload(
            {"run_id": run.id, "title": title, "run_status": run.status.value, **public}, sink=RESULT_SINK,
        )
        prior = next((event for event in reversed(self.read_events(run.id)) if event.type == "desk.finished"), None)
        if prior is None or prior.timestamp != run.completed_at or prior.data != data:
            self.append_event(run.id, SwarmEvent(type="desk.finished", timestamp=run.completed_at, data=data))
        return public

    def reconcile_run(self, run: SwarmRun, *, write: bool = True) -> SwarmRun:
        """Hydrate a run and recover its terminal status when possible.

        Args:
            run: The SwarmRun loaded from run.json.
            write: Whether to persist recovered terminal state and append a recovery event.

        Returns:
            Run view with live task state, a recovered status if every task is terminal, or failure
            state if the run is stale and still running.

        Raises:
            ValueError: If writeback would re-enter the state lock or cannot acquire it.
        """
        if write:
            _reject_run_state_reentry()
        projected, event = self.project_run(run)
        if write and event is not None:
            return self._persist_recovery(run)
        return projected

    def project_run(self, run: SwarmRun) -> tuple[SwarmRun, SwarmEvent | None]:
        """Derive a run view and its recovery event without changing the archive.

        Args:
            run: Snapshot loaded from storage.

        Returns:
            The hydrated snapshot and, when recovery is needed, its synthetic journal event.
        """
        from src.run_store.models import TaskStatus

        hydrated = self.hydrate_run(run)
        terminal_run = {RunStatus.completed, RunStatus.failed, RunStatus.cancelled}
        terminal_task = {TaskStatus.completed, TaskStatus.failed, TaskStatus.cancelled}

        if hydrated.status in terminal_run or (
            hydrated.kind == "desk" and (self.run_dir(run.id) / _DESK_LEASE).is_file()
        ):
            return hydrated, None

        last_event = _last_event_timestamp(self.run_dir(run.id) / "events.jsonl")
        last_activity = last_event or _parse_iso(hydrated.created_at)
        all_terminal = bool(hydrated.tasks) and all(t.status in terminal_task for t in hydrated.tasks)
        if all_terminal and hydrated.kind != "desk":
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
        from src.run_store.models import RunStatus, TaskStatus

        if run.kind == "desk":
            return run.model_copy(update={
                "status": RunStatus.failed, "completed_at": now.isoformat(),
                "final_report": None, "report_is_partial": True,
            })

        statuses = {t.status for t in run.tasks}
        if statuses <= {TaskStatus.completed}:
            new_status = RunStatus.completed
        elif TaskStatus.failed in statuses:
            new_status = RunStatus.failed
        elif statuses <= {TaskStatus.cancelled, TaskStatus.completed}:
            new_status = RunStatus.cancelled
        else:
            new_status = RunStatus.failed

        from src.run_store.delivery import refresh_report
        from src.run_store.task_store import topological_layers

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
        from src.run_store.models import TaskStatus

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

    def _persist_recovery(self, source: SwarmRun) -> SwarmRun:
        """Write a reconciled SwarmRun back to disk and append a recovery event."""
        from src.run_store.task_store import TaskStore

        try:
            rd = self.run_dir(source.id)
            with _lock_run_state(rd):
                current = self.load_run(source.id)
                if current is None:
                    return source
                # An intervening snapshot invalidates the recovery decision.
                if current != source:
                    return current
                # Recheck task files and heartbeat activity under the lock.
                run, event = self.project_run(current)
                if event is None:
                    return run
                task_store = TaskStore(rd)
                for task in run.tasks:
                    task_store.save_task(task)
                self._commit_run_locked(run, rd / "run.json")
        except _RunStateLockError:
            raise
        except Exception:  # pragma: no cover — best-effort sweep
            logger = __import__("logging").getLogger(__name__)
            logger.warning("Failed to persist reconciliation for run %s", source.id, exc_info=True)
            return source

        existing = self.read_events(run.id)
        if any(e.type == event.type for e in existing):
            return run
        try:
            self.append_event(run.id, event)
        except Exception:  # pragma: no cover
            pass
        return run

    def reap_stale_running_runs(self, *, exclude_run_id: str | None = None) -> list[str]:
        """Sweep stored running swarms and reconcile their status.

        Historical Desk DAG runs are read-only archives.

        Args:
            exclude_run_id: Optional source archive left untouched while a retry starts.

        Returns:
            IDs of runs recovered or reaped from running into a terminal state.
        """
        from src.run_store.models import RunStatus

        if not self.base_dir.exists():
            return []

        reaped: list[str] = []
        for entry in self.base_dir.iterdir():
            if entry.name == exclude_run_id or entry.is_symlink() or not entry.is_dir():
                continue
            run = self.load_run(entry.name)
            if run is None or run.status != RunStatus.running:
                continue
            if run.kind == "desk" and not (entry / "lead.json").is_file():
                continue
            if run.kind == "desk" and (entry / _DESK_LEASE).is_file():
                reconciled = self.recover_desk_run(run.id)
            else:
                reconciled = self.reconcile_run(run, write=True)
            if reconciled is not None and reconciled.status != RunStatus.running:
                reaped.append(run.id)
        return reaped

    def _atomic_write(self, path: Path, content: str) -> None:
        """Atomically write a file: write to .tmp then rename."""
        # Use unique temp files because concurrent store instances have separate locks.
        tmp_path = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        with self._write_lock:
            tmp_path.write_text(content, encoding="utf-8")
            _replace_with_retry(tmp_path, path)
