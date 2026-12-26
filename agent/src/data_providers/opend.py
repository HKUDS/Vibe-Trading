"""Find, start and health-check the local Futu OpenD gateway.

The ``moomoo`` provider does not talk to a REST host: it speaks to **OpenD**, a
user-owned program that has to be running — and logged in — on this machine.
Every other provider in the layer is a URL that refuses in a way the chain can
report (a missing key, a 403, a 429). OpenD is the one dependency whose *absence*
is indistinguishable from a tier refusal at the chain level, so an operator who
configured ``MOOMOO_*`` and watches the chain skip ``moomoo`` cannot tell "you
never installed OpenD" from "OpenD is not running" from "this account cannot read
this quote".

``MOOMOO_AUTOSTART=true`` closes the first two: the adapter asks this module to
make the gateway reachable, and this module starts it when it can find it.

What this module deliberately does not do:

* **Handle a password.** OpenD owns its own login — its window, or its own
  config file. Nothing here receives, passes or logs a credential, and the
  child's argv is the executable path alone.
* **Start a second gateway.** A TCP probe decides. An endpoint that answers is
  left alone, whether or not this process started it.
* **Start one more than once.** One launch attempt per process; the reason it
  failed is remembered and re-reported instead of retried on every request.
* **Wait forever.** The wait is bounded and polled, and a gateway that never
  comes up is reported as an *unavailability* carrying the pid and the budget,
  never as a failed request — a failed request reads as "moomoo answered with
  nothing", which is the failure mode the category chains exist to avoid.
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

__all__ = [
    "PROBE_TIMEOUT_S",
    "START_WAIT_S",
    "ensure_gateway",
    "resolve_executable",
    "reset_state",
    "tcp_open",
]

_logger = logging.getLogger(__name__)

#: TCP probe budget. The resolver calls the moomoo availability check per
#: request, so this is also the per-request cost of a gateway that is down.
PROBE_TIMEOUT_S = 0.5

#: Polled budget for a launch to start accepting connections. OpenD's window
#: appears immediately but the quote socket follows once the gateway is up, and
#: a first run that still needs a manual login never satisfies the probe.
START_WAIT_S = 15.0

_POLL_INTERVAL_S = 0.5

#: Executable names to look for on ``PATH``.
_EXE_NAMES = ("FutuOpenD", "FutuOpenD.exe")

#: Install locations worth trying, by platform. Absolute strings rather than
#: ``os.environ`` lookups: this package must not read the environment outside
#: ``src/config/`` (the AST env gate enforces it), and an explicitly configured
#: ``MOOMOO_OPEND_PATH`` is tried first anyway.
_WINDOWS_ABSOLUTE = (
    r"C:\Program Files\FutuOpenD\FutuOpenD.exe",
    r"C:\Program Files (x86)\FutuOpenD\FutuOpenD.exe",
)
_WINDOWS_HOME = (
    "FutuOpenD/FutuOpenD.exe",
    "AppData/Local/FutuOpenD/FutuOpenD.exe",
    "AppData/Roaming/FutuOpenD/FutuOpenD.exe",
)
_MACOS_ABSOLUTE = ("/Applications/FutuOpenD.app/Contents/MacOS/FutuOpenD",)
_MACOS_HOME = ("FutuOpenD/FutuOpenD",)
_OTHER_ABSOLUTE = ("/opt/FutuOpenD/FutuOpenD", "/usr/local/bin/FutuOpenD")
_OTHER_HOME = ("FutuOpenD/FutuOpenD",)

#: One launch attempt per process: the lock keeps two threads from racing into
#: two gateways, and ``_launch_failure`` turns a repeat call into the same
#: answer instead of another attempt.
_lock = threading.Lock()
_launch_attempted = False
_launch_failure = ""
_warned = False


def reset_state() -> None:
    """Forget the once-per-process launch record.

    A test seam: the real process never needs to forget, but a test that proves
    "attempted once" has to start from a clean record.
    """
    global _launch_attempted, _launch_failure, _warned
    with _lock:
        _launch_attempted = False
        _launch_failure = ""
        _warned = False


def tcp_open(host: str, port: int, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Return whether a TCP connection to *host*:*port* is accepted.

    Args:
        host: Gateway host.
        port: Gateway port.
        timeout: Connection budget in seconds.

    Returns:
        ``True`` when the endpoint accepts a connection.
    """
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _platform_key() -> str:
    """Return the candidate-list key for this interpreter's platform."""
    if os.name == "nt":
        return "nt"
    if sys.platform == "darwin":
        return "darwin"
    return "posix"


def _platform_candidates(platform_key: str, home: Path) -> list[str]:
    """Return the install locations worth probing on *platform_key*.

    Args:
        platform_key: ``nt``, ``darwin`` or ``posix``.
        home: Home directory used for the per-user install locations.

    Returns:
        Absolute candidate paths, most likely first.
    """
    if platform_key == "nt":
        absolute, relative = _WINDOWS_ABSOLUTE, _WINDOWS_HOME
    elif platform_key == "darwin":
        absolute, relative = _MACOS_ABSOLUTE, _MACOS_HOME
    else:
        absolute, relative = _OTHER_ABSOLUTE, _OTHER_HOME
    return [*absolute, *(str(home / item) for item in relative)]


def resolve_executable(
    explicit: str = "", *, platform_key: str | None = None
) -> str:
    """Return the OpenD executable to launch, or ``""`` when none is found.

    Args:
        explicit: The configured ``MOOMOO_OPEND_PATH``, tried first.
        platform_key: Override for the platform-specific install locations.

    Returns:
        An existing file path, or ``""`` when nothing matches. Only a regular
        file counts: a directory named like the binary is not launchable.
    """
    candidates: list[str] = []
    explicit = (explicit or "").strip()
    if explicit:
        candidates.append(explicit)
    for name in _EXE_NAMES:
        found = shutil.which(name)
        if found:
            candidates.append(found)
    candidates.extend(_platform_candidates(platform_key or _platform_key(), Path.home()))
    for candidate in candidates:
        try:
            if candidate and Path(candidate).is_file():
                return candidate
        except OSError:  # an unreadable parent must not abort the search
            continue
    return ""


def _spawn_kwargs(platform_key: str, cwd: str | None) -> dict[str, Any]:
    """Return the ``Popen`` keyword arguments that detach the gateway.

    The gateway has to outlive the turn that started it: the next request
    reconnects to the same OpenD, so the child must not share this process's
    session, console or signal group.

    Args:
        platform_key: ``nt`` for the Windows flags, anything else for POSIX.
        cwd: OpenD's working directory (it keeps its config beside itself).

    Returns:
        Keyword arguments for :class:`subprocess.Popen`.
    """
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if platform_key == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _spawn(exe: str, platform_key: str) -> Any:
    """Start OpenD detached, with no arguments.

    No argument is passed — not the account, not a password, not a port. OpenD
    resolves its own login (its saved config or its window) and its own ports;
    inventing a flag here would be guessing at an interface this project does
    not own.
    """
    return subprocess.Popen(  # noqa: S603 - fixed argv, resolved executable
        [exe], **_spawn_kwargs(platform_key, os.path.dirname(exe) or None)
    )


def _warn_once(message: str) -> None:
    """Log *message* at warning level the first time only.

    A per-request availability check must not fill a run log with the same line
    on every call.
    """
    global _warned
    if not _warned:
        _warned = True
        _logger.warning("moomoo: %s", message)


def ensure_gateway(
    host: str,
    port: int,
    *,
    autostart: bool,
    opend_path: str = "",
    wait_s: float = START_WAIT_S,
) -> tuple[bool, str]:
    """Make the OpenD gateway reachable, starting it when allowed to.

    Args:
        host: Gateway host.
        port: Gateway port.
        autostart: Whether ``MOOMOO_AUTOSTART`` lets this call launch OpenD.
        opend_path: Configured ``MOOMOO_OPEND_PATH``, tried before the defaults.
        wait_s: Polled budget for a launched gateway to start listening.

    Returns:
        ``(ready, reason)``: ``reason`` is ``""`` when the gateway is reachable
        and otherwise the operator-facing explanation, suitable for
        :meth:`Provider.unavailable_reason`.
    """
    if tcp_open(host, port):
        return True, ""

    if not autostart:
        return False, (
            f"OpenD gateway is not reachable at {host}:{port} "
            "(start OpenD and log in, or set MOOMOO_AUTOSTART=true to let "
            "Vibe-Trading start it)"
        )

    with _lock:
        global _launch_attempted, _launch_failure
        # Another thread may have started it while this one waited for the lock.
        if tcp_open(host, port):
            return True, ""
        if _launch_attempted:
            return False, _launch_failure

        _launch_attempted = True
        exe = resolve_executable(opend_path)
        if not exe:
            _launch_failure = (
                f"OpenD is not running at {host}:{port} and MOOMOO_AUTOSTART "
                "could not find it: set MOOMOO_OPEND_PATH to the FutuOpenD "
                "executable"
            )
            _warn_once(_launch_failure)
            return False, _launch_failure

        try:
            process = _spawn(exe, _platform_key())
        except OSError as exc:
            _launch_failure = (
                f"OpenD could not be started from {exe}: {type(exc).__name__}: {exc}"
            )
            _warn_once(_launch_failure)
            return False, _launch_failure

        budget = max(float(wait_s), 0.0)
        deadline = time.monotonic() + budget
        while True:
            if tcp_open(host, port):
                _logger.info("moomoo: OpenD started from %s and is listening", exe)
                return True, ""
            if budget <= 0 or time.monotonic() >= deadline:
                break
            time.sleep(_POLL_INTERVAL_S)

        _launch_failure = (
            f"OpenD was started from {exe} (pid {process.pid}) but nothing "
            f"accepted a connection at {host}:{port} within {budget:.0f}s; log "
            "in to OpenD and retry"
        )
        _warn_once(_launch_failure)
        return False, _launch_failure
