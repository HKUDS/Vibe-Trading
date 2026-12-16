"""Run a paper strategy with the available native isolation layers."""

from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic
from typing import Literal

__all__ = ["run_strategy"]

_AGENT = Path(__file__).resolve().parents[3]
_CHILD = Path(__file__).with_name("_child.py").resolve()
_SEATBELT = "/usr/bin/sandbox-exec"
_PYTHON = ("-P", "-S", "-B")
_SYSTEM_READ = {
    "linux": (
        "/lib", "/lib64", "/usr/lib", "/usr/lib64", "/usr/share/locale", "/usr/share/zoneinfo",
        "/etc/ld.so.cache", "/etc/localtime", "/etc/nsswitch.conf", "/etc/passwd", "/etc/group",
    ),
    "darwin": (
        "/System/Library", "/usr/lib", "/usr/share/locale", "/usr/share/zoneinfo", "/private/etc/localtime",
        "/private/var/db/timezone/zoneinfo", "/private/var/db/dyld",
    ),
}
_INSPECT_PYTHON = """
import json, site, sys
from pathlib import Path

exe = Path(sys.executable)
prefixes = {sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix}
venv_cfg = [p / 'pyvenv.cfg' for p in (exe.parent, exe.parent.parent) if (p / 'pyvenv.cfg').is_file()]
prefixes.update(str(p.parent) for p in venv_cfg)
user_base = None if sys.flags.no_user_site else site.getuserbase()
user_site = site.getusersitepackages() if user_base else None
print(json.dumps([
    str(exe.resolve()),
    [sys.base_prefix, sys.base_exec_prefix, *map(str, venv_cfg), *site.getsitepackages(sorted(prefixes))],
    user_base,
    user_site,
]))
"""


def _environment() -> dict[str, str]:
    # Copy only the keys with defined runtime semantics. In particular, do not
    # forward PYTHONPATH, dynamic loader injection or credentials to either launch.
    names = {"PATH", "LANG", "TZ", "PYTHONUTF8", "PYTHONNOUSERSITE", "PYTHONUSERBASE", "HOME"}
    if os.name == "nt":
        names.update(("SYSTEMROOT", "USERPROFILE"))
    return {key: value for key, value in os.environ.items() if key in names or key.startswith("LC_")}


def _seatbelt(spec: dict, command: str, executable: str) -> str:
    def filters(kind, paths):
        return " ".join(f"({kind} {json.dumps(path, ensure_ascii=False)})" for path in paths)

    devices = filters("literal", ("/dev/null", "/dev/urandom"))
    reads = filters("subpath", (*spec["read"], *spec["write"]))
    writes = filters("subpath", spec["write"])
    agent = filters("literal", (spec["agent"],))
    python = filters("literal", sorted({command, executable}))
    link = Path(command)
    links = []
    while link.is_symlink():
        links.append(str(link))
        link = Path(os.path.abspath(link.parent / os.readlink(link)))
    link_metadata = f'(allow file-read-metadata {filters("literal", links)})' if links else ""
    return "\n".join((
        "(version 1)",
        "(deny default)",
        f"(allow process-exec {python})",
        "(allow process-fork)",
        "(allow sysctl-read)",
        f"(allow file-read* file-map-executable {reads} {devices} {python})",
        # Darwin's loader reads the root directory itself during startup.
        '(allow file-read-data file-read-metadata (literal "/"))',
        link_metadata,
        f"(allow file-read-data file-read-metadata {agent})",
        f"(allow file-write* {writes} {devices})",
    ))


def _run(argv, *, cwd, env, timeout):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(
        argv, cwd=cwd, env=env, start_new_session=True, creationflags=flags,
        stdin=subprocess.DEVNULL, close_fds=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                child.kill()
            raise
        return subprocess.CompletedProcess(argv, child.returncode, stdout, stderr)


def run_strategy(
    snapshot_dir: str | os.PathLike[str],
    interpreter: str | os.PathLike[str],
    script: str | os.PathLike[str],
    timeout: float,
    *,
    deadline: float | None = None,
) -> tuple[bytes, Literal["isolated", "none"]]:
    """Run one strategy subprocess and collect its protocol bytes.

    The script writes protocol bytes to its injected `sandbox_stdout_fd`.
    Python prints and native stdout writes are sent to stderr. The caller owns
    the snapshot directory and must provide a fresh one for each run.

    Args:
        snapshot_dir: Writable snapshot directory that becomes the child cwd.
        interpreter: Trusted Python executable or executable name on PATH.
        script: Absolute script path or path relative to the snapshot directory.
            It must resolve inside the snapshot, agent/src or agent/backtest.
        timeout: Maximum seconds to wait for the strategy subprocess.
        deadline: Optional absolute monotonic deadline shared by all launches.

    Returns:
        Raw protocol bytes and the isolation level measured in the child.

    Raises:
        ValueError: The script is outside the permitted directories.
        OSError: An executable, directory or script could not be opened.
        subprocess.TimeoutExpired: The interpreter or strategy exceeded its timeout.
        subprocess.CalledProcessError: Interpreter discovery or strategy execution failed.
        RuntimeError: The child produced no launcher status.
    """
    # The backtest and paper share the resource limits, not the backtest's HOME
    # symlinks or environment. Keep the application's imports out of the child bootstrap.
    from src.core.runner import _rlimit_bootstrap_argv

    def _remaining():
        if deadline is None:
            return timeout
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise subprocess.TimeoutExpired("paper_strategy", timeout)
        return min(timeout, seconds)

    snapshot = Path(snapshot_dir).resolve(strict=True)
    entry = (snapshot / script).resolve(strict=True)
    source = (_AGENT / "src", _AGENT / "backtest")
    if not any(entry.is_relative_to(path) for path in (snapshot, *source)):
        raise ValueError("Strategy script is outside the snapshot and paper source trees")
    command = shutil.which(interpreter)
    if command is None:
        raise FileNotFoundError(interpreter)
    # Keep the lexical executable path so a venv symlink still loads pyvenv.cfg.
    command = os.path.abspath(command)
    from backtest.strategy_replay import CHILD_ENV

    env = _environment()
    env.update(CHILD_ENV)

    with tempfile.TemporaryDirectory(prefix="vibe-paper-") as state:
        root = Path(state).resolve()
        private = root / "private"
        private.mkdir(mode=0o700)
        witness = root / "witness"
        witness.write_bytes(b"paper sandbox probe")
        witness.chmod(0o600)
        info = _run([command, *_PYTHON, "-c", _INSPECT_PYTHON], cwd=root, env=env, timeout=_remaining())
        info.check_returncode()
        executable, paths, user_base, user_site = json.loads(info.stdout)
        env.update(HOME=str(private), TMPDIR=str(private))
        if user_base:
            env["PYTHONUSERBASE"] = user_base
        if os.name == "nt":
            env.update(USERPROFILE=str(private), TMP=str(private), TEMP=str(private))
        read = {_CHILD, *source, *(Path(path).resolve() for path in (*_SYSTEM_READ.get(sys.platform, ()), *paths))}
        if user_site:
            read.add(Path(user_site).resolve())
        spec = {
            "agent": str(_AGENT),
            "read": sorted(map(str, read)),
            "write": [str(snapshot), str(private)],
            "witness": str(witness),
        }

        sandbox_prefix = []
        backend = "linux" if sys.platform == "linux" else "none"
        if sys.platform == "darwin" and os.path.isfile(_SEATBELT):
            prefix = [_SEATBELT, "-p", _seatbelt(spec, command, executable)]
            probe = _run([*prefix, command, *_PYTHON, "-c", "pass"], cwd=snapshot, env=env, timeout=_remaining())
            probe.check_returncode()
            sandbox_prefix, backend = prefix, "seatbelt"

        bootstrap = _rlimit_bootstrap_argv() or []
        result = _run(
            [*sandbox_prefix, command, *_PYTHON, *bootstrap, str(_CHILD), backend, json.dumps(spec), str(entry)],
            cwd=snapshot, env=env, timeout=_remaining(),
        )
        result.check_returncode()
        status, _, protocol = result.stdout.partition(b"\n")
        if status == b"isolated":
            return protocol, "isolated"
        if status == b"none":
            return protocol, "none"
        raise RuntimeError("Paper strategy launcher produced no isolation status")
