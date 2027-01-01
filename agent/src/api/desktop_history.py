"""Read-only local sidebar preview before the HTTP service starts."""

import json
import os
import threading

# Resolve configuration before any background scan.
from src.config import dotenv, paths
from src.config.accessor import _parse_bool, get_env_value


def _read_preview():
    # Do not load dotenv earlier than preflight or change its precedence. If
    # the file configures access, leave the decision to the normal API.
    if not _parse_bool(get_env_value("ENABLE_SESSION_RUNTIME", "true")):
        return None
    for candidate in dotenv.ENV_CANDIDATES:
        if candidate.exists():
            if "ENABLE_SESSION_RUNTIME" in candidate.read_text(encoding="utf-8"):
                return None
            break
    root = paths.get_sessions_dir()
    if not root.exists():
        return []
    from src.session.store import SessionStore

    # Reuse the canonical ordering and corrupt-file handling. Never construct
    # SessionService here: only the HTTP owner may recover interrupted attempts.
    return [
        {"session_id": row.session_id, "title": row.title, "updated_at": row.updated_at,
         **({"pinned_at": row.pinned_at} if row.pinned_at else {})}
        for row in SessionStore(root).list_sessions(limit=50)
        if all(isinstance(value, str) for value in (row.session_id, row.title, row.updated_at))
    ]


def _publish(pipe):
    with pipe:
        try:
            rows = _read_preview()
            if rows is not None:
                payload = json.dumps(rows).encode()
                if len(payload) <= 256 * 1024:
                    pipe.write(payload)
        except Exception:
            # Preview is optional. Never log titles or fall back to stdout.
            return


def start_preview(fd: int) -> None:
    """Publish once on the private descriptor provided by the desktop watchdog.

    Args:
        fd: Dedicated pipe, separate from diagnostics and server traffic.
    """
    os.set_inheritable(fd, False)
    pipe = os.fdopen(fd, "wb")
    # Existing histories need the canonical reader. Resolve it before the
    # main thread starts importing the HTTP stack, but skip replay and
    # thread-log modules entirely when there is nothing to preview.
    if paths.get_sessions_dir().exists():
        from src.session.store import SessionStore  # noqa: F401

    threading.Thread(target=_publish, args=(pipe,), daemon=True, name="desktop-history").start()
