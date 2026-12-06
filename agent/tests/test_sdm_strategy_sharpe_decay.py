"""Strategy decay is judged against the strategy's own Sharpe baseline (#2471)."""

import json
from types import SimpleNamespace

import pytest

from src.strategy_store.decay import DecayEvaluator
from src.strategy_store.metrics import compute_decay_metrics, decay_inputs
from src.strategy_store.models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySignal,
)
from src.strategy_store.sqlite_store import SqliteStrategyStore
from src.strategy_store.store import InMemoryStrategyStore
from src.tools.sdm_decay_scan_tool import SdmDecayScanTool
from src.tools.sdm_status_tool import SdmStatusTool


def _metrics(chronological_sharpes):
    rows = [SimpleNamespace(ic_mean=None, sharpe=s) for s in reversed(chronological_sharpes)]
    return compute_decay_metrics(rows)


def _scan(sharpes, scans=3):
    evaluator = DecayEvaluator()
    status, prior = ArtifactStatus.ACTIVE, []
    for _ in range(scans):
        signal, new = evaluator.evaluate_and_transition(
            status, prior_signals=prior, **decay_inputs(_metrics(sharpes))
        )
        prior.append(signal)
        status = new or status
    return prior[-1], status


def test_a_steady_sharpe_below_one_stays_healthy_and_active():
    assert _metrics([0.8] * 10)["sharpe_ratio"] == 1.0
    assert _scan([0.8] * 10) == (DecaySignal.HEALTHY, ArtifactStatus.ACTIVE)


def test_a_large_drop_that_stays_above_one_is_decay():
    assert _metrics([3.0] * 5 + [1.1] * 5)["sharpe_ratio"] == pytest.approx(0.3667, abs=1e-4)
    assert _scan([3.0] * 5 + [1.1] * 5) == (DecaySignal.DECAYED, ArtifactStatus.MONITORING)


@pytest.mark.parametrize("n", [3, 5, 9])
def test_overlapping_windows_fall_back_to_absolute_sharpe(n):
    metrics = _metrics([0.8] * n)
    assert metrics["sharpe_ratio"] is None
    assert decay_inputs(metrics)["sharpe"] == 0.8
    assert DecayEvaluator().evaluate_decay(**decay_inputs(metrics)) == DecaySignal.WARNING


def test_a_strategy_that_always_lost_money_stays_critical():
    metrics = _metrics([-0.5] * 10)
    assert metrics["sharpe_ratio"] is None  # a negative baseline is never divided
    assert DecayEvaluator().evaluate_decay(**decay_inputs(metrics)) == DecaySignal.CRITICAL


def test_a_positive_baseline_turning_negative_is_critical():
    inputs = decay_inputs(_metrics([1.0] * 5 + [-0.2] * 5))
    assert inputs["sharpe"] is None
    assert DecayEvaluator().evaluate_decay(**inputs) == DecaySignal.CRITICAL


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
@pytest.mark.parametrize(
    ("sharpes", "signal"),
    [([0.8] * 10, "healthy"), ([3.0] * 5 + [1.1] * 5, "decayed")],
)
def test_both_tools_judge_the_same_relative_signal(tmp_path, monkeypatch, backend, sharpes, signal):
    store = (
        InMemoryStrategyStore()
        if backend == "memory"
        else SqliteStrategyStore(db_path=tmp_path / "sdm.db")
    )
    monkeypatch.setattr("src.tools.sdm_decay_scan_tool._get_store", lambda: store)
    monkeypatch.setattr("src.tools.sdm_status_tool._get_store", lambda: store)
    artifact_id = store.register_artifact(
        Artifact(
            id="",
            name="relative-sharpe",
            type=ArtifactType.STRATEGY,
            universe="test",
            status=ArtifactStatus.ACTIVE,
        )
    )
    for day, sharpe in enumerate(sharpes, start=1):
        store.record_bench(
            BenchResult(
                artifact_id=artifact_id,
                bench_type="initial" if day == 1 else "periodic",
                sharpe=sharpe,
                created_at=f"2026-01-{day:02d}T00:00:00",
            )
        )

    status = json.loads(SdmStatusTool().execute(action="decay_check", artifact_id=artifact_id))
    scan = json.loads(SdmDecayScanTool().execute(dry_run=True))

    assert status["signal"] == signal
    assert scan["summary"][signal] == 1
