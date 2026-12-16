"""Rebuild the regime-evidence cache from backtest run directories.

Moved from the strategy-discovery tool module unchanged in contract: exactly
one of a manifest or inline run specs; every ``run_dir`` must resolve inside
the allowed run roots; scope ``strategies`` replaces the named strategies'
rows and ``all`` rebuilds the cache from the given specs. An adapted idea's
run must pass ``validate_adapted_run``. One addition: :func:`idea_runs`
expands an idea into the run specs of the runs linked to it.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from src.tools.path_utils import FileRoots

logger = logging.getLogger(__name__)

#: Length cap for free-text string parameters. Values are identifiers
#: (e.g. "alpha_zoo:<id>"), so anything larger is malformed or hostile.
_MAX_STRING_PARAM_CHARS = 500

PATH_OUTSIDE_ALLOWED_ROOTS = "path-outside-allowed-roots"


def _allowed_refresh_run_roots(*, file_roots: FileRoots) -> list[Path]:
    """Roots a refresh run_dir may live inside (plan D7).

    Include the host's runtime runs directory and its configured extra run roots.
    """
    roots: list[Path] = []
    try:
        runtime_runs = (file_roots.runtime_root / "runs").resolve()
        roots.append(runtime_runs)
    except Exception:  # noqa: BLE001 — config layer optional for this package
        logger.debug("runtime runs root unavailable", exc_info=True)
    try:
        raw = file_roots.runs
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            resolved = Path(item).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    except Exception:  # noqa: BLE001 — degrade to the runtime runs root only
        logger.debug("allowed run roots config unavailable", exc_info=True)
    return roots


def _run_dir_allowed(run_dir: Path, roots: list[Path]) -> bool:
    """Whether a resolved run dir lives inside one of the allowed roots."""
    return any(run_dir.is_relative_to(root) for root in roots)


def _manifest_path_allowed(resolved: Path, *, roots: FileRoots) -> bool:
    """Whether a resolved manifest path sits inside a trusted root.

    Defense-in-depth (the run_dir entries inside are containment-checked
    again by :func:`validate_refresh_entries` anyway): a manifest may live in
    the runtime root (``get_runtime_root()``, honouring ``VIBE_TRADING_HOME``
    — where the evidence cache itself lives) or in any allowed run root. Any
    config-layer failure degrades to the runtime root only, never to "allow
    everything".
    """
    permitted: list[Path] = []
    try:
        permitted.append(roots.runtime_root.resolve())
    except Exception:  # noqa: BLE001 — config layer optional for this package
        logger.debug("runtime root unavailable", exc_info=True)
    permitted.extend(_allowed_refresh_run_roots(file_roots=roots))
    return any(resolved.is_relative_to(root) for root in permitted)


def load_manifest(path: str | Path, *, roots: FileRoots) -> list:
    """Read a refresh manifest file and return its run-spec entry list.

    Two shapes are accepted (plan §4.6): a JSON object with a ``runs`` array
    (``{"runs": [{strategy_id, run_dir, position_size?}, ...]}``) or a bare
    JSON array of the same entries. The manifest itself must sit inside the
    runtime root or an allowed run root (same containment discipline as the
    run_dir entries it names).

    Args:
        path: Manifest file path; ``~`` is expanded.
        roots: Configured containment roots; the manifest must sit under the runtime root or an
            allowed run root.

    Returns:
        The list of raw run-spec entries (not yet validated).

    Raises:
        ValueError: With an operator-facing message when the path escapes the
            allowed roots, the file is missing or unreadable, is not valid
            JSON, or has the wrong shape. The agent tool and the CLI share
            this helper so both surfaces report the same failure the same
            way.
    """
    manifest_path = Path(str(path)).expanduser()
    try:
        resolved_manifest = manifest_path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(
            f"manifest path {manifest_path} could not be resolved: {exc}"
        ) from exc
    if not _manifest_path_allowed(resolved_manifest, roots=roots):
        raise ValueError(
            f"manifest path {manifest_path} is outside the runtime root and "
            "the allowed run roots; place the manifest under one of them "
            "(e.g. next to the runs it lists)"
        )
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(
            f"manifest file {manifest_path} is missing or unreadable "
            f"({exc.strerror or 'I/O error'})"
        ) from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"manifest file {manifest_path} is not valid JSON: {exc.msg} "
            f"at line {exc.lineno} column {exc.colno}"
        ) from exc
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        runs = parsed.get("runs")
        if not isinstance(runs, list):
            raise ValueError(
                f"manifest file {manifest_path} must be a JSON object with a "
                "'runs' array or a bare JSON array of run specs"
            )
        return runs
    raise ValueError(
        f"manifest file {manifest_path} must be a JSON object with a 'runs' "
        "array or a bare JSON array of run specs"
    )


def validate_refresh_entries(
    entries: list, *, roots: FileRoots,
) -> tuple[list[dict], list[dict]]:
    """Split raw manifest entries into rebuild-ready specs and skip records.

    Per-entry validation (plan §4.6/D7): the entry must be a mapping with a
    non-empty ``strategy_id`` (capped at ``_MAX_STRING_PARAM_CHARS``) and a
    non-empty ``run_dir`` that resolves (expanduser + resolve) inside the
    allowed run roots. Offending entries are returned as
    ``{"run_dir": ..., "reason": ...}`` skip records — the remaining entries
    still process. An optional ``position_size`` is passed through untouched
    (the harness validates it).

    Args:
        entries: Raw run-spec entries from a manifest or inline ``runs``.
        roots: Configured containment roots each ``run_dir`` must resolve inside.

    Returns:
        ``(specs, skipped)`` — specs ready for ``rebuild_evidence`` and the
        skip records for the envelope.
    """
    roots = _allowed_refresh_run_roots(file_roots=roots)
    specs: list[dict] = []
    skipped: list[dict] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            skipped.append(
                {
                    "run_dir": None,
                    "reason": f"run spec at index {index} is not an object",
                }
            )
            continue
        run_dir_raw = entry.get("run_dir")
        run_dir_label = (
            str(run_dir_raw)
            if isinstance(run_dir_raw, str) and run_dir_raw.strip()
            else None
        )
        strategy_id = entry.get("strategy_id")
        if not isinstance(strategy_id, str) or not strategy_id.strip():
            skipped.append(
                {
                    "run_dir": run_dir_label,
                    "reason": "missing strategy_id or run_dir",
                }
            )
            continue
        if len(strategy_id) > _MAX_STRING_PARAM_CHARS:
            skipped.append(
                {
                    "run_dir": run_dir_label,
                    "reason": (
                        f"strategy_id is too long ({len(strategy_id)} chars; "
                        f"max {_MAX_STRING_PARAM_CHARS})"
                    ),
                }
            )
            continue
        if run_dir_label is None:
            skipped.append(
                {"run_dir": None, "reason": "missing strategy_id or run_dir"}
            )
            continue
        try:
            resolved = Path(run_dir_label).expanduser().resolve()
        except (OSError, RuntimeError) as exc:
            skipped.append(
                {
                    "run_dir": run_dir_label,
                    "reason": f"run_dir could not be resolved: {exc}",
                }
            )
            continue
        if not _run_dir_allowed(resolved, roots):
            skipped.append(
                {
                    "run_dir": run_dir_label,
                    "reason": f"{PATH_OUTSIDE_ALLOWED_ROOTS}:{run_dir_label}",
                }
            )
            continue
        spec: dict = {
            "strategy_id": strategy_id.strip(),
            "run_dir": str(resolved),
        }
        if "position_size" in entry:
            spec["position_size"] = entry["position_size"]
        specs.append(spec)
    return specs, skipped


def _bind_definition(spec: dict, projects, roots: FileRoots) -> None:
    """Pin the definition at refresh and reject a conflicting linked launch."""
    from .ids import kind_of
    from .lifecycle import verify_backtest
    from .runrefs import RunRef, resolve, to_ref
    from .shared import get_store
    from .store import idea_definition_sha256

    sid = spec["strategy_id"]
    if kind_of(sid) != "idea":
        return
    if projects is None:
        projects = get_store()
    idea = projects.get_idea(sid)
    if idea is None:
        raise ValueError("Idea unavailable. Check the project and idea id before refreshing.")
    digest = idea_definition_sha256(idea)
    path = Path(spec["run_dir"])
    ref = to_ref(path, file_roots=roots)
    if pin := projects.run_launch(idea, ref):
        if pin["launch_sha256"] != digest:
            raise ValueError("Idea definition changed since launch. Rerun the current idea.")
        verify_backtest(path, ref, pin["report_sha256"], roots)
    for edge in projects.edges(idea.project_id, kind="run", src=sid, include_stale=False):
        if not isinstance(edge.dst, dict) or edge.attrs.get("study_id"):
            continue
        try:
            ref = RunRef.from_dict(edge.dst)
            linked = resolve(ref, file_roots=roots).resolve()
        except (ValueError, KeyError, OSError, RuntimeError):
            continue
        if linked != path:
            continue
        if edge.attrs.get("launch_sha256", digest) != digest:
            raise ValueError("Idea definition changed since launch. Rerun the current idea.")
        if expected := edge.attrs.get("report_sha256"):
            verify_backtest(path, ref, expected, roots)
    spec["definition_sha256"] = digest


def refresh_evidence(
    *,
    roots: FileRoots,
    manifest_path: str | None = None,
    runs: list | None = None,
    scope: str = "all",
    evidence_store=None,
    project_store=None,
) -> dict:
    """Rebuild regime evidence from run artifacts (the agent tool and MCP share it).

    Validates the exactly-one-source rule, loads the manifest (or accepts
    inline ``runs``), validates every entry (path containment included), and
    rebuilds the DEFAULT evidence store — ``EvidenceStore()`` resolution:
    env override → runtime root → ``~/.vibe-trading``; NEVER a CWD-relative
    path.

    Args:
        roots: Configured containment roots for the manifest and every ``run_dir``.
        manifest_path: Path of a refresh manifest; exclusive with *runs*.
        runs: Inline run-spec entries; exclusive with *manifest_path*.
        scope: ``"all"`` rebuilds the whole store; ``"strategies"`` replaces only the regime sets
            of strategies that produced rows.
        project_store: Project definitions and report links, defaulting to the shared store.
        evidence_store: Store to rebuild; ``None`` uses the default ``EvidenceStore()``.

    Returns:
        The strict envelope ``{status, runs, strategies, rows, skipped}``
        where ``runs`` counts every supplied entry (processed + skipped) and
        ``skipped`` merges entry-level skips with harness skips.

    Raises:
        ValueError: Operator-facing usage errors (exactly-one rule violated,
            manifest missing/invalid/wrong shape, ``runs`` not an array,
            ``scope`` other than ``all`` or ``strategies``).
    """
    if manifest_path is not None and runs is not None:
        raise ValueError("provide exactly one of manifest_path or runs, not both")
    if manifest_path is None and runs is None:
        raise ValueError(
            "refresh_evidence requires exactly one of manifest_path or runs"
        )
    if manifest_path is not None:
        entries = load_manifest(manifest_path, roots=roots)
    else:
        if not isinstance(runs, list):
            raise ValueError(
                "runs must be an array of {strategy_id, run_dir, "
                "position_size?} objects"
            )
        entries = runs

    if scope not in {"all", "strategies"}:
        raise ValueError("scope must be all or strategies")
    specs, skipped = validate_refresh_entries(entries, roots=roots)
    from .adaptation_workflow import validate_adapted_run

    validated = []
    for spec in specs:
        try:
            validate_adapted_run(spec["strategy_id"], spec["run_dir"])
            _bind_definition(spec, project_store, roots)
        except ValueError as exc:
            skipped.append({"run_dir": spec["run_dir"], "reason": str(exc)})
        else:
            validated.append(spec)
    specs = validated
    if not specs:
        # Nothing admissible to rebuild from. Do NOT call rebuild_evidence:
        # an empty rebuild clears the store, and wiping the cache because
        # every input entry was invalid would be a destructive surprise.
        return {
            "status": "ok",
            "runs": len(entries),
            "strategies": 0,
            "rows": 0,
            "skipped": skipped,
        }

    from .evidence_harness import rebuild_evidence
    from .evidence_store import EvidenceStore

    result = dict(rebuild_evidence(specs, evidence_store if evidence_store is not None else EvidenceStore(), scope=scope))
    result["runs"] = len(entries)
    result["skipped"] = skipped + list(result.get("skipped", []))
    return result


def idea_runs(store: Any, idea_id: str, *, roots: FileRoots) -> list[dict[str, Any]]:
    """Return run specs for the runs linked to an idea.

    Args:
        store: Project store.
        idea_id: Strategy or factor idea.
        roots: Authorized run roots for this caller.

    Returns:
        Run specs excluding Lab studies, which are not backtest inputs.

    Raises:
        KeyError: For an unknown idea.
        ValueError: A pinned backtest changed since it was linked.
    """
    from .lifecycle import verify_backtest
    from .store import idea_definition_sha256
    from .runrefs import RunRef, resolve

    idea = store.get_idea(idea_id)
    if idea is None:
        raise KeyError(f"idea not found: {idea_id}")
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    definition = idea_definition_sha256(idea)
    for edge in store.edges(idea.project_id, kind="run", src=idea_id, include_stale=False):
        if edge.attrs.get("launch_sha256", definition) != definition:
            continue
        if not isinstance(edge.dst, dict) or edge.attrs.get("study_id"):
            continue
        try:
            ref = RunRef.from_dict(edge.dst)
            resolved = resolve(ref, file_roots=roots).resolve()
            run_dir = str(resolved)
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            if edge.attrs.get("report_sha256"):
                raise ValueError("Linked run unavailable. Restore the original run.") from exc
            continue
        if expected := edge.attrs.get("report_sha256"):
            if not _run_dir_allowed(resolved, _allowed_refresh_run_roots(file_roots=roots)):
                raise ValueError("Linked run is outside allowed roots.")
            verify_backtest(resolved, ref, expected, roots)
        if run_dir not in seen:
            seen.add(run_dir)
            specs.append({"strategy_id": idea_id, "run_dir": run_dir})
    return specs
