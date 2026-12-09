"""Strategy decay is judged against the strategy's own Sharpe baseline (#2471)."""

import json
from types import SimpleNamespace

import pytest

from src.projects.decay import DecayEvaluator
from src.projects.decay_metrics import compute_decay_metrics, decay_inputs
from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySignal,
)
from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectTool, ProjectWriteTool
from tests.projects.ideas_fixture import idea_store


def _check(store, idea_id):
    return json.loads(ProjectTool(store=store.store).execute(action="decay_check", id=idea_id))


def _scan_tool(store, **kwargs):
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store.store)
    return json.loads(tool.execute(action="scan", **kwargs))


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


@pytest.mark.parametrize(
    ("sharpes", "signal"),
    [([0.8] * 10, "healthy"), ([3.0] * 5 + [1.1] * 5, "decayed")],
)
def test_both_tools_judge_the_same_relative_signal(tmp_path, sharpes, signal):
    store = idea_store(tmp_path / "projects")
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

    status = _check(store, artifact_id)
    scan = _scan_tool(store, dry_run=True)

    assert status["signal"] == signal
    assert scan["summary"][signal] == 1
