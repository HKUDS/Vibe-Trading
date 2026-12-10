"""SDM's store interface over strategy and factor ideas.

The decay evaluator, adaptation and bench recording talk to the store through
``StrategyStoreProtocol``; these tests pin that the project store answers it
the way the SDM SQLite store did.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.projects.ideas_fixture import SdmView
from src.projects.decay import DecayEvaluator
from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
    ValidationStatus,
)


def _artifact(**overrides) -> Artifact:
    fields = dict(
        id="", type=ArtifactType.STRATEGY, name="momentum", universe="CSI300",
        signal_definition="close > sma(20)", entry_rules="buy next open", exit_rules="sell next open",
        developer="Ada", owner="Bob", theme=("momentum",), columns_required=("close",),
    )
    fields.update(overrides)
    return Artifact(**fields)


@pytest.fixture()
def sdm(store):
    return SdmView(store, session_id="s1")


def test_register_needs_a_project_and_round_trips(sdm, project):
    with pytest.raises(ValueError, match="inside a project"):
        sdm.register_artifact(_artifact())
    idea_id = sdm.register_artifact(_artifact(), project_id=project.project_id)
    got = sdm.get_artifact(idea_id)
    assert (got.name, got.universe, got.type, got.status) == ("momentum", "CSI300", ArtifactType.STRATEGY, ArtifactStatus.CREATED)
    assert got.theme == ("momentum",) and got.developer == "Ada"
    with pytest.raises(ValueError, match="already exists"):
        sdm.register_artifact(_artifact(), project_id=project.project_id)


def test_hypotheses_and_unknown_ids_are_not_artifacts(sdm, store, project):
    hyp = store.create_idea(project.project_id, kind="hypothesis", title="h")
    assert sdm.get_artifact(hyp.idea_id) is None
    assert sdm.get_artifact("art_123") is None
    assert sdm.update_status("idea_000000000000", ArtifactStatus.ACTIVE) is None


def test_an_adapted_child_lands_in_its_parents_project_with_its_binding(sdm, store, project, home, tmp_path, monkeypatch):
    parent = sdm.register_artifact(_artifact(), project_id=project.project_id)
    run_dir = home / "runs" / "adaptation-abc"
    binding = {"run_dir": str(run_dir), "config_sha256": "f00"}
    child = sdm.register_artifact(_artifact(name="momentum-hk", universe="HSI", derived_from=parent),
                                  adaptation_binding=binding)
    assert store.get_idea(child).project_id == project.project_id
    assert sdm.get_adaptation_binding(child) == binding
    stored = store.edges(project.project_id, kind="derived_from")[0]
    assert stored.attrs["contract"]["run_ref"] == {"root": "runs", "path": "adaptation-abc"}
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "moved"))
    assert sdm.get_adaptation_binding(child)["run_dir"] == str((tmp_path / "moved" / "runs" / "adaptation-abc").resolve())
    with pytest.raises(ValueError, match="needs the parent"):
        sdm.register_artifact(_artifact(name="x"), adaptation_binding=binding, project_id=project.project_id)


def test_list_update_status_and_update_artifact(sdm, project):
    a = sdm.register_artifact(_artifact(), project_id=project.project_id)
    b = sdm.register_artifact(_artifact(name="lowvol", type=ArtifactType.FACTOR), project_id=project.project_id)
    assert [x.id for x in sdm.list_artifacts()] == [b, a]
    assert [x.id for x in sdm.list_artifacts(type=ArtifactType.FACTOR)] == [b]
    assert len(sdm.list_artifacts(limit=1)) == 1
    disabled = sdm.update_status(a, ArtifactStatus.DISABLED, reason="broken")
    assert disabled.disabled_reason == "broken"
    assert sdm.update_status(a, ArtifactStatus.ACTIVE).disabled_at is None
    updated = sdm.update_artifact(replace(sdm.get_artifact(a), limitations="daily bars only"))
    assert updated.limitations == "daily bars only"
    with pytest.raises(ValueError, match="VALIDATED first"):
        sdm.update_artifact(replace(updated, validation_status=ValidationStatus.APPROVED))
    assert sdm.update_artifact(replace(updated, id="idea_000000000000")) is None


def test_bench_once_and_history(sdm, project, home):
    a = sdm.register_artifact(_artifact(), project_id=project.project_id)
    bench = BenchResult(artifact_id=a, sharpe=1.1, run_dir=str(home / "runs" / "r1"))
    assert sdm.record_bench_once(bench) == 1
    assert sdm.record_bench_once(replace(bench, run_dir=str(home / "runs" / "copy"))) is None
    assert sdm.has_bench_result(bench)
    assert [b.run_dir for b in sdm.get_bench_history(a)] == [str((home / "runs" / "r1").resolve())]


def test_the_decay_evaluator_moves_an_idea_through_its_states(sdm, project):
    a = sdm.register_artifact(_artifact(status=ArtifactStatus.ACTIVE), project_id=project.project_id)
    evaluator = DecayEvaluator()
    for _ in range(3):
        status = sdm.get_artifact(a).status
        prior = [s.decay_signal for s in reversed(sdm.get_decay_history(a)) if s.decay_signal]
        signal = evaluator.evaluate_decay(sharpe=0.6)
        new_status = evaluator.should_transition(status, prior + [signal])
        sdm.record_decay_snapshot(DecaySnapshot(artifact_id=a, decay_signal=signal))
        if new_status is not None:
            sdm.update_status(a, new_status)
    assert signal is DecaySignal.WARNING
    assert sdm.get_artifact(a).status is ArtifactStatus.MONITORING
