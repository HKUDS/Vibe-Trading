"""Background tasks: thread execution + notification queue."""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.tools.tool_errors import status_error
from src.agent.tools import BaseTool
from src.data_gateway.guidance import SHELL_DATA_GUIDANCE
from src.tools._shell_safety import broad_python_kill_error
from src.tools.research_shell import scoped_settings, shell_environment
from src.tools.redaction import redact_text, redact_tool_result
from src.tools.sandbox import SandboxSettings, SandboxUnavailableError, sandbox_command
from src.tools.workspace_writes import WorkspaceWrites, workspace_call_id

WORKDIR = Path(__file__).resolve().parents[2]
#: Task ids with a live process anywhere in this interpreter. Restart recovery
#: must not mistake a sibling manager's running task for a previous process's.
_LIVE_TASK_IDS: set[str] = set()
_LIVE_TASK_IDS_LOCK = threading.Lock()
_COMMAND_TIMEOUT_SECONDS = 300.0
_TERMINATION_GRACE_SECONDS = 2.0
_MAX_OUTPUT_CHARS = 50_000


@dataclass(frozen=True)
class BackgroundScope:
    """Which conversation or worker owns a background task.

    The host that builds the tool registry supplies this. It never appears in a
    model-visible tool schema: a model must not be able to claim another
    session's task, or read its output, by naming an owner.

    Ownership is by ``owner_id`` alone. ``attempt_id`` records which attempt
    started the task so later bookkeeping can attribute it; a later attempt of
    the same owner still sees tasks started by the earlier one.
    """

    owner_id: str
    attempt_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not str(self.owner_id).strip():
            raise ValueError("a background scope must have a non-empty owner_id")


def _start_process(command: str, *, sandbox: SandboxSettings | None = None) -> subprocess.Popen[str]:
    """Start a shell command in a process group that can be stopped as a unit."""
    profile: Path | None = None
    cwd = WORKDIR if sandbox is None or sandbox.workspace is None else sandbox.workspace
    argv: str | list[str] = command
    shell = True
    if sandbox is not None and sandbox.enabled:
        cwd = sandbox.workspace or sandbox.runtime_root / "workspace"
        cwd.mkdir(parents=True, exist_ok=True)
        argv, profile = sandbox_command(command, cwd, sandbox)
        shell = False
    kwargs: dict[str, Any] = {
        "shell": shell,
        "cwd": cwd,
        "env": shell_environment(sandbox) if sandbox else None,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        process = subprocess.Popen(argv, **kwargs)
    except Exception:
        if profile is not None:
            try:
                profile.unlink()
            except OSError:
                pass
        raise
    if profile is not None:
        setattr(process, "_vibe_sandbox_profile", profile)
    return process


def _signal_posix_process_group(process: subprocess.Popen[str], sig: int) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS answers EPERM, not ESRCH, when every member of the group has
        # exited but is not yet reaped (verified 2026-10-21). The group is our
        # own, so nothing is left to signal; letting it raise turned a timed-out
        # command into status "error" on a loaded host.
        pass


def _taskkill_windows_process_tree(process: subprocess.Popen[str]) -> None:
    """Ask Windows to stop the process and every descendant."""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        if process.poll() is None:
            process.kill()


def _force_stop_process_tree(process: subprocess.Popen[str]) -> None:
    """Force-stop one tracked process tree without draining its pipes."""
    if os.name == "nt":
        _taskkill_windows_process_tree(process)
    else:
        # Descendants can keep the group's pipes open after its shell exits.
        _signal_posix_process_group(process, signal.SIGKILL)


def _terminate_process_tree(process: subprocess.Popen[str]) -> tuple[str, str]:
    """Terminate a timed-out process tree, drain its pipes, and reap its root."""
    if os.name == "nt":
        _taskkill_windows_process_tree(process)
        try:
            return process.communicate(timeout=_TERMINATION_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            if process.poll() is None:
                process.kill()
            return process.communicate()

    _signal_posix_process_group(process, signal.SIGTERM)
    try:
        stdout, stderr = process.communicate(timeout=_TERMINATION_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _signal_posix_process_group(process, signal.SIGKILL)
        return process.communicate()

    # The shell can exit before a descendant that ignored SIGTERM. The group
    # retains the shell's process-group id, so this final signal prevents an
    # orphan even when that descendant closed its inherited output pipes.
    _signal_posix_process_group(process, signal.SIGKILL)
    return stdout, stderr


def _combined_output(stdout: str | None, stderr: str | None) -> str:
    text = ((stdout or "") + (stderr or "")).strip()
    return redact_tool_result(text, preserve_format=True)[:_MAX_OUTPUT_CHARS]


class BackgroundManager:
    """Background thread execution + notification queue, addressed by owner.

    One instance is a *handle*: it carries the scope its methods read and write
    under. :meth:`for_scope` hands out another handle over the same task table,
    so a session and its later attempts share their tasks while a different
    session sees none of them.
    """

    def __init__(
        self,
        scope: Optional[BackgroundScope] = None,
        *,
        on_completion: Optional[Callable[[str, dict], None]] = None,
        store: Optional[Any] = None,
        sandbox: SandboxSettings | None = None,
    ) -> None:
        self.tasks: Dict[str, dict] = {}
        self._store = store
        self._persist_lock = threading.Lock()
        # (owner_id, payload). Kept as pairs so the payload shape consumers and
        # existing tests see stays exactly what it was; routing is internal.
        self._notifications: List[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._accepting = [True]
        self.duplex = False
        self.shell_tools = False
        self.steering = threading.Event()
        self.on_started = None
        self._on_completion = on_completion
        self._sandbox = sandbox
        self._workspace_writes: WorkspaceWrites | None = None
        self._scope = scope or BackgroundScope(owner_id=f"isolated:{uuid.uuid4().hex}")

    @property
    def scope(self) -> BackgroundScope:
        """The owner this handle reads and writes under."""
        return self._scope

    def for_scope(
        self,
        scope: BackgroundScope,
        *,
        on_completion: Optional[Callable[[str, dict], None]] = None,
        sandbox: SandboxSettings | None = None,
        workspace_writes: WorkspaceWrites | None = None,
    ) -> "BackgroundManager":
        """Return a handle over the same task table bound to another owner.

        Args:
            scope: Owner and attempt associated with the returned handle.
            on_completion: Completion callback override.
            sandbox: Sandbox override for commands on the returned handle.
            workspace_writes: Optional recorder for node tool windows.

        Returns:
            Scoped handle over the existing tasks, notifications and store.
        """
        other = BackgroundManager(scope=scope)
        if scope == self.scope:
            other.duplex = self.duplex
            other.shell_tools = self.shell_tools
            other.steering = self.steering
            other.on_started = self.on_started
        other.tasks = self.tasks
        other._notifications = self._notifications
        other._lock = self._lock
        other._condition = self._condition
        other._accepting = self._accepting
        other._store = self._store
        other._persist_lock = self._persist_lock
        other._on_completion = (
            self._on_completion if on_completion is None else on_completion
        )
        other._sandbox = self._sandbox if sandbox is None else sandbox
        other._workspace_writes = self._workspace_writes if workspace_writes is None else workspace_writes
        return other

    def _owns(self, task: dict) -> bool:
        return task.get("owner_id") == self._scope.owner_id

    def _persist(self, task_id: str) -> None:
        """Best effort: a full or unwritable runtime root must not break the run."""
        if self._store is None:
            return
        with self._persist_lock:
            with self._lock:
                task = dict(self.tasks.get(task_id) or {})
            if not task:
                return
            try:
                from src.tools.background_store import record_from_task
                self._store.save(record_from_task(task_id, task))
            except Exception:
                logging.getLogger(__name__).exception("Could not persist background task %s", task_id)

    def recover_on_start(self) -> dict:
        """Reconcile records left by a previous process, once and without reruns.

        A task id this interpreter is already running is left alone: a second
        service constructed in the same process must not declare the first
        one's live work interrupted.
        """
        if self._store is None:
            return {"recovered": 0, "unchanged": 0, "unreadable": []}
        from src.tools.background_store import TaskRecord, reconcile_after_restart

        records, unreadable = self._store.load_all()
        with _LIVE_TASK_IDS_LOCK:
            live = set(_LIVE_TASK_IDS)
        stale = [record for record in records if record.task_id not in live]
        recovered, unchanged = reconcile_after_restart(stale)
        for record in recovered:
            try:
                self._store.save(record)
            except Exception:
                logging.getLogger(__name__).exception("Could not persist recovered task %s", record.task_id)
        with self._lock:
            restored: list[TaskRecord] = []
            for record in recovered + unchanged:
                if record.task_id in self.tasks:
                    continue
                self.tasks[record.task_id] = {
                    "status": record.status, "command": record.command_preview,
                    "result": record.result_preview, "exit_code": record.exit_code,
                    "owner_id": record.owner_id, "attempt_id": record.attempt_id,
                    "process": None, "started_at": None,
                    "started_wall_time": record.started_at, "ended_at": record.ended_at,
                    "duration_seconds": record.duration_seconds,
                    "recovery_reason": record.recovery_reason,
                    "notification_pending": record.notification_pending, "detached": record.detached,
                }
                if record.notification_pending is True:
                    restored.append(record)
            restored.sort(key=lambda record: (
                record.ended_at if record.ended_at is not None else record.updated_at,
                record.task_id,
            ))
            self._notifications[:0] = [(record.owner_id, {
                "task_id": record.task_id, "status": record.status,
                # A shell command can also be named run_desk. Only Desk uses
                # deterministic 24-character task ids (shell ids are shorter).
                **({"tool": "run_desk"} if record.command_preview == "run_desk" and len(record.task_id) == 24 else {}),
                "command": record.command_preview[:80],
                "result": (record.result_preview or "(no output)")[:500],
                "exit_code": record.exit_code,
            }) for record in restored]
        return {"recovered": len(recovered), "unchanged": len(unchanged), "unreadable": unreadable}

    def finish_desk(self, session_id, data):
        """Return a Desk terminal summary to the conversation that launched it.

        Args:
            session_id: Trusted session from the persisted Desk run.
            data: Finalized event without the full report.
        """
        import hashlib

        if not session_id or self.scope.owner_id != f"session:{session_id}" or data.get("run_status") == "cancelled":
            return
        tid = hashlib.sha256(f"desk:{session_id}:{data['run_id']}".encode()).hexdigest()[:24]
        with self._lock:
            if tid in self.tasks:
                return
            self.tasks[tid] = dict(owner_id=self.scope.owner_id, attempt_id=self.scope.attempt_id,
                                   command="run_desk", tool="run_desk", status="running",
                                   notification_pending=True, started_wall_time=time.time())
        status = "completed" if data.get("run_status") == "completed" else "error"
        output = {key: value for key, value in data.items() if key != "run_status"}
        self._finish(tid, redact_tool_result(json.dumps(output, ensure_ascii=False))[:10000], status, None, None)

    def active_tools(self) -> list[dict]:
        """Return scoped task summaries without command arguments or results."""
        with self._lock:
            return [
                {"task_id": tid, "tool": t.get("tool", "background_run"),
                 "status": t["status"], "started_at": t.get("started_wall_time")}
                for tid, t in self.tasks.items()
                if self._owns(t) and t["status"] in {"running", "cancelling"}
            ]

    def reporting_turns(self) -> set[str]:
        """Return originating attempts for this owner's undelivered results."""
        with self._lock:
            return {
                attempt for owner, notice in self._notifications
                if owner == self.scope.owner_id and notice["status"] != "cancelled"
                and (attempt := self.tasks.get(notice["task_id"], {}).get("attempt_id"))
            }

    def pending_completion(self) -> bool:
        """Return whether any undelivered, non-cancelled result can wake this session."""
        with self._lock:
            return any(owner == self.scope.owner_id and p["status"] in {"completed", "error", "timeout"}
                       for owner, p in self._notifications)

    def running_receipt(self, fingerprint: str) -> str | None:
        """Find an already detached invocation within this session.

        Args:
            fingerprint: Digest of the policy-checked invocation.

        Returns:
            Existing receipt while the task is running, otherwise None.
        """
        with self._lock:
            for tid, task in self.tasks.items():
                if self._owns(task) and task["status"] == "running" and task.get("fingerprint") == fingerprint:
                    return self._receipt(tid, task["tool"])
        return None

    def adopt(self, name, results, deadline, elapsed, post_result, limit, cancel_signal, fingerprint=None, deliver=None, *, work_id=None):
        """Take ownership of an already running invocation without resubmitting it.

        Args:
            name: Local tool name.
            results: Single-result queue from the kernel.
            deadline: Original monotonic deadline or None.
            elapsed: Milliseconds already spent waiting.
            post_result: Hook to run once on the final result.
            limit: Maximum concurrent detached tasks for this owner.
            cancel_signal: Per-invocation cooperative stop event.
            fingerprint: Optional digest for coalescing repeat calls.
            deliver: Bound result persistence and presentation function.
            work_id: Identity shared with the durable worker before handoff.

        Returns:
            A receipt or None when the foreground must keep waiting.
        """
        tid = work_id or uuid.uuid4().hex[:12]
        with self._lock:
            if not self._accepting[0] or sum(
                self._owns(t) and t["status"] in {"running", "cancelling"} for t in self.tasks.values()
            ) >= limit:
                return None
            start = time.monotonic() - elapsed / 1000
            self.tasks[tid] = dict(
                owner_id=self.scope.owner_id, attempt_id=self.scope.attempt_id, tool=name, detached=True,
                command=name, status="running", started_at=start, started_wall_time=time.time()-elapsed/1000,
                exit_code=None, process=None, result=None, notification_pending=True, cancel_requested=False,
                cancel_signal=cancel_signal, results=results, fingerprint=fingerprint,
                timeout_seconds=None if deadline is None else deadline-start,
            )
            with _LIVE_TASK_IDS_LOCK:
                _LIVE_TASK_IDS.add(tid)
        self._persist(tid)
        self._started(tid, name)
        threading.Thread(target=self._collect, args=(tid, results, deadline, post_result, cancel_signal, deliver),
                         name=f"collect-{tid}", daemon=True).start()
        return self._receipt(tid, name)

    @staticmethod
    def _receipt(tid, name):
        return json.dumps({"status": "running", "background": True, "task_id": tid, "tool": name,
                           "message": "Still running. Do not repeat or poll. Answer new input now. "
                                      "Results are queued automatically. Never call check_background or load it to wait. "
                                      "Give only a brief acknowledgement, no placeholder tables or success claims."})

    def _started(self, tid, name):
        if self.on_started:
            try:
                self.on_started({"task_id": tid, "tool": name, "attempt_id": self.scope.attempt_id})
            except Exception:
                logging.getLogger(__name__).exception("Background start notification failed")

    def _collect(self, tid, results, deadline, post_result, cancel_signal, deliver):
        from src.product.tool_results import _is_tool_success

        try:
            while True:
                if cancel_signal.is_set():
                    status, output = "cancelled", "Stopped waiting. Underlying work may still finish."
                    break
                left = None if deadline is None else deadline-time.monotonic()
                if left is not None and left <= 0:
                    status, output = "timeout", "Tool deadline exceeded. Outcome unknown. Check before retrying."
                    cancel_signal.set()
                    break
                try:
                    value, error = results.get(timeout=left)
                except queue.Empty:
                    continue
                if cancel_signal.is_set():
                    continue
                if error is not None:
                    raise error
                output = (deliver(value or "") if deliver else
                          redact_tool_result(value or "", preserve_format=True)[:_MAX_OUTPUT_CHARS])
                status = "completed" if _is_tool_success(value or "") else "error"
                break
        except BaseException as exc:
            status, output = "error", redact_text(str(exc))[:1000]
        if post_result:
            try:
                post_result(output, "ok" if status == "completed" else "error")
            except Exception:
                logging.getLogger(__name__).exception("Background post hook failed")
        self._finish(tid, output, status, None, None)

    def run(self, command: str) -> str:
        """Start a background task and return its task_id.

        Args:
            command: Shell command to execute.

        Returns:
            JSON string containing status and task_id; a swarm node command that runs
            without its sandbox also carries ``"sandbox": "unavailable"``.
        """
        safety_error = broad_python_kill_error(command)
        if safety_error:
            return status_error(safety_error)

        if self._sandbox is not None and self._sandbox.enabled:
            try:
                self._sandbox.resolved_backend()
            except SandboxUnavailableError as exc:
                return json.dumps(
                    {"status": "error", "error_code": "sandbox_unavailable", "error": str(exc)},
                    ensure_ascii=False,
                )

        command_preview = redact_text(command)
        task_id = uuid.uuid4().hex[:8]
        started_at = time.monotonic()
        with self._lock:
            if not self._accepting[0]:
                return json.dumps({"status": "error", "error": "Background host is shutting down"})
            self.tasks[task_id] = {
                "status": "running",
                "result": None,
                "command": command_preview,
                "exit_code": None,
                "process": None,
                "cancel_requested": False,
                "started_at": started_at,
                "started_wall_time": time.time(),
                "owner_id": self._scope.owner_id,
                "attempt_id": self._scope.attempt_id,
                "notification_pending": True,
            }
            with _LIVE_TASK_IDS_LOCK:
                _LIVE_TASK_IDS.add(task_id)
        self._persist(task_id)
        self._started(task_id, "background_run")
        threading.Thread(target=self._execute, args=(task_id, command, workspace_call_id.get()), daemon=True).start()
        started = {"status": "ok", "task_id": task_id, "message": f"Started: {command_preview[:80]}"}
        if self._sandbox is not None and self._sandbox.unconfined_fallback:
            started["sandbox"] = "unavailable"
        return json.dumps(started)

    def _execute(self, task_id: str, command: str, call_id: str = "") -> None:
        exit_code: int | None = None
        process: subprocess.Popen[str] | None = None
        output = ""
        status = "error"
        window = None
        try:
            with self._lock:
                task = self.tasks.get(task_id)
                skip_spawn = task is None or bool(task.get("cancel_requested"))
            if not skip_spawn:
                sandbox = self._sandbox
                if self._workspace_writes is not None:
                    window, _ = self._workspace_writes.start(
                        "background_run", call_id, may_write=True, task_id=task_id,
                    )
                process = (
                    _start_process(command, sandbox=sandbox)
                    if sandbox is not None and (sandbox.enabled or sandbox.workspace is not None)
                    else _start_process(command)
                )
                with self._lock:
                    task = self.tasks[task_id]
                    task["process"] = process
                    task["pid"] = process.pid
                    cancel_requested = bool(task.get("cancel_requested"))
                self._persist(task_id)
                if cancel_requested:
                    _force_stop_process_tree(process)

                try:
                    stdout, stderr = process.communicate(timeout=_COMMAND_TIMEOUT_SECONDS)
                    output = _combined_output(stdout, stderr)
                    exit_code = process.returncode
                    status = "completed" if exit_code == 0 else "error"
                except subprocess.TimeoutExpired:
                    stdout, stderr = _terminate_process_tree(process)
                    partial_output = _combined_output(stdout, stderr)
                    timeout_message = f"Timeout ({_COMMAND_TIMEOUT_SECONDS:g}s)"
                    output = (
                        f"{partial_output}\n{timeout_message}"
                        if partial_output
                        else timeout_message
                    )[:_MAX_OUTPUT_CHARS]
                    exit_code = process.returncode
                    status = "timeout"
        except Exception as e:
            output, status = redact_text(e)[:_MAX_OUTPUT_CHARS], "error"
            if process is not None:
                # Do not publish a terminal cancellation before its root is reaped.
                _terminate_process_tree(process)
                exit_code = process.returncode

        if self._workspace_writes is not None:
            self._workspace_writes.finish(window, success=exit_code == 0, exit_code=exit_code)
        self._finish(task_id, output, status, exit_code, process)

    def _finish(self, task_id, output, status, exit_code, process):
        with self._lock:
            task = self.tasks.get(task_id)
            if task is None:
                return
            if task.get("cancel_requested"):
                status = "cancelled"
                cancel_message = "Cancelled by request"
                output = (
                    f"{output}\n{cancel_message}"
                    if output
                    else cancel_message
                )
                output = output[:_MAX_OUTPUT_CHARS]
            task.pop("results", None)
            task.pop("cancel_signal", None)
            task["status"] = status
            task["result"] = output or "(no output)"
            task["exit_code"] = exit_code
            task["process"] = None
            started_at = task.get("started_at")
            if isinstance(started_at, (int, float)):
                task["duration_seconds"] = round(
                    max(0.0, time.monotonic() - started_at),
                    3,
                )
            payload = {
                "task_id": task_id, "status": status,
                "command": task["command"][:80], "result": (output or "")[:500],
                "exit_code": exit_code,
            }
            if task.get("tool"):
                payload["tool"] = task["tool"]
                payload["result"] = (output or "")[:10000]
            self._notifications.append((task["owner_id"], payload))
            task["ended_at"] = time.time()
            task["pid"] = getattr(process, "pid", None)
            self._condition.notify_all()
        profile = getattr(process, "_vibe_sandbox_profile", None) if process is not None else None
        if profile is not None:
            try:
                profile.unlink()
            except OSError:
                pass
        self._persist(task_id)
        with _LIVE_TASK_IDS_LOCK:
            _LIVE_TASK_IDS.discard(task_id)
        if self._on_completion is not None:
            try:
                self._on_completion(task["owner_id"], {**payload, "attempt_id": task.get("attempt_id")})
            except Exception:
                logging.getLogger(__name__).exception("Could not publish background task completion")

    def cancel_all(self, *, timeout: float = 0.0) -> dict:
        """Request owner-scoped cancellation and optionally wait for actual reaping."""
        with self._lock:
            task_ids = [tid for tid, task in self.tasks.items()
                        if self._owns(task) and task["status"] in {"running", "cancelling"}]
        for task_id in task_ids:
            self.cancel(task_id)
        with self._condition:
            def pending():
                return [tid for tid in task_ids
                        if self.tasks[tid]["status"] in {"running", "cancelling"}]

            self._condition.wait_for(lambda: not pending(), timeout=max(0.0, timeout))
            return {"requested": len(task_ids), "pending": pending()}

    def shutdown(self, *, timeout: float = 5.0) -> list[str]:
        """Close this host's shared table, not other managers in the process."""
        with self._lock:
            self._accepting[0] = False
            owners = {task["owner_id"] for task in self.tasks.values()
                      if task["status"] in {"running", "cancelling"}}
        deadline = time.monotonic() + max(0.0, timeout)
        for owner in owners:
            remaining = max(0.0, deadline - time.monotonic())
            self.for_scope(BackgroundScope(owner)).cancel_all(timeout=remaining)
        with self._condition:
            def pending():
                return [tid for tid, task in self.tasks.items()
                        if task["status"] in {"running", "cancelling"}]

            self._condition.wait_for(lambda: not pending(), timeout=max(0.0, deadline - time.monotonic()))
            return pending()

    def cancel(self, task_id: str) -> str:
        """Cancel one task by its tracked process group.

        Args:
            task_id: Identifier returned by :meth:`run`.

        Returns:
            JSON string describing the cancellation request.
        """
        with self._lock:
            task = self.tasks.get(task_id)
            # A task owned by another session is reported exactly like a task id
            # that never existed, so probing cannot confirm one exists.
            if task is None or not self._owns(task):
                return json.dumps({
                    "status": "error",
                    "error": f"Unknown task {task_id}",
                })

            task_status = task["status"]
            if task_status == "cancelling":
                return json.dumps({
                    "status": "ok",
                    "task_id": task_id,
                    "task_status": "cancelling",
                    "message": "Cancellation already requested",
                })
            if task_status != "running":
                return json.dumps({
                    "status": "error",
                    "error": f"Task {task_id} is already {task_status}",
                    "task_status": task_status,
                })

            process = task.get("process")
            task["cancel_requested"] = True
            task["status"] = "cancelling"
            if task.get("cancel_signal") is not None:
                task["cancel_signal"].set()
                # Wake a blocked collector even for tools with no deadline.
                try:
                    task["results"].put_nowait((None, None))
                except queue.Full:
                    pass  # The worker already woke the collector.

        self._persist(task_id)
        if process is not None:
            _force_stop_process_tree(process)
        return json.dumps({
            "status": "ok",
            "task_id": task_id,
            "task_status": "cancelling",
            "message": "Cancellation requested",
        })

    def check(self, task_id: Optional[str] = None) -> str:
        task: dict | None = None
        task_summaries: list[tuple[str, str, str]] = []
        with self._lock:
            if task_id:
                t = self.tasks.get(task_id)
                task = dict(t) if t is not None and self._owns(t) else None
            else:
                task_summaries = [
                    (tid, t["status"], t["command"])
                    for tid, t in self.tasks.items()
                    if self._owns(t)
                ]

        if task_id:
            t = task
            if not t:
                return json.dumps({"status": "error", "error": f"Unknown task {task_id}"})
            status = t["status"]
            result = t.get("result")
            payload = {
                "status": status,
                "command": t["command"][:60],
                "result": result or "(running)",
                "exit_code": t.get("exit_code"),
                "attempt_id": t.get("attempt_id"),
            }
            if t.get("recovery_reason"):
                payload["recovery_reason"] = t["recovery_reason"]
            if t.get("started_wall_time") is not None:
                payload["started_at"] = t["started_wall_time"]
            started_at = t.get("started_at")
            if isinstance(started_at, (int, float)):
                duration = t.get("duration_seconds")
                if not isinstance(duration, (int, float)):
                    duration = max(0.0, time.monotonic() - started_at)
                elapsed = round(duration, 1)
                payload["elapsed_seconds"] = elapsed
                if task.get("tool"):
                    payload["timeout_seconds"] = task.get("timeout_seconds")
                    return json.dumps(payload, ensure_ascii=False)
                payload["timeout_seconds"] = _COMMAND_TIMEOUT_SECONDS
                if status in {"running", "cancelling"}:
                    remaining = max(0.0, _COMMAND_TIMEOUT_SECONDS - duration)
                    payload["timeout_remaining_seconds"] = round(remaining, 1)
                    if not result:
                        payload["result"] = (
                            f"({status} for {elapsed:g}s; automatic timeout "
                            f"after {_COMMAND_TIMEOUT_SECONDS:g}s; use "
                            "cancel_background(task_id) to stop safely)"
                        )
            return json.dumps(payload, ensure_ascii=False)
        lines = [
            f"{tid}: [{status}] {command[:60]}"
            for tid, status, command in task_summaries
        ]
        return "\n".join(lines) if lines else "No background tasks."

    def drain_notifications(self) -> List[dict]:
        """Return this owner's queued notifications, oldest first.

        Notifications belonging to other owners stay queued for them; draining
        one session can never consume another's result. Durable delivery is
        acknowledged after the in-memory claim. If that write or the process
        fails, the next restart can replay a notice (at-least-once delivery).
        """
        acknowledged: list[str] = []
        with self._lock:
            mine = [payload for owner, payload in self._notifications
                    if owner == self._scope.owner_id]
            self._notifications[:] = [(owner, payload) for owner, payload in self._notifications
                                      if owner != self._scope.owner_id]
            for payload in mine:
                task_id = payload.get("task_id")
                task = self.tasks.get(task_id)
                if task is not None and task.get("notification_pending") is True:
                    task["notification_pending"] = False
                    acknowledged.append(task_id)
        # Do not hold the task lock while taking the persistence lock: _persist
        # takes them in the opposite order on completion and cancellation.
        for task_id in acknowledged:
            self._persist(task_id)
        return mine


_STORE_MANAGERS: dict[Path, BackgroundManager] = {}
_STORE_MANAGERS_LOCK = threading.Lock()


def _manager_for_root(root: Path) -> BackgroundManager:
    from src.tools.background_store import BackgroundTaskStore

    key = Path(root).resolve()
    with _STORE_MANAGERS_LOCK:
        if key not in _STORE_MANAGERS:
            manager = BackgroundManager(store=BackgroundTaskStore(key))
            summary = manager.recover_on_start()
            if summary["unreadable"]:
                logging.getLogger(__name__).warning("Unreadable background records: %s", summary["unreadable"])
            _STORE_MANAGERS[key] = manager
        return _STORE_MANAGERS[key]


def init_background_store(root: Path) -> Any:
    """Initialize and reconcile one runtime root exactly once in this process."""
    return _manager_for_root(root)._store


def get_background_manager(root: Path | None = None, *, sandbox: SandboxSettings | None = None) -> BackgroundManager:
    """Return a private handle over this runtime root's durable task table."""
    if root is None:
        from src.config.paths import get_runtime_root
        root = get_runtime_root()
    return _manager_for_root(root).for_scope(
        BackgroundScope(owner_id=f"isolated:{uuid.uuid4().hex}"), sandbox=sandbox
    )


class BackgroundRunTool(BaseTool):
    name = "background_run"
    description = (
        "Run a shell command in a tracked background process group. Returns "
        "task_id immediately and times out after 300 seconds. On Windows the "
        "shell is cmd.exe, not PowerShell. Poll with check_background and stop "
        "only with cancel_background; never use taskkill/pkill/killall."
    ) + SHELL_DATA_GUIDANCE
    catalog_summary = "Run a long shell command in a tracked background process and get a task_id; poll with check_background."
    parameters = {"type": "object", "properties": {
        "command": {"type": "string", "description": "Shell command to run in background"},
    }, "required": ["command"]}
    is_readonly = False

    def __init__(self, background: BackgroundManager) -> None:
        self.background = background

    def execute(self, **kw: Any) -> str:
        manager = self.background
        if manager._sandbox is not None:
            try:
                scoped = scoped_settings(manager._sandbox, kw["command"], kw.get("run_dir"))
            except (OSError, ValueError, RuntimeError) as exc:
                return status_error(str(exc))
            if scoped is not manager._sandbox:
                manager = manager.for_scope(manager.scope, sandbox=scoped)
        return manager.run(kw["command"])


class CheckBackgroundTool(BaseTool):
    name = "check_background"
    description = (
        "Check background task status, elapsed time, and remaining time before "
        "the 300-second automatic timeout. Omit task_id to list all. To stop "
        "a running task, pass its task_id to cancel_background."
    )
    catalog_summary = "Check the status and remaining time of background_run tasks, or list them all."
    parameters = {"type": "object", "properties": {
        "task_id": {"type": "string", "description": "Task id from background_run; omit to list all tasks."},
    }, "required": []}
    repeatable = True

    def __init__(self, background: BackgroundManager) -> None:
        self.background = background

    def execute(self, **kw: Any) -> str:
        return self.background.check(kw.get("task_id"))


class CancelBackgroundTool(BaseTool):
    """Cancel one process group created by :class:`BackgroundRunTool`."""

    name = "cancel_background"
    description = (
        "Cancel exactly one background_run task by task_id using its tracked "
        "process group/PID. Never kills processes by executable name."
    )
    catalog_summary = "Cancel one background_run task by task_id; the only sanctioned way to stop a background process."
    parameters = {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "task_id returned by background_run",
            },
        },
        "required": ["task_id"],
    }
    is_readonly = False

    def __init__(self, background: BackgroundManager) -> None:
        self.background = background

    def execute(self, **kw: Any) -> str:
        return self.background.cancel(kw["task_id"])
