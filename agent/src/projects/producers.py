"""Which session produced a run directory (#2518, run linking).

A run may be linked across sessions. These sources identify its producer for provenance:

* a turn's root run directory, whose ``req.json`` names the session;
* any directory at any depth under such a root (backtests sit in
  sub-directories, child-agent runs at ``<root>/subagents/<id>``);
* a swarm run whose ``run.json`` names the session;
* a Research Lab study whose source run is one of the above.

A session's own folder (its shared workspace) is not a run root, so
``safe_run_dir`` refuses it before this check.

A marker that names no session (a child agent's own ``req.json``) decides
nothing, so the search goes on to its parent. The first marker that names a
session decides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: How many Research Lab hops (a study of a study) are followed.
_MAX_STUDY_HOPS = 4


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _marker_session(directory: Path, roots: Any, hops: int) -> tuple[bool, str | None]:
    """The session a directory's own marker names.

    Returns:
        ``(found, session_id)``; ``found`` is False when no marker names a session.
    """
    request = _read(directory / "req.json") if (directory / "req.json").is_file() else None
    if isinstance(request, dict):
        context = request.get("context")
        session_id = context.get("session_id") if isinstance(context, dict) else None
        if isinstance(session_id, str) and session_id:
            return True, session_id
    swarm = _read(directory / "run.json") if (directory / "run.json").is_file() else None
    if isinstance(swarm, dict) and isinstance(swarm.get("session_id"), str) and swarm["session_id"]:
        return True, swarm["session_id"]
    study = _read(directory / "study.json") if (directory / "study.json").is_file() else None
    if isinstance(study, dict) and hops < _MAX_STUDY_HOPS:
        source = (study.get("request") or {}).get("run_dir") if isinstance(study.get("request"), dict) else None
        if isinstance(source, str) and source:
            from src.research_lab.execution import source_run

            try:
                source_path = source_run(source, roots=roots)
            except (OSError, ValueError):
                return False, None
            return _producer(source_path, roots, hops + 1)
    return False, None


def _producer(run_path: Path, roots: Any, hops: int) -> tuple[bool, str | None]:
    from src.tools.path_utils import _allowed_run_roots

    stops = set(_allowed_run_roots(roots=roots))
    for directory in (run_path, *run_path.parents):
        if directory in stops:
            break
        found, session_id = _marker_session(directory, roots, hops)
        if found:
            return True, session_id
    return False, None


def producing_session(run_path: Path, *, roots: Any) -> str | None:
    """The session that produced a run directory.

    Args:
        run_path: Resolved run directory.
        roots: Host file roots, to resolve a study's source run.

    Returns:
        The session id, or None when no session is recorded.
    """
    resolved = Path(run_path).resolve()
    found, session_id = _producer(resolved, roots, 0)
    return session_id if found else None
