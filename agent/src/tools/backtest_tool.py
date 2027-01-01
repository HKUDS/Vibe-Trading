"""Backtest execution tool: validates config.json + signal_engine.py and runs the built-in engine."""

from __future__ import annotations

from src.tools.tool_errors import status_error
from src.tools.path_utils import FileRoots

from hashlib import sha256
import json
import subprocess
from pathlib import Path
from typing import Any

from backtest.loaders.registry import VALID_SOURCES
from src.kernel.progress import emit_progress
from src.agent.tools import BaseTool, FileBoundTool
from src.config.accessor import get_env_config
from src.config.limits import TOOL_RESULT_LIMIT
from src.core.runner import Runner
from src.core.state import RunStateStore
from src.projects.sdm_models import BENCH_TYPES
from src.tools.backtest_progress import relay_progress
from src.tools.backtest_summary import collect_ohlcv_paths, try_build_backtest_summary
from src.tools.path_utils import safe_run_dir
from src.tools.redaction import redact_text


def _backtest_timeout_seconds() -> float | None:
    """Return the configured backtest subprocess timeout.

    The backtest is a write-style tool, so the agent-loop timeout does not
    cancel it.  The subprocess still needs its own bound, which follows the
    same ``VIBE_TRADING_TOOL_TIMEOUT_SECONDS`` setting used by the loop.  A
    non-positive value keeps the historical "disabled" semantics.

    Returns:
        Positive timeout in seconds, or ``None`` to disable the bound.
    """
    configured = float(get_env_config().agent_tuning.vibe_trading_tool_timeout_seconds)
    return configured if configured > 0 else None


def _timeout_output(value: Any) -> str:
    """Normalize ``TimeoutExpired`` output for persistence and JSON."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _persist_timeout_output(run_path: Path, exc: subprocess.TimeoutExpired) -> dict[str, str]:
    """Persist partial subprocess output after a timeout.

    ``subprocess.run`` exposes captured output on ``TimeoutExpired`` when pipes
    are used. Preserve the redacted output so a timed-out run remains
    diagnosable instead of appearing to have produced nothing.
    """
    output = {
        "stdout": redact_text(_timeout_output(exc.stdout)),
        "stderr": redact_text(_timeout_output(exc.stderr)),
    }
    log_dir = run_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "runner_stdout.txt").write_text(output["stdout"], encoding="utf-8")
    (log_dir / "runner_stderr.txt").write_text(output["stderr"], encoding="utf-8")
    return output


#: Strategy metrics copied from ``artifacts/metrics.csv`` into a bench row. A
#: strategy backtest has no cross-sectional IC, so the factor columns stay
#: ``None`` rather than being filled with a stand-in.
_BENCH_METRIC_COLUMNS = ("sharpe", "annual_return", "max_drawdown", "calmar")

#: Bench type of a run whose config does not declare one; it is left out of
#: decay monitoring (see ``DECAY_BENCH_TYPES``).
_DEFAULT_BENCH_TYPE = "manual"


def _bench_inputs(run_path):
    """Pin the files the engine is about to use for a declared idea."""
    from src.research_lab.provenance import _file

    return {name: sha256(_file(run_path, name).read_bytes()).hexdigest()
            for name in ("config.json", "code/signal_engine.py")}


def _bench_report(run_path, config, inputs, data):
    """Check the exact bytes used for the measurement against the completed report."""
    from src.projects.lifecycle import _document
    from src.research_lab.provenance import check_artifacts

    card, digest = _document(run_path, "run_card.json")
    check_artifacts(run_path, card)
    hashes = {item["path"]: item["sha256"] for item in card.get("artifacts", [])}
    expected = {**inputs, "artifacts/metrics.csv": sha256(data).hexdigest()}
    if (any(hashes.get(k) != v for k, v in expected.items())
            or _document(run_path, "config.json")[0] != config):
        raise ValueError("Report inputs or metrics changed. Rerun in a new directory.")
    return digest


def _bench_launch(config):
    """Read the declared idea before the subprocess, without blocking unrelated runs."""
    idea_id = str(config.get("idea_id") or "").strip()
    artifact_id = str(config.get("artifact_id") or "").strip()
    if not idea_id and not artifact_id:
        return None
    try:
        from src.projects.ids import kind_of
        from src.projects.importer import legacy_id_map
        from src.projects.shared import get_store
        from src.projects.store import idea_definition_sha256

        store = get_store()
        if not idea_id:
            idea_id = artifact_id if kind_of(artifact_id) == "idea" else legacy_id_map(store).get(artifact_id, "")
        idea = store.get_idea(idea_id) if idea_id else None
        if idea and idea.idea_id == idea_id and idea.kind in ("strategy", "factor"):
            return idea_id, idea.project_id, idea_definition_sha256(idea)
    except Exception:
        # The engine can still produce a report. The write path below must
        # refuse the measurement even if the idea becomes readable later.
        return None
    return None


def _record_bench_if_declared(
    config: dict[str, Any], run_path: Path, *, success: bool, launch: tuple[str, str, str] | None,
    inputs: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Record the run in the bench history of the idea its config declares.

    A backtest cannot tell which idea it serves, so the link is declared
    through ``idea_id`` in ``config.json``. An ``artifact_id`` (the strategy
    store's id, before ideas) is still read and mapped through the import's id
    map, so configs written before the project store keep recording. The bench type comes
    from ``bench_type`` in the config and defaults to ``manual`` (see
    ``DECAY_BENCH_TYPES``). ``category`` stays ``None``: grading a run alive or
    dead belongs to the evaluation step, not to the runner that produced the
    numbers.

    One row is kept per distinct measurement. A rerun that reproduces a stored
    measurement is skipped atomically, even from another directory or
    concurrent process. A changed measurement needs a new report directory.

    Args:
        config: Parsed ``config.json`` of the run.
        run_path: Resolved run directory.
        success: Whether the backtest engine finished successfully.
        launch: Declared idea, project and definition digest captured before execution.
        inputs: Strategy and config digests captured before the subprocess.

    Returns:
        ``None`` when the config declares neither id. Otherwise a dict with
        ``status`` (``recorded``, ``skipped`` or ``failed``) and ``idea_id``
        (and ``artifact_id`` when that is what the config named), plus
        ``bench_type`` when recorded or ``reason`` otherwise. A recorded run is
        also linked to the idea as a run edge carrying its metrics. Errors are reported here instead of raised, so bookkeeping
        never turns a successful backtest into a failed one.
    """
    idea_id = str(config.get("idea_id") or "").strip()
    artifact_id = str(config.get("artifact_id") or "").strip()
    if not idea_id and not artifact_id:
        return None

    def _outcome(status: str, **detail: str) -> dict[str, Any]:
        named = {"idea_id": idea_id or None}
        if artifact_id:
            named["artifact_id"] = artifact_id
        return {"status": status, **named, **detail}

    if not success:
        return _outcome("skipped", reason="backtest did not succeed")

    bench_type = str(config.get("bench_type") or _DEFAULT_BENCH_TYPE).strip()
    if bench_type not in BENCH_TYPES:
        return _outcome(
            "failed",
            reason=f"bench_type must be one of {', '.join(BENCH_TYPES)}, "
            f"got {bench_type!r}",
        )

    try:
        from src.projects.ids import kind_of
        from src.projects.importer import legacy_id_map
        from src.projects.run_artifacts import metrics_row, parse_finite_float
        from src.research_lab.provenance import _file
        from src.projects.sdm_models import BenchResult
        from src.projects.shared import get_store

        if not (run_path / "artifacts/metrics.csv").is_file():
            return _outcome("skipped", reason="artifacts/metrics.csv missing or empty")
        data = _file(run_path, "artifacts/metrics.csv").read_bytes()
        row, trade_count = metrics_row(data)
        metrics = {k: v for k in _BENCH_METRIC_COLUMNS if (v := parse_finite_float(row.get(k))) is not None}
        if not row:
            return _outcome("skipped", reason="artifacts/metrics.csv missing or empty")
        if not metrics:
            return _outcome(
                "skipped",
                reason="metrics.csv has no finite " + ", ".join(_BENCH_METRIC_COLUMNS),
            )
        # A run without trades has nothing to measure decay against, and its
        # zero-valued metrics would read as a real collapse in performance.
        if trade_count is None:
            return _outcome("skipped", reason="metrics.csv has no usable trade_count")
        if trade_count <= 0:
            return _outcome("skipped", reason="backtest produced no trades")

        store = get_store()
        if not idea_id:
            idea_id = artifact_id if kind_of(artifact_id) == "idea" else legacy_id_map(store).get(artifact_id, "")
            if not idea_id:
                return _outcome("failed", reason="artifact_id was not imported into a project")
        try:
            idea = store.get_idea(idea_id)
        except ValueError:
            idea = None
        if idea is None or idea.kind == "hypothesis":
            return _outcome("failed", reason="idea_id names no strategy or factor idea")

        if launch is None or launch[:2] != (idea_id, idea.project_id):
            return _outcome("failed", reason="Idea unavailable or changed since launch. Check the idea and rerun.")
        launch_sha256 = launch[2]
        result = BenchResult(
            artifact_id=idea_id,
            bench_type=bench_type,
            test_start=str(config.get("start_date") or "") or None,
            test_end=str(config.get("end_date") or "") or None,
            run_dir=str(run_path),
            **metrics,
        )
        if inputs is None:
            return _outcome("failed", reason="Missing input hashes at launch. Rerun in a new directory.")
        digest = _bench_report(run_path, config, inputs, data)
        attrs = {"metrics": metrics, "bench_type": bench_type, "report_sha256": digest}
        if store.record_bench(result, once=True, launch_sha256=launch_sha256, run_attrs=attrs) is None:
            return _outcome("skipped", reason="identical bench already recorded")
        return _outcome("recorded", bench_type=bench_type)
    except Exception as exc:  # noqa: BLE001
        return _outcome("failed", reason=f"{type(exc).__name__}: {exc}")


def run_backtest(run_dir: str, *, roots: FileRoots) -> str:
    """Run backtest: validate config.json + signal_engine.py, invoke built-in engine.

    Args:
        run_dir: Path to the run directory.

    Returns:
        JSON-formatted execution result.
    """
    emit_progress("validate", message="validating run_dir and config")
    try:
        run_path = safe_run_dir(run_dir, roots=roots)
    except ValueError as exc:
        return status_error(str(exc))

    config_path = run_path / "config.json"
    if not config_path.exists():
        return json.dumps(
            {
                "status": "error",
                "error": f"config.json not found in {run_path}",
                "hint": "config.json belongs at the root of run_dir.",
            },
            ensure_ascii=False,
        )

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return status_error(f"config.json parse error: {e}")

    if "source" not in config:
        return status_error("config.json missing 'source' field (tushare/okx/yfinance)")

    if config["source"] not in VALID_SOURCES:
        return status_error(f"source must be one of {VALID_SOURCES}, got: {config['source']}")

    signal_path = run_path / "code" / "signal_engine.py"
    if not signal_path.exists():
        return json.dumps(
            {
                "status": "error",
                "error": f"code/signal_engine.py not found in {run_path}",
                "hint": "signal_engine.py belongs in code/ inside run_dir.",
            },
            ensure_ascii=False,
        )

    agent_root = Path(__file__).resolve().parents[2]
    entry_script = agent_root / "backtest" / "runner.py"

    snapshot = None
    if "history_job_id" in config:
        from src.data_gateway.history_backtest import freeze_history

        try:
            snapshot = freeze_history(config, run_path)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            return status_error(f"Cannot use selected history: {exc}")

    launch = _bench_launch(config)
    inputs = None
    if launch:
        try:
            inputs = _bench_inputs(run_path)
        except (OSError, ValueError):
            launch = None
    runner = Runner(timeout=_backtest_timeout_seconds())
    try:
        snapshot_args = ["--history-snapshot", str(snapshot)] if snapshot else []
        with relay_progress(run_path, config.get("codes")) as progress_args:
            result = runner.execute(
                entry_script,
                run_path,
                cwd=agent_root,
                cli_args=[str(run_path), *progress_args, *snapshot_args],
            )
    except subprocess.TimeoutExpired as exc:
        # The lifecycle block below is unreachable on a timeout, so record the
        # failure here — otherwise the run is indistinguishable from never-run
        # (the evidence gate fail-closes either way, but the reason is lost).
        timeout_output = _persist_timeout_output(run_path, exc)
        timeout_label = f"{runner.timeout}s" if runner.timeout is not None else "the configured limit"
        reason = f"backtest engine timed out after {timeout_label}"
        RunStateStore().mark_failure(run_path, reason)
        response = {
            "status": "error",
            "error": reason,
            "run_dir": run_dir,
        }
        if timeout_output["stdout"]:
            response["stdout"] = timeout_output["stdout"][-2000:]
        if timeout_output["stderr"]:
            response["stderr"] = timeout_output["stderr"][-2000:]
        return json.dumps(response, ensure_ascii=False)

    # Record lifecycle status so tool-driven runs are ingestible by the
    # evidence pipeline: refresh_evidence fail-closes without
    # state.json, which previously only the runtime loop wrote (#1412).
    # Same contract as the runtime — success, or failure with a reason.
    state_store = RunStateStore()
    if result.success:
        state_store.mark_success(run_path)
    else:
        state_store.mark_failure(run_path, f"backtest engine exited with code {result.exit_code}")

    bench_record = _record_bench_if_declared(config, run_path, success=result.success, launch=launch, inputs=inputs)

    emit_progress("finalize", message="collecting artifacts")
    artifacts_found = {name: str(path) for name, path in result.artifacts.items()}
    envelope: dict[str, Any] = {
        "status": "ok" if result.success else "error",
        "exit_code": result.exit_code,
        "stdout": result.stdout[-2000:] if len(result.stdout) > 2000 else result.stdout,
        "stderr": result.stderr[-2000:] if len(result.stderr) > 2000 else result.stderr,
        "artifacts": artifacts_found,
        "run_dir": run_dir,
    }
    if snapshot is not None:
        envelope["history_job_id"] = config["history_job_id"]
        envelope["history_manifest"] = str(snapshot.relative_to(run_path))
    if bench_record is not None:
        envelope["bench_record"] = bench_record
    if result.success:
        # Small envelopes retain the legacy fields unchanged. Oversized
        # envelopes are fitted below with explicit omission notices. A missing
        # or corrupt run card never turns a successful run into an error.
        ohlcv_paths = collect_ohlcv_paths(run_path)
        artifacts_found["ohlcv"] = ohlcv_paths
        summary = try_build_backtest_summary(run_path, ohlcv_paths)
        if summary is not None:
            envelope["summary"] = summary
    return _serialize_result(envelope)


def _serialize_result(envelope: dict[str, Any]) -> str:
    """Keep structured results usable through the agent's delivery cap."""
    def encode() -> str:
        return json.dumps(envelope, ensure_ascii=False)

    if len(encode()) <= TOOL_RESULT_LIMIT:
        return encode()
    for key in ("stdout", "stderr"):
        if envelope.get(key):
            envelope[key] = ""
            envelope["logs_omitted"] = "Read the run logs for full stdout/stderr."
    summary = envelope.get("summary")
    if isinstance(summary, dict):
        points = summary.get("equity_preview", [])
        sources = summary.get("metric_sources")
        if isinstance(sources, dict) and len(encode()) > TOOL_RESULT_LIMIT:
            # Every field points into the same run. Avoid repeating its absolute
            # path dozens of times before sacrificing any numerical evidence.
            summary["metric_sources"] = {k: f"artifacts/metrics.csv::{k}" for k in sources}
            summary["paths_relative_to"] = "run_dir"
        while len(encode()) > TOOL_RESULT_LIMIT and len(points) > 2:
            count = max(2, len(points) // 2)
            points = [points[i * (len(points) - 1) // (count - 1)] for i in range(count)]
            summary["equity_preview"] = points
        if len(encode()) > TOOL_RESULT_LIMIT:
            envelope.pop("summary")
            # Preserve verified evidence even for a text-only background wake.
            facts = {k: summary[k] for k in ("metrics", "execution", "execution_costs", "warnings") if k in summary}
            facts["metric_source"] = "run_dir/artifacts/metrics.csv, by column name"
            envelope["run_facts"] = facts
            envelope["summary_omitted"] = "Summary exceeds the result budget; inspect run_card.json locally or use read_run_artifact in meta mode."
            if len(encode()) > TOOL_RESULT_LIMIT:
                metrics = facts.get("metrics", {})
                facts["metrics"] = {k: metrics[k] for k in (
                    "total_return", "annual_return", "max_drawdown", "sharpe", "trade_count",
                    "benchmark_return", "benchmark_label", "excess_return", "final_value"
                ) if k in metrics}
                facts["partial"] = True
                if len(encode()) > TOOL_RESULT_LIMIT:
                    envelope.pop("run_facts")
    if len(encode()) > TOOL_RESULT_LIMIT:
        envelope["artifacts"] = {}
        envelope["artifacts_omitted"] = "Artifact paths exceed the result budget; inspect the run directory with read_file."
    return encode()


class BacktestTool(FileBoundTool, BaseTool):
    """Backtest execution tool."""

    name = "backtest"
    background_safe = True
    description = (
        "Run a backtest on a run directory: validate config.json and signal_engine.py, "
        "then invoke the built-in engine. For US stocks/ETFs use slippage_us for per-side "
        "slippage (5 bps = 0.0005); generic commission is not a US slippage setting. "
        "To reuse verified Binance BASE-USDT-PERP 1H/4H history, set history_job_id in config.json "
        "with source=binance and the exact job codes, dates and interval. "
        "Report the actual execution_costs; the returned metric_sources identify the "
        "underlying metric files. Use returned summary or run_facts directly for metrics. "
        "execution.first_bar/last_bar delimit evaluation after warmup. Distinguish fill_count "
        "(individual executions) from trade_count. Verify signal timing separately."
    )
    catalog_summary = "Run a prepared strategy or evaluate an Alpha Zoo cash portfolio."
    parameters = {
        "type": "object",
        "properties": {
            "run_dir": {"type": "string", "description": "Path to the run directory"},
            "alpha_strategy": {
                "type": "object",
                "description": (
                    "Instead of a prepared run, supply alpha_ids, codes, start_date, end_date and top_n. "
                    "Optional method (equal, explicit with weights, ic, icir), window, rebalance "
                    "(daily, weekly, monthly), initial_cash, source (paper_raw for US/HK native bars and actions), slippage_bps, max_participation "
                    "(fraction), adv_window, impact_coefficient, fees (market fee overrides), etfs, hk_lot_sizes, idea_id, membership [{known_on,day,members}], actions [{symbol,day,ratio,cash,pay_date,delist}] with raw local bars. "
                    "For local or paper_raw, optional action_reference supplies separate source, source_sha256, "
                    "codes, start, end and complete split and cash actions. Unscheduled dividends stay receivable."
                ),
            },
        },
    }
    repeatable = True
    is_readonly = False

    def execute(self, **kwargs) -> str:
        """Execute backtest."""
        if kwargs.get("alpha_strategy") is not None:
            return build_alpha_run(kwargs["alpha_strategy"], roots=self.roots)
        if not kwargs.get("run_dir"):
            return json.dumps({"status": "error", "error": "Supply run_dir or alpha_strategy"})
        return run_backtest(kwargs["run_dir"], roots=self.roots)


def build_alpha_run(spec: dict, *, roots: FileRoots) -> str:
    """Validate an Alpha Zoo specification and return the sandbox run receipt.

    Args:
        spec: Structured strategy inputs.
        roots: Caller path policy.

    Returns:
        JSON success or validation error.
    """
    from src.factors.strategy_run import AlphaStrategyRequest, run_strategy

    try:
        result = run_strategy(AlphaStrategyRequest.model_validate(spec), roots=roots)
    except (ValueError, KeyError) as exc:
        result = {"status": "error", "error": str(exc)}
    return json.dumps(result, ensure_ascii=False, allow_nan=False)
