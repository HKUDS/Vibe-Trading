"""A backtest whose config declares an idea lands in that idea's bench history.

Decay monitoring reads ``bench_history``, so the rows written here decide what
it sees: which runs count towards decay, whether a rerun is a new measurement,
and whether an idle run can pose as one.
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.projects.decay_metrics import DECAY_BENCH_TYPES
from src.projects.sdm_models import Artifact, ArtifactType, BenchResult
from src.tools.backtest_tool import run_backtest
from src.tools.project_tool import ProjectTool, ProjectWriteTool
from tests.projects.ideas_fixture import SdmView, idea_store

_METRICS_HEADER = "sharpe,annual_return,max_drawdown,calmar,trade_count\n"
_METRICS_ROW = "0.7845,0.1067,-0.2123,0.5026,1427\n"


@dataclass
class _FakeRunResult:
    success: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    artifacts: dict[str, Path] = field(default_factory=dict)


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The shared project store of a fresh runtime root, through the SDM interface."""
    from src.projects import shared

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    projects = shared.get_store()
    project = projects.create_project("bench", "fixture")
    yield SdmView(projects, project_id=project.project_id)
    shared.reset()


@pytest.fixture()
def artifact_id(store: Any) -> str:
    """A registered strategy artifact."""
    return store.register_artifact(
        Artifact(
            id="",
            type=ArtifactType.STRATEGY,
            name="inverse vol weighting",
            universe="equity_hk",
        )
    )


@pytest.fixture()
def run_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Directory the backtest tool is allowed to run in."""
    root = tmp_path / "runs"
    root.mkdir()
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(root))
    return root


@pytest.fixture()
def run_dir(run_root: Path) -> Path:
    """A run directory holding the metrics of a run that traded."""
    return _make_run_dir(run_root, "run")


def _make_run_dir(root: Path, name: str, metrics_row: str = _METRICS_ROW) -> Path:
    run_dir = root / name
    (run_dir / "code").mkdir(parents=True)
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "code" / "signal_engine.py").write_text("", encoding="utf-8")
    _write_metrics(run_dir, metrics_row)
    return run_dir


def _write_metrics(run_dir: Path, row: str, header: str = _METRICS_HEADER) -> None:
    metrics_path = run_dir / "artifacts" / "metrics.csv"
    metrics_path.write_text(header + row, encoding="utf-8")


def _write_config(run_dir: Path, **extra: Any) -> None:
    config = {
        "source": "yfinance",
        "start_date": "2021-01-04",
        "end_date": "2026-09-25",
        **extra,
    }
    (run_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")


def _run(run_dir: Path, *, success: bool = True, exit_code: int = 0, emit_card: bool = True) -> dict[str, Any]:
    with (
        patch("src.tools.backtest_tool.emit_progress"),
        patch("src.tools.backtest_tool.Runner") as runner_cls,
    ):
        if success and emit_card:
            _pin_card(run_dir)
        runner_cls.return_value.execute.return_value = _FakeRunResult(
            success=success, exit_code=exit_code
        )
        return json.loads(run_backtest(str(run_dir), roots=FileRoots.from_config(get_env_config().api)))


def _decay_check(artifact_id: str) -> dict[str, Any]:
    return json.loads(ProjectTool().execute(action="decay_check", id=artifact_id))


# -- recording ---------------------------------------------------------------


def test_declared_run_is_recorded_as_manual_by_default(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id)

    envelope = _run(run_dir)

    assert envelope["status"] == "ok", envelope
    assert envelope["bench_record"] == {
        "status": "recorded",
        "idea_id": artifact_id,
        "bench_type": "manual",
    }
    (row,) = store.get_bench_history(artifact_id)
    assert row.bench_type == "manual"
    assert row.sharpe == pytest.approx(0.7845)
    assert row.annual_return == pytest.approx(0.1067)
    assert row.max_drawdown == pytest.approx(-0.2123)
    assert row.calmar == pytest.approx(0.5026)
    assert (row.test_start, row.test_end) == ("2021-01-04", "2026-09-25")
    assert row.run_dir == str(run_dir)


def test_runner_leaves_grading_and_factor_metrics_empty(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    """Alive or dead is the evaluation step's verdict, and a strategy has no IC."""
    _write_config(run_dir, idea_id=artifact_id)

    _run(run_dir)

    (row,) = store.get_bench_history(artifact_id)
    assert row.category is None
    assert row.ic_mean is None
    assert row.ic_std is None
    assert row.ir is None
    assert row.ic_positive_ratio is None
    assert row.t_stat is None


@pytest.mark.parametrize("bench_type", ["initial", "periodic", "manual"])
def test_declared_bench_type_is_recorded(
    run_dir: Path, store: Any, artifact_id: str, bench_type: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id, bench_type=bench_type)

    envelope = _run(run_dir)

    assert envelope["bench_record"]["bench_type"] == bench_type
    (row,) = store.get_bench_history(artifact_id)
    assert row.bench_type == bench_type


def test_unknown_bench_type_is_refused(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id, bench_type="weekly")

    envelope = _run(run_dir)

    assert envelope["status"] == "ok"
    assert envelope["bench_record"]["status"] == "failed"
    assert store.get_bench_history(artifact_id) == []


def test_only_declared_periodic_runs_feed_decay(
    run_root: Path, store: Any, artifact_id: str
) -> None:
    """Default runs are bookkeeping; decay moves only on runs declared for it."""
    for index in range(3):
        manual = _make_run_dir(
            run_root, f"manual{index}", f"0.{index + 1},0.1,-0.2,0.5,10\n"
        )
        _write_config(manual, idea_id=artifact_id)
        _run(manual)

    assert len(store.get_bench_history(artifact_id)) == 3
    assert _decay_check(artifact_id)["signal"] == "insufficient_data"

    for index in range(3):
        periodic = _make_run_dir(
            run_root, f"periodic{index}", f"1.{index + 1},0.1,-0.2,0.5,10\n"
        )
        _write_config(periodic, idea_id=artifact_id, bench_type="periodic")
        _run(periodic)

    result = _decay_check(artifact_id)
    assert result["signal"] != "insufficient_data", result
    assert result["metrics"]["baseline_sharpe"] == pytest.approx(1.2)


# -- reruns ------------------------------------------------------------------


def test_identical_rerun_is_not_recorded_twice(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    """The same measurement counted twice would look like two confirmations."""
    _write_config(run_dir, idea_id=artifact_id)
    _run(run_dir)

    envelope = _run(run_dir)

    assert envelope["bench_record"] == {
        "status": "skipped",
        "idea_id": artifact_id,
        "reason": "identical bench already recorded",
    }
    assert len(store.get_bench_history(artifact_id)) == 1


def test_copied_runs_cannot_meet_the_decay_floor(run_root, store, artifact_id):
    for index in range(3):
        copied = _make_run_dir(run_root, f"copy-{index}")
        _write_config(copied, idea_id=artifact_id, bench_type="periodic")
        result = _run(copied)
        assert result["bench_record"]["status"] == ("recorded" if index == 0 else "skipped")
    assert len(store.get_bench_history(artifact_id)) == 1
    assert _decay_check(artifact_id)["signal"] == "insufficient_data"


def test_same_metrics_on_a_new_window_are_new_evidence(run_root, store, artifact_id):
    for index in range(2):
        run = _make_run_dir(run_root, f"window-{index}")
        _write_config(run, idea_id=artifact_id, bench_type="periodic", end_date=f"2026-09-{25 + index}")
        assert _run(run)["bench_record"]["status"] == "recorded"
    assert len(store.get_bench_history(artifact_id)) == 2


def test_rerun_with_changed_metrics_is_recorded(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    """A fresh report that measured something new is kept."""
    _write_config(run_dir, idea_id=artifact_id)
    _run(run_dir)
    run_dir = _make_run_dir(run_dir.parent, "second")
    _write_config(run_dir, idea_id=artifact_id)
    _write_metrics(run_dir, "0.6012,0.0911,-0.2500,0.3644,1388\n")

    envelope = _run(run_dir)

    assert envelope["bench_record"]["status"] == "recorded"
    sharpes = [row.sharpe for row in store.get_bench_history(artifact_id)]
    assert sharpes == pytest.approx([0.6012, 0.7845])


# -- runs that must not be recorded ------------------------------------------


def test_undeclared_run_keeps_legacy_envelope_and_writes_nothing(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir)

    envelope = _run(run_dir)

    assert envelope["status"] == "ok", envelope
    assert "bench_record" not in envelope
    assert store.get_bench_history(artifact_id) == []


def test_failed_backtest_records_no_bench(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id)

    envelope = _run(run_dir, success=False, exit_code=3)

    assert envelope["status"] == "error"
    assert envelope["bench_record"] == {
        "status": "skipped",
        "idea_id": artifact_id,
        "reason": "backtest did not succeed",
    }
    assert store.get_bench_history(artifact_id) == []


def test_zero_trade_run_is_skipped(run_dir: Path, store: Any, artifact_id: str) -> None:
    """Zero-valued metrics from an idle run would read as a performance collapse."""
    _write_config(run_dir, idea_id=artifact_id)
    _write_metrics(run_dir, "0,0,0,0,0\n")

    envelope = _run(run_dir)

    assert envelope["bench_record"] == {
        "status": "skipped",
        "idea_id": artifact_id,
        "reason": "backtest produced no trades",
    }
    assert store.get_bench_history(artifact_id) == []


def test_metrics_without_trade_count_are_skipped(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id)
    _write_metrics(
        run_dir,
        "0.7845,0.1067,-0.2123,0.5026\n",
        header="sharpe,annual_return,max_drawdown,calmar\n",
    )

    envelope = _run(run_dir)

    assert envelope["bench_record"]["status"] == "skipped"
    assert store.get_bench_history(artifact_id) == []


def test_missing_metrics_csv_is_skipped(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    """An empty row would count towards the decay floor with nothing to measure."""
    _write_config(run_dir, idea_id=artifact_id)
    (run_dir / "artifacts" / "metrics.csv").unlink()

    envelope = _run(run_dir)

    assert envelope["bench_record"]["status"] == "skipped"
    assert store.get_bench_history(artifact_id) == []


def test_store_failure_is_reported_without_failing_the_backtest(
    run_dir: Path, store: Any, artifact_id: str
) -> None:
    _write_config(run_dir, idea_id=artifact_id)

    with patch(
        "src.projects.store.ProjectStore.record_bench",
        side_effect=RuntimeError("disk full"),
    ):
        envelope = _run(run_dir)

    assert envelope["status"] == "ok"
    assert envelope["bench_record"]["status"] == "failed"
    assert "disk full" in envelope["bench_record"]["reason"]
    assert store.get_bench_history(artifact_id) == []


def test_unregistered_artifact_id_is_refused(run_dir: Path, store: Any) -> None:
    """A mistyped id must surface as a failure, not as an orphaned row."""
    _write_config(run_dir, artifact_id="never-registered")

    envelope = _run(run_dir)

    assert envelope["status"] == "ok"
    assert envelope["bench_record"]["status"] == "failed"
    assert envelope["bench_record"]["reason"] == "artifact_id was not imported into a project"


def test_an_imported_artifact_id_still_records_on_its_idea(run_dir: Path, store: Any, artifact_id: str) -> None:
    """A config written before projects names the old artifact id; the import's id map resolves it."""
    id_map = store.store.root / "_import" / "id_map.json"
    id_map.parent.mkdir(parents=True, exist_ok=True)
    id_map.write_text(json.dumps({"art_old": artifact_id}), encoding="utf-8")
    _write_config(run_dir, artifact_id="art_old")

    envelope = _run(run_dir)

    assert envelope["bench_record"] == {
        "status": "recorded", "idea_id": artifact_id, "artifact_id": "art_old", "bench_type": "manual",
    }
    assert len(store.get_bench_history(artifact_id)) == 1


# -- store contract ----------------------------------------------------------


@pytest.fixture()
def backend(tmp_path: Path) -> Any:
    """An empty project store through the SDM interface."""
    return idea_store(tmp_path / "contract")


def _register(backend: Any) -> str:
    return backend.register_artifact(
        Artifact(
            id="", type=ArtifactType.STRATEGY, name="contract", universe="equity_us"
        )
    )


def test_has_bench_result_matches_only_identical_rows(backend: Any) -> None:
    artifact_id = _register(backend)
    stored = BenchResult(
        artifact_id=artifact_id, bench_type="manual", sharpe=0.5, run_dir="/runs/a"
    )
    backend.record_bench(stored)

    assert backend.has_bench_result(stored)
    assert backend.has_bench_result(replace(stored, created_at="2020-01-01"))
    assert not backend.has_bench_result(replace(stored, sharpe=0.6))
    assert backend.has_bench_result(replace(stored, run_dir="/runs/b"))
    assert backend.has_bench_result(replace(stored, bench_type="periodic"))


def test_bench_history_filters_by_type_before_limit(backend: Any) -> None:
    artifact_id = _register(backend)
    backend.record_bench(
        BenchResult(artifact_id=artifact_id, bench_type="periodic", sharpe=1.0)
    )
    backend.record_bench(
        BenchResult(artifact_id=artifact_id, bench_type="manual", sharpe=2.0)
    )

    rows = backend.get_bench_history(
        artifact_id, limit=1, bench_types=DECAY_BENCH_TYPES
    )

    assert [row.sharpe for row in rows] == [1.0]
    assert len(backend.get_bench_history(artifact_id)) == 2


def test_concurrent_copies_are_reserved_once(backend):
    artifact_id = _register(backend)
    stores = [backend] * 8
    def write(index):
        return stores[index].record_bench_once(BenchResult(
            artifact_id=artifact_id, bench_type="periodic", sharpe=0.5,
            test_start="2026-01-01", test_end="2026-09-30", run_dir=f"/runs/{index}",
        ))
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(write, range(8)))
    assert sum(value is not None for value in ids) == 1
    assert len(backend.get_bench_history(artifact_id)) == 1


def test_real_local_perpetual_backtest_records_one_measurement(run_root, store, artifact_id, monkeypatch, tmp_path):
    """Exercise real tool -> subprocess -> crypto engine -> bench persistence."""
    import pandas as pd
    import shutil
    from src.core import runner as core_runner

    fixture_home = tmp_path / "data-home"
    bridge = fixture_home / ".vibe-trading" / "data-bridge"
    bridge.mkdir(parents=True)
    prices = bridge / "prices.csv"
    dates = pd.date_range("2026-01-01", periods=40)
    pd.DataFrame({"date": dates, "open": [100 + i for i in range(40)],
                  "high": [102 + i for i in range(40)], "low": [99 + i for i in range(40)],
                  "close": [101 + i for i in range(40)], "volume": 100000}).to_csv(prices, index=False)
    (bridge / "config.yaml").write_text(json.dumps({"sources": [
        {"symbol": "1000PEPE-USDT-PERP", "type": "csv", "path": str(prices)},
    ]}))
    prepare = core_runner._prepare_sandbox_home
    monkeypatch.setattr(core_runner, "_prepare_sandbox_home", lambda _home: prepare(fixture_home))
    run = _make_run_dir(run_root, "real-engine")
    _write_config(run, idea_id=artifact_id, bench_type="periodic", source="local",
                  codes=["1000PEPE-USDT-PERP"], start_date="2026-01-01", end_date="2026-02-09", initial_cash=10000)
    (run / "code" / "signal_engine.py").write_text(
        'import pandas as pd\nclass SignalEngine:\n'
        '    def __init__(self, **kwargs): pass\n'
        '    def generate(self, data_map):\n'
        '        return {k: pd.Series([1 if i % 10 < 5 else -1 for i in range(len(v))], index=v.index) for k,v in data_map.items()}\n'
    )
    outcome = json.loads(run_backtest(str(run), roots=FileRoots.from_config(get_env_config().api)))
    assert outcome["status"] == "ok", outcome
    assert outcome["bench_record"]["status"] == "recorded", outcome
    assert pd.read_csv(run / "artifacts" / "metrics.csv").iloc[0]["trade_count"] > 0
    copied = run_root / "real-copy"
    shutil.copytree(run, copied)
    repeated = json.loads(run_backtest(str(copied), roots=FileRoots.from_config(get_env_config().api)))
    assert repeated["status"] == "ok", repeated
    assert repeated["bench_record"]["status"] == "skipped", repeated
    assert len(store.get_bench_history(artifact_id)) == 1

    from src.projects import shared
    from src.projects.evidence_refresh import idea_runs
    from src.projects.scheduled import save_briefing, review_checks
    from src.scheduled_research.models import ScheduledResearchJob

    projects = shared.get_store()
    pid = projects.get_idea(artifact_id).project_id
    roots = FileRoots.from_config(get_env_config().api)
    assert len(idea_runs(projects, artifact_id, roots=roots)) == 1
    job = ScheduledResearchJob(id="launch", project_id=pid, prompt="review", schedule="60000")
    note = save_briefing(job, "launch-a", "Review", 1_765_000_000_000)
    filed = projects.latest_revision(note)
    link, = filed.review_links
    assert link["launch_sha256"] == link["idea_definition_sha256"]
    assert review_checks(projects, filed)[link["edge_id"]]["launch_matches"]
    projects.update_idea(artifact_id, source="user", signal_definition="Changed signal")
    assert not idea_runs(projects, artifact_id, roots=roots)
    from src.projects.evidence_refresh import refresh_evidence

    rejected = refresh_evidence(roots=roots, runs=[{"strategy_id": artifact_id, "run_dir": str(run),
                                                     "definition_sha256": "forged"}], scope="strategies")
    assert rejected["rows"] == 0
    assert "changed since launch" in rejected["skipped"][0]["reason"]
    # A duplicate observation must still remember its own launch when
    # explicitly refreshed by directory, without counting toward decay twice.
    copy_check = refresh_evidence(roots=roots, runs=[{"strategy_id": artifact_id, "run_dir": str(copied)}],
                                  scope="strategies")
    assert copy_check["rows"] == 0 and copy_check["skipped"], copy_check
    assert "changed since launch" in copy_check["skipped"][0]["reason"]
    assert not projects.benches(artifact_id, current_definition=True)
    assert len(projects.benches(artifact_id)) == 1
    tool = ProjectTool()
    record, = json.loads(tool.execute(action="get", id=pid))["research"]
    assert record["available"] and record["launch_matches"] is False
    info = json.loads(tool.execute(action="get", id=artifact_id))
    assert info["runs"][0]["launch_matches"] is False
    assert info["bench_history"][0]["launch_matches"] is False
    attached = json.loads(ProjectWriteTool(roots=roots).execute(action="link", id=artifact_id, runs=[{"run_dir": str(copied)}]))
    assert attached["status"] == "ok", attached
    runs = json.loads(tool.execute(action="get", id=artifact_id))["runs"]
    assert len(runs) == 2 and all(row["launch_matches"] is False for row in runs)
    assert not idea_runs(projects, artifact_id, roots=roots)
    assert review_checks(projects, filed)[link["edge_id"]] == {
        "status": "matches", "idea_status": "changed", "launch_matches": False,
    }


@pytest.mark.parametrize("change", ["stage", "thesis"])
def test_bench_checks_launch_definition_inside_project_lock(change, artifact_id, store, run_dir):
    from src.projects import shared

    _write_config(run_dir, idea_id=artifact_id)
    projects = shared.get_store()
    original = projects.record_bench

    def interleave(result, **kwargs):
        projects.update_idea(artifact_id, source="user", **{change: "testing" if change == "stage" else "New idea"})
        return original(result, **kwargs)

    with patch.object(projects, "record_bench", side_effect=interleave):
        result = _run(run_dir)
    assert result["status"] == "ok"
    if change == "stage":
        assert result["bench_record"]["status"] == "recorded"
        assert len(projects.benches(artifact_id)[0].launch_sha256) == 64
    else:
        assert result["bench_record"]["status"] == "failed"
        assert "changed during backtest" in result["bench_record"]["reason"]
        assert not projects.benches(artifact_id)


def test_identical_measurement_is_unique_per_definition(run_root, store, artifact_id):
    from src.projects import shared

    projects = shared.get_store()
    original = projects.get_idea(artifact_id).thesis
    for index, (thesis, expected) in enumerate([
        (original, "recorded"), ("Revised", "recorded"), ("Revised", "skipped"), (original, "skipped"),
    ]):
        projects.update_idea(artifact_id, source="user", thesis=thesis)
        run = _make_run_dir(run_root, f"version-{index}")
        _write_config(run, idea_id=artifact_id, bench_type="periodic")
        assert _run(run)["bench_record"]["status"] == expected
        assert len(projects.benches(artifact_id, current_definition=True)) == 1
        assert _decay_check(artifact_id)["signal"] == "insufficient_data"
    assert len(projects.benches(artifact_id)) == 2


def _pin_card(run_dir):
    from backtest.run_card import _list_artifacts

    card = {"artifacts": _list_artifacts(run_dir)}
    (run_dir / "run_card.json").write_text(json.dumps(card))
    return card


def test_replaced_report_cannot_leave_an_orphan_measurement(run_dir, store, artifact_id):
    _write_config(run_dir, idea_id=artifact_id)
    assert _run(run_dir)["bench_record"]["status"] == "recorded"
    _write_metrics(run_dir, "0.6012,0.0911,-0.2500,0.3644,1388\n")
    assert _run(run_dir)["bench_record"]["status"] == "failed"
    assert [r.sharpe for r in store.get_bench_history(artifact_id)] == [0.7845]


@pytest.mark.parametrize("damage", ["metrics", "config", "code", "unlisted", "symlink", "missing", "link_write"])
def test_invalid_evidence_never_counts_toward_decay(run_dir, store, artifact_id, damage, monkeypatch):
    _write_config(run_dir, idea_id=artifact_id)
    card = _pin_card(run_dir)
    path = run_dir / "run_card.json"
    if damage == "missing":
        path.unlink()
    elif damage == "metrics":
        _write_metrics(run_dir, "9,0.1,-0.2,0.5,123\n")
    elif damage == "config":
        _write_config(run_dir, idea_id=artifact_id, start_date="2025-01-01")
    elif damage == "code":
        (run_dir / "code/signal_engine.py").write_text("# replaced")
    elif damage == "unlisted":
        card["artifacts"] = [a for a in card["artifacts"] if a["path"] != "artifacts/metrics.csv"]
        path.write_text(json.dumps(card))
    elif damage == "symlink":
        path.rename(run_dir / "old.json")
        path.symlink_to("old.json")
    else:
        def offline(*args, **kwargs):
            raise OSError("Cannot write project link")
        monkeypatch.setattr(store.store, "add_edge", offline)
    result = _run(run_dir, emit_card=False)
    assert result["status"] == "ok"
    assert result["bench_record"]["status"] == "failed"
    assert not store.get_bench_history(artifact_id)
    assert not store.store.edges(store.store.get_idea(artifact_id).project_id, kind="run")


@pytest.mark.parametrize("data", [
    _METRICS_HEADER + _METRICS_ROW * 2,
    "sharpe, Sharpe ,trade_count\n1,9,2\n",
    "sharpe,trade_count,TRADE_COUNT\n1,2,0\n",
    "sharpe,trade_count\n1,1.5\n",
])
def test_ambiguous_metrics_do_not_become_benchmarks(run_dir, store, artifact_id, data):
    _write_config(run_dir, idea_id=artifact_id)
    from src.projects.run_artifacts import read_metrics_trade_count

    (run_dir / "artifacts/metrics.csv").write_text(data)
    assert read_metrics_trade_count(run_dir) is None
    assert _run(run_dir)["bench_record"]["status"] != "recorded"
    assert not store.get_bench_history(artifact_id)


def test_rehashed_source_changed_during_run_is_rejected(run_dir, store, artifact_id):
    _write_config(run_dir, idea_id=artifact_id)

    def execute(*args, **kwargs):
        (run_dir / "code/signal_engine.py").write_text("# changed after launch")
        _pin_card(run_dir)
        return _FakeRunResult(True, 0)

    with patch("src.tools.backtest_tool.Runner.execute", side_effect=execute):
        result = json.loads(run_backtest(str(run_dir), roots=FileRoots.from_config(get_env_config().api)))
    assert result["bench_record"]["status"] == "failed"
    assert not store.get_bench_history(artifact_id)
