"""Non-finite bench observations must not drive idea lifecycle transitions."""

import json
import math

import pytest

from src.projects.decay_metrics import compute_decay_metrics
from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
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


@pytest.mark.parametrize("field", ["ic_mean", "sharpe"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -math.inf])
def test_nonfinite_observations_do_not_satisfy_minimum_history(field, invalid):
    history = [BenchResult(**{field: value}) for value in [0.1, invalid, 0.2]]

    assert all(value is None for value in compute_decay_metrics(history).values())


@pytest.mark.parametrize("field", ["ic_mean", "sharpe"])
def test_nonfinite_observations_match_missing_observations(field):
    values = [0.01, math.nan, 0.04, math.inf, 0.02, -math.inf, 0.03]
    history = [BenchResult(**{field: value}) for value in values]
    missing = [
        BenchResult(**{field: value if math.isfinite(value) else None})
        for value in values
    ]

    assert compute_decay_metrics(history) == compute_decay_metrics(missing)


def test_missing_ic_does_not_discard_finite_sharpe():
    metrics = compute_decay_metrics(
        [BenchResult(ic_mean=math.nan, sharpe=0.0) for _ in range(3)]
    )

    assert metrics["ic_positive_ratio"] is None
    assert metrics["rolling_sharpe"] == 0.0


def test_ic_ratio_is_none_for_a_negative_baseline():
    """Dividing two negative IC means gives a positive ratio, so a rolling
    IC that got MUCH more negative than an already-negative baseline (real
    decay) would otherwise produce a large positive ic_ratio that reads as
    healthy improvement instead of decay."""
    history_newest_first = [BenchResult(ic_mean=v) for v in [-0.05] * 5 + [-0.001] * 5]

    metrics = compute_decay_metrics(history_newest_first)

    assert metrics["baseline_ic_mean"] == pytest.approx(-0.001)
    assert metrics["rolling_ic_mean"] == pytest.approx(-0.05)
    assert metrics["ic_ratio"] is None


def test_ic_ratio_still_computed_for_a_positive_baseline():
    history_newest_first = [BenchResult(ic_mean=v) for v in [0.02] * 5 + [0.04] * 5]

    metrics = compute_decay_metrics(history_newest_first)

    assert metrics["ic_ratio"] == pytest.approx(0.5)


@pytest.mark.parametrize("n", range(3, 10))
def test_ic_ratio_is_none_when_baseline_and_rolling_windows_overlap(n):
    """With fewer than 10 entries, the oldest-5 and newest-5 windows share
    observations. At 3-5 entries they are identical; at 6-9 the overlap
    dilutes the measured change. A
    strategy whose IC just collapsed from 0.08 to 0.001 must not come back
    reading as unchanged."""
    history_newest_first = [BenchResult(ic_mean=0.001)] + [
        BenchResult(ic_mean=0.08) for _ in range(n - 1)
    ]

    metrics = compute_decay_metrics(history_newest_first)

    assert metrics["ic_ratio"] is None


def test_ic_ratio_computed_once_windows_stop_overlapping():
    history_newest_first = [BenchResult(ic_mean=v) for v in [0.001] + [0.08] * 9]

    metrics = compute_decay_metrics(history_newest_first)

    assert metrics["ic_ratio"] is not None


@pytest.mark.parametrize("field", ["ic_mean", "sharpe"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -math.inf])
def test_tools_report_insufficient_data_without_changing_monitoring_state(
    tmp_path, field, invalid
):
    store = idea_store(tmp_path / "projects")
    artifact_id = store.register_artifact(
        Artifact(
            id="",
            name="nonfinite-bench",
            type=ArtifactType.STRATEGY if field == "sharpe" else ArtifactType.FACTOR,
            universe="test",
            status=ArtifactStatus.MONITORING,
        )
    )
    for _ in range(3):
        store.record_bench(BenchResult(artifact_id=artifact_id, **{field: invalid}))

    status = _check(store, artifact_id)
    scan = _scan_tool(store)

    assert status["status"] == scan["status"] == "ok"
    assert status["signal"] == "insufficient_data"
    assert scan["summary"]["insufficient_data"] == 1
    assert scan["transitions_applied"] == 0
    assert store.get_artifact(artifact_id).status == ArtifactStatus.MONITORING
    assert list(store.get_decay_history(artifact_id)) == []
