"""Run trusted declarative strategies in a restricted child process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from shutil import which
from time import monotonic

_WORKER = Path(__file__).resolve()
_SEATBELT = "/usr/bin/sandbox-exec"


def _isolated_command(argv: list[str], run_dir: Path) -> tuple[list[str], dict]:
    if sys.platform == "darwin" and which(_SEATBELT):
        # SBPL uses Scheme string escaping. json emits the required quote and
        # backslash escapes and keeps Unicode paths literal.
        path = json.dumps(str(run_dir), ensure_ascii=False)
        profile = (
            "(version 1)(allow default)(deny network*)(deny process-fork)"
            "(deny file-write*)(allow file-write* (subpath " + path + "))"
        )
        return [_SEATBELT, "-p", profile, *argv], {"filesystem": "seatbelt", "network": "seatbelt"}
    if sys.platform == "linux":
        from src.tools.sandbox import LANDLOCK_EXEC

        # The shared shell profile grants a global temp directory. This run
        # grants filesystem writes only to its own directory.
        spec = run_dir / "landlock.json"
        spec.write_text(json.dumps({"read": ["/"], "write": [str(run_dir)], "net": False}), encoding="utf-8")
        return [sys.executable, "-I", "-B", str(LANDLOCK_EXEC), str(spec), *argv], {
            "filesystem": "landlock", "network": "landlock_tcp_and_python_socket_guard",
        }
    raise ValueError("File isolation is unavailable for this declarative backtest")


def _deny_worker_io() -> None:
    def guard(event, _args):
        if event.startswith("socket."):
            raise PermissionError("Network is disabled for declarative backtests")
        if event in {"subprocess.Popen", "os.system", "os.fork", "os.exec", "os.posix_spawn"}:
            raise PermissionError("Subprocesses are disabled for declarative backtests")

    sys.addaudithook(guard)


def _rss_bytes(pid: int, timeout: float) -> int | None:
    # macOS does not apply an address-space rlimit to mmap. Read resident
    # memory independently while the child runs and check its peak on exit.
    result = subprocess.run(
        ["/bin/ps", "-o", "rss=", "-p", str(pid)],
        capture_output=True, text=True, check=False, timeout=min(timeout, 1),
        env={"LC_ALL": "C"},
    )
    return int(result.stdout.strip()) * 1024 if result.returncode == 0 else None


def run_isolated(input_dir: Path, run_dir: Path, *, timeout_seconds: float, memory_limit_mb: int) -> dict:
    """Execute the frozen backtest worker with separate input and output roots.

    Args:
        input_dir: Coordinator-owned directory with a sealed manifest and request.
        run_dir: Fresh coordinator-owned directory granted child write access.
        timeout_seconds: Maximum wall time for the worker.
        memory_limit_mb: Child memory budget in MiB.

    Returns:
        Process status, exit code and the isolation controls used.

    Raises:
        OSError: If launching the isolated worker fails.
        ValueError: If the paths, resource limits or isolation platform are invalid.
    """
    input_dir, run_dir = input_dir.resolve(strict=True), run_dir.resolve(strict=True)
    if input_dir.is_relative_to(run_dir) or run_dir.is_relative_to(input_dir):
        raise ValueError("Backtest inputs and run output must have disjoint roots")
    if type(memory_limit_mb) is not int or memory_limit_mb <= 0 or not 0 < timeout_seconds < float("inf"):
        raise ValueError("Backtest requires finite positive resource limits")
    limit_bytes = memory_limit_mb * 1024 * 1024
    argv, isolation = _isolated_command([
        sys.executable, "-I", "-B", str(_WORKER), str(input_dir), str(run_dir), str(limit_bytes),
    ], run_dir)
    resident_limit = sys.platform == "darwin"
    isolation.update(
        timeout_seconds=timeout_seconds,
        memory_limit_mb=memory_limit_mb,
        memory="rss_watchdog_and_peak_check" if resident_limit else "rlimit_as",
    )
    env = {
        "HOME": str(run_dir), "TMPDIR": str(run_dir), "PATH": os.defpath,
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1",
    }
    deadline = monotonic() + timeout_seconds
    failure = None
    with (run_dir / "worker.log").open("wb") as log, subprocess.Popen(
        argv, cwd=run_dir, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
    ) as process:
        try:
            while process.poll() is None:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    failure = "Declarative backtest exceeded its time limit"
                    break
                if resident_limit:
                    try:
                        rss = _rss_bytes(process.pid, remaining)
                    except subprocess.TimeoutExpired:
                        failure = ("Declarative backtest exceeded its time limit" if monotonic() >= deadline else
                                   "Could not monitor declarative backtest memory")
                        break
                    if rss is None and process.poll() is None:
                        failure = "Could not monitor declarative backtest memory"
                        break
                    if rss is not None and rss > limit_bytes:
                        failure = "Declarative backtest exceeded its memory limit"
                        break
                try:
                    remaining = max(0, deadline - monotonic())
                    process.wait(timeout=min(remaining, 0.1) if resident_limit else remaining)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
            exit_code = process.wait()

    if exit_code == 0 and resident_limit:
        peak = int((run_dir / "peak_rss").read_text(encoding="ascii"))
        if peak > limit_bytes:
            failure = "Declarative backtest exceeded its memory limit"
    if exit_code != 0 and not failure:
        failure = "Isolated backtest worker failed"
    result = {"status": "error" if failure else "ok", "exit_code": exit_code, "isolation": isolation}
    if failure:
        result["error"] = failure
    return result


def _worker(input_dir: Path, run_dir: Path, limit_bytes: int) -> None:
    import resource

    _deny_worker_io()
    if sys.platform != "darwin":
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = limit_bytes if hard == resource.RLIM_INFINITY else min(limit_bytes, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    # Isolated mode omits the script directory, PYTHONPATH and the user site.
    sys.path.insert(0, str(_WORKER.parents[1]))
    from backtest.declarative import _run_frozen

    _run_frozen(input_dir, run_dir)
    if sys.platform == "darwin":
        (run_dir / "peak_rss").write_text(str(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss), encoding="ascii")


if __name__ == "__main__":
    _inputs, _output, _memory = sys.argv[1:]
    _worker(Path(_inputs), Path(_output), int(_memory))
