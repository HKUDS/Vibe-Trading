"""Strategy-discovery agent tools: evidence-gated discovery surface.

Five tools — ``list_strategies`` / ``query_strategies`` /
``get_strategy_evidence`` / ``refresh_strategy_evidence`` / ``adapt_strategy`` expose the
Strategy Discovery facade over the Alpha Zoo registry and the SDM strategy
store. The surface is evidence-gated: strategies carry computed per-regime
evidence rows instead of boolean scenario tags, and anything below the
evidence thresholds is flagged ``insufficient`` / ``marginal`` rather than
recommended.

The first three tools are read-only. The fourth,
``refresh_strategy_evidence``, is a WRITE tool with a deliberately narrow
scope: it rebuilds ONLY the disposable facade-owned evidence cache from
local backtest run artifacts (manifest-driven; plan D6/D7). It never writes
to the Alpha Zoo or SDM sources of truth, and it uses no network and no
credentials. ``adapt_strategy`` prepares a new SDM child for the existing
generate/backtest workflow and binds its own evidence inputs.

The facade is constructed lazily inside each ``execute()`` (never at import
time), parameter types are coerced/validated defensively (bad input yields
an error envelope, never a traceback), and any unexpected exception is
wrapped into the standard ``{"status": "error", ...}`` envelope.
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots

import json
import logging
from pathlib import Path
from typing import Any

from src.agent.tools import BaseTool, FileBoundTool

logger = logging.getLogger(__name__)

# Documented evidence-quality ladder. "any" only removes the quality floor;
# the other filters (min_trades, cost_feasible, min_sharpe) still apply, so
# it does NOT literally keep every stored row. The facade interprets levels.
_EVIDENCE_QUALITIES = ("adequate", "marginal", "insufficient", "any")

#: Length cap for free-text string parameters. Values are identifiers
#: (e.g. "alpha_zoo:<id>"), so anything larger is malformed or hostile.
_MAX_STRING_PARAM_CHARS = 500


def _err(msg: str) -> str:
    return json.dumps({"status": "error", "error": msg}, ensure_ascii=False)


def _get_facade() -> Any:
    """Construct the facade lazily so importing this module never touches the
    strategy-discovery storage layer until a tool actually runs."""
    from src.strategy_discovery import StrategyDiscoveryFacade

    return StrategyDiscoveryFacade()


def _envelope(result: Any) -> str:
    """Serialize a facade envelope defensively.

    The facade contract returns ``{"status": "ok", ...}`` or
    ``{"status": "error", "error": ...}`` dicts; anything else is wrapped
    so the agent always receives parseable JSON.
    """
    if not isinstance(result, dict):
        result = {"status": "ok", "result": result}
    return json.dumps(result, ensure_ascii=False)


def _coerce_int(value: Any, name: str, default: int) -> int:
    """Coerce an integer parameter; raise ``ValueError`` on bad input."""
    if value is None:
        return default
    if isinstance(value, bool):  # bool is an int subclass — reject explicitly
        raise ValueError(f"{name} must be an integer, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc


def _coerce_opt_float(value: Any, name: str) -> float | None:
    """Coerce an optional numeric parameter; reject NaN/inf and bad types."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, got {value!r}")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a number, got {value!r}") from exc
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return result


def _coerce_opt_str(value: Any, name: str) -> str | None:
    """Coerce an optional string parameter; blank/None become ``None``."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string, got {value!r}")
    if len(value) > _MAX_STRING_PARAM_CHARS:
        raise ValueError(
            f"{name} is too long ({len(value)} chars; "
            f"max {_MAX_STRING_PARAM_CHARS})"
        )
    text = value.strip()
    return text or None


def _coerce_bool(value: Any, name: str, default: bool) -> bool:
    """Coerce a boolean parameter, tolerating common LLM string forms."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    raise ValueError(f"{name} must be a boolean, got {value!r}")


class ListStrategiesTool(BaseTool):
    """List discoverable strategies from Alpha Zoo and the SDM store."""

    name = "list_strategies"
    description = (
        "List discoverable strategies across the Alpha Zoo registry and the "
        "SDM strategy store. Read-only catalogue of what strategies exist "
        "(identification metadata only). Rows carry evidence status; use "
        "get_strategy_evidence for the per-regime evidence behind any "
        "strategy. Nothing here is a recommendation — rows below the "
        "evidence threshold are flagged insufficient/marginal, not "
        "recommended."
    )
    catalog_summary = (
        "List strategies in the Alpha Zoo registry and SDM store with evidence status; filtered "
        "ranking is query_strategies."
    )
    parameters = {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "default": 20,
                "description": "Maximum number of strategies to return (default 20).",
            },
            "offset": {
                "type": "integer",
                "default": 0,
                "description": "Pagination offset for stable browsing (default 0).",
            },
            "source": {
                "type": "string",
                "description": (
                    "Optional source filter: alpha_zoo|sdm. Omit to browse "
                    "both sources."
                ),
            },
        },
        "required": [],
    }
    is_readonly = True
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        try:
            limit = _coerce_int(kwargs.get("limit"), "limit", 20)
            offset = _coerce_int(kwargs.get("offset"), "offset", 0)
            source = _coerce_opt_str(kwargs.get("source"), "source")
        except ValueError as exc:
            return _err(str(exc))
        if limit <= 0:
            return _err("limit must be > 0")
        if offset < 0:
            return _err("offset must be >= 0")
        try:
            facade = _get_facade()
            result = facade.list_strategies(limit=limit, offset=offset, source=source)
        except Exception:
            # Full detail goes to the server logs only; the envelope must not
            # echo raw exception text (it can leak internal paths).
            logger.exception("list_strategies failed")
            return _err("list_strategies failed internally; see server logs")
        return _envelope(result)


class QueryStrategiesTool(BaseTool):
    """Query strategies whose computed per-regime evidence passes filters."""

    name = "query_strategies"
    description = (
        "Query the strategy store for strategies whose computed evidence "
        "passes the given filters. Evidence-gated: results are ranked by "
        "per-regime evidence rows from reproducible backtests, not scenario "
        "tags. Strategies below the evidence thresholds are flagged "
        "insufficient/marginal rather than recommended. The cost screen "
        "keeps only strategies that clear the sizing-corrected breakeven."
    )
    catalog_summary = (
        "Rank strategies by computed per-regime evidence using Sharpe, trade-count and "
        "cost-feasibility filters."
    )
    parameters = {
        "type": "object",
        "properties": {
            "regime": {
                "type": "string",
                "description": (
                    "Optional market-regime filter: "
                    "bear_market/bull_market/structural. Omit to query all "
                    "regimes."
                ),
            },
            "min_sharpe": {
                "type": "number",
                "description": "Optional minimum Sharpe on the evidence rows.",
            },
            "min_evidence_quality": {
                "type": "string",
                "enum": list(_EVIDENCE_QUALITIES),
                "default": "adequate",
                "description": (
                    "Minimum evidence quality to keep: adequate (default), "
                    "marginal, insufficient, or any. 'any' only removes the "
                    "quality floor — rows must still pass the other filters "
                    "(min_trades, cost_feasible, min_sharpe) to be kept."
                ),
            },
            "min_trades": {
                "type": "integer",
                "default": 10,
                "description": (
                    "Minimum executed-trade count for evidence to count "
                    "(default 10)."
                ),
            },
            "cost_feasible": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Keep only strategies that pass the sizing-corrected "
                    "cost-breakeven screen (default true)."
                ),
            },
            "include_stale": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Also keep rows whose evidence window is stale "
                    "(default false). By default stale rows fail closed out "
                    "of recommendations; set true to inspect them — they are "
                    "surfaced with their stale-evidence: warnings and sorted "
                    "after non-stale rows. Relaxes the staleness gate only, "
                    "never any other gate."
                ),
            },
            "limit": {
                "type": "integer",
                "default": 10,
                "description": "Maximum number of strategies to return (default 10).",
            },
        },
        "required": [],
    }
    is_readonly = True
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        try:
            regime = _coerce_opt_str(kwargs.get("regime"), "regime")
            min_sharpe = _coerce_opt_float(kwargs.get("min_sharpe"), "min_sharpe")
            min_trades = _coerce_int(kwargs.get("min_trades"), "min_trades", 10)
            cost_feasible = _coerce_bool(
                kwargs.get("cost_feasible"), "cost_feasible", True
            )
            include_stale = _coerce_bool(
                kwargs.get("include_stale"), "include_stale", False
            )
            limit = _coerce_int(kwargs.get("limit"), "limit", 10)
        except ValueError as exc:
            return _err(str(exc))

        quality_raw = kwargs.get("min_evidence_quality")
        quality = "adequate" if quality_raw is None else quality_raw
        if not isinstance(quality, str) or quality not in _EVIDENCE_QUALITIES:
            return _err(
                "min_evidence_quality must be one of "
                "adequate|marginal|insufficient|any, got "
                f"{quality_raw!r}"
            )
        if min_trades < 0:
            return _err("min_trades must be >= 0")
        if limit <= 0:
            return _err("limit must be > 0")

        try:
            facade = _get_facade()
            result = facade.query_strategies(
                regime=regime,
                min_sharpe=min_sharpe,
                min_evidence_quality=quality,
                min_trades=min_trades,
                cost_feasible=cost_feasible,
                limit=limit,
                include_stale=include_stale,
            )
        except Exception:
            # Full detail goes to the server logs only; the envelope must not
            # echo raw exception text (it can leak internal paths).
            logger.exception("query_strategies failed")
            return _err("query_strategies failed internally; see server logs")
        return _envelope(result)


class GetStrategyEvidenceTool(BaseTool):
    """Return the per-regime evidence rows for one strategy."""

    name = "get_strategy_evidence"
    description = (
        "Return the computed per-regime evidence rows for one strategy. "
        "Shows what reproducible backtests support the strategy in each "
        "regime (trade count, coverage, Sharpe, cost breakeven). Rows below "
        "the evidence thresholds are flagged insufficient/marginal rather "
        "than recommended; the facade refuses regime assessments without "
        "computed evidence."
    )
    catalog_summary = (
        "Return the per-regime backtest evidence rows (trades, coverage, Sharpe, cost breakeven) "
        "behind one strategy_id."
    )
    parameters = {
        "type": "object",
        "properties": {
            "strategy_id": {
                "type": "string",
                "description": (
                    "Strategy identifier from list_strategies or " "query_strategies."
                ),
            },
            "regime": {
                "type": "string",
                "description": (
                    "Optional regime filter: "
                    "bear_market/bull_market/structural. Omit for all "
                    "regimes."
                ),
            },
        },
        "required": ["strategy_id"],
    }
    is_readonly = True
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        try:
            strategy_id = _coerce_opt_str(kwargs.get("strategy_id"), "strategy_id")
            regime = _coerce_opt_str(kwargs.get("regime"), "regime")
        except ValueError as exc:
            return _err(str(exc))
        if not strategy_id:
            return _err("get_strategy_evidence requires strategy_id (string)")
        try:
            facade = _get_facade()
            result = facade.get_strategy_evidence(strategy_id, regime=regime)
        except Exception:
            # Full detail goes to the server logs only; the envelope must not
            # echo raw exception text (it can leak internal paths).
            logger.exception("get_strategy_evidence failed")
            return _err("get_strategy_evidence failed internally; see server logs")
        return _envelope(result)


# ---------------------------------------------------------------------------
# refresh_strategy_evidence — manifest-driven cache rebuild (WRITE tool)
# ---------------------------------------------------------------------------

#: Stable skip-reason prefix for run dirs that resolve outside the allowed
#: roots (plan D7). The offending path follows the colon so the envelope stays
#: machine-readable and actionable at the same time.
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


def refresh_strategy_evidence_core(
    *,
    roots: FileRoots,
    manifest_path: str | None = None,
    runs: list | None = None,
    scope: str = "all",
) -> dict:
    """Shared refresh core for the agent tool and the CLI (one code path).

    Validates the exactly-one-source rule, loads the manifest (or accepts
    inline ``runs``), validates every entry (path containment included), and
    rebuilds the DEFAULT evidence store — ``EvidenceStore()`` resolution:
    env override → runtime root → ``~/.vibe-trading``; NEVER a CWD-relative
    path.

    Returns:
        The strict envelope ``{status, runs, strategies, rows, skipped}``
        where ``runs`` counts every supplied entry (processed + skipped) and
        ``skipped`` merges entry-level skips with harness skips.

    Raises:
        ValueError: Operator-facing usage errors (exactly-one rule violated,
            manifest missing/invalid/wrong shape, ``runs`` not an array).
    """
    if manifest_path is not None and runs is not None:
        raise ValueError("provide exactly one of manifest_path or runs, not both")
    if manifest_path is None and runs is None:
        raise ValueError(
            "refresh_strategy_evidence requires exactly one of manifest_path " "or runs"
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
    from src.strategy_discovery.adaptation_workflow import validate_adapted_run

    validated = []
    for spec in specs:
        try:
            validate_adapted_run(spec["strategy_id"], spec["run_dir"])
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

    from src.strategy_discovery import EvidenceStore, rebuild_evidence

    result = dict(rebuild_evidence(specs, EvidenceStore(), scope=scope))
    result["runs"] = len(entries)
    result["skipped"] = skipped + list(result.get("skipped", []))
    return result


class RefreshStrategyEvidenceTool(FileBoundTool, BaseTool):
    """Rebuild the disposable strategy-evidence cache from run artifacts."""

    name = "refresh_strategy_evidence"
    description = (
        "Refresh the strategy-discovery evidence cache from real backtest "
        "run artifacts. WRITE tool, disposable-cache scope only: it replaces "
        "the facade-owned evidence cache (default scope=all). Set scope=strategies to replace only successful named strategies, preserving other evidence. It "
        "never touches the Alpha Zoo or SDM sources of truth; no network, no "
        "credentials. Provide EXACTLY ONE of manifest_path (JSON manifest: "
        '{"runs": [{strategy_id, run_dir, position_size?}, ...]} — a bare '
        "JSON array of the same entries is also accepted) or runs (inline "
        "array of the same objects). Runs that fail the ingestion gates "
        "(unhealthy artifacts, path outside the allowed run roots) are "
        "skipped with machine-readable reasons while the rest still process."
    )
    catalog_summary = (
        "Rebuild the strategy evidence cache from real backtest run directories; this is the only "
        "write tool in discovery."
    )
    parameters = {
        "type": "object",
        "properties": {
            "scope": {
                "type": "string", "enum": ["all", "strategies"], "default": "all",
                "description": "Use strategies after adaptation to preserve the parent's and other strategies' evidence.",
            },
            "manifest_path": {
                "type": "string",
                "description": (
                    "Path to a JSON manifest file: an object with a 'runs' "
                    "array or a bare JSON array of "
                    "{strategy_id, run_dir, position_size?} entries. "
                    "Provide exactly one of manifest_path or runs."
                ),
            },
            "runs": {
                "type": "array",
                "description": (
                    "Inline run specs: an array of "
                    "{strategy_id, run_dir, position_size?} objects. "
                    "Provide exactly one of manifest_path or runs."
                ),
                "items": {"type": "object"},
            },
        },
        "required": [],
    }
    is_readonly = False
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        try:
            manifest_path = _coerce_opt_str(
                kwargs.get("manifest_path"), "manifest_path"
            )
        except ValueError as exc:
            return _err(str(exc))
        runs = kwargs.get("runs")
        if runs is not None and not isinstance(runs, list):
            return _err(
                "runs must be an array of {strategy_id, run_dir, "
                "position_size?} objects"
            )
        try:
            result = refresh_strategy_evidence_core(
                manifest_path=manifest_path, runs=runs, scope=kwargs.get("scope", "all"), roots=self.roots
            )
        except ValueError as exc:
            return _err(str(exc))
        except Exception:
            # Full detail goes to the server logs only; the envelope must not
            # echo raw exception text (it can leak internal paths).
            logger.exception("refresh_strategy_evidence failed")
            return _err("refresh_strategy_evidence failed internally; see server logs")
        return _envelope(result)


class AdaptStrategyTool(BaseTool):
    """Prepare a child for the existing strategy-generate/backtest workflow."""

    name = "adapt_strategy"
    description = (
        "Prepare a new SDM child from a strategy with adequate, non-stale evidence. "
        "Preserves signal, entry and exit definitions; only universe, name and sizing "
        "may change. Returns the description and assigned run directory. Then load "
        "strategy-generate, write the child's own SignalEngine, backtest it and call "
        "refresh_strategy_evidence with scope=strategies. Never inherits parent metrics."
    )
    catalog_summary = (
        "Prepare a new SDM child strategy from a parent with adequate evidence, changing only "
        "universe, name or sizing."
    )
    parameters = {
        "type": "object",
        "properties": {
            "strategy_id": {"type": "string", "description": "Parent sdm: id from list_strategies."},
            "name": {"type": "string", "description": "Name of the new child strategy."},
            "universe": {"type": "string", "description": "Target universe description."},
            "config": {"type": "object", "description": "Backtest config with explicit codes, source, start_date and end_date; no guessed costs or data inputs."},
            "position_sizing": {"type": "string", "description": "Optional new sizing description; omit to preserve parent's."},
        },
        "required": ["strategy_id", "name", "universe", "config"],
    }
    is_readonly = False

    def execute(self, **kwargs: Any) -> str:
        from src.strategy_discovery.adaptation_workflow import prepare_adaptation

        try:
            result = prepare_adaptation(**{key: kwargs[key] for key in self.parameters["properties"] if key in kwargs})
            return _envelope(result)
        except (ValueError, TypeError) as exc:
            return _err(str(exc))
        except Exception:
            logger.exception("strategy adaptation preparation failed")
            return _err("strategy adaptation preparation failed; see server logs")
