"""One-time import of the old research stores.

Each fixture is written by the old store classes themselves, so the importer
is tested against the real on-disk shapes, not a re-typed copy of them.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tests.projects.legacy_writers import LegacyHypotheses as HypothesisRegistry
from src.projects import Importer, LegacySources, evidence_db_path
from tests.projects.legacy_writers import LegacyResearchArtifacts as ResearchArtifactStore
from src.projects.evidence_store import EvidenceStore
from src.projects.evidence_models import EvidenceRow
from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
    ModelTier,
    ValidationStatus,
)
from tests.projects.legacy_writers import LegacySdm as SqliteStrategyStore


def _digest(paths: list[Path]) -> dict[str, str]:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix != ".lock" and "index.db" not in p.name and p.parent.name != "_import"
    }


@pytest.fixture()
def legacy(home: Path, tmp_path: Path):
    """Write one of everything with the old stores and return their paths."""
    old = tmp_path / "old"
    old.mkdir()
    runs = home / "runs"

    hyp_path = old / "hypotheses.json"
    registry = HypothesisRegistry(hyp_path)
    hyp = registry.create(title="Momentum persists", thesis="Winners keep winning.", universe="CSI300",
                          signal_definition="rank(ret_252_21)", data_sources=["akshare"])
    registry.link_backtest(hyp.hypothesis_id, backtest_run_dir=str(runs / "hyp-run"),
                           metrics={"sharpe": 1.3}, validation={"walk_forward": {"n_windows": 5}}, notes="first")
    registry.update(hyp.hypothesis_id, status="testing")

    sdm_path = old / "strategy_store.db"
    sdm = SqliteStrategyStore(sdm_path)
    parent = sdm.register_artifact(Artifact(
        id="art_parent", type=ArtifactType.STRATEGY, name="momentum", universe="CSI300",
        signal_definition="close > sma(20)", status=ArtifactStatus.ACTIVE, hypothesis_id=hyp.hypothesis_id,
        run_dir=str(runs / "parent"), developer="Ada", approver="Bob", model_tier=ModelTier.TIER_2_SIGNIFICANT,
        intended_use="research", limitations="daily bars", validation_status=ValidationStatus.UNVALIDATED,
    ))
    sdm.set_columns(parent, validation_status=ValidationStatus.APPROVED.value)
    sdm.record_bench(BenchResult(artifact_id=parent, sharpe=1.4, train_start="2020-01-01", run_dir=str(runs / "bench-1")))
    sdm.record_bench(BenchResult(artifact_id=parent, sharpe=1.1, run_dir="/somewhere/else/bench-2"))
    sdm.record_decay_snapshot(DecaySnapshot(artifact_id=parent, decay_signal=DecaySignal.WARNING, consecutive_warnings=1))
    orphan = sdm.register_artifact(Artifact(id="art_orphan", type=ArtifactType.FACTOR, name="lowvol", universe="CSI300",
                                            status=ArtifactStatus.MONITORING))
    child = sdm.register_artifact(
        Artifact(id="art_child", type=ArtifactType.STRATEGY, name="momentum-hk", universe="HSI", derived_from=parent),
        adaptation_binding={"run_dir": str(runs / "adaptation-x"), "config_sha256": "abc"},
    )
    sdm.close()

    evidence_path = old / "strategy_discovery.db"
    EvidenceStore(evidence_path).upsert_rows([
        EvidenceRow(strategy_id=f"sdm:{parent}", regime="bull_market", trades_in_regime=20, evidence_stage="backtest",
                    provenance=str(runs / "bench-1"), date_ranges=("2023-01 to 2025-12",), evidence_quality="adequate"),
        EvidenceRow(strategy_id="alpha_zoo:alpha101_001", regime="bear_market", trades_in_regime=12,
                    evidence_stage="backtest", provenance=str(runs / "zoo")),
    ])

    ra_path = old / "sessions.db"
    ra = ResearchArtifactStore(ra_path)
    saved = ra.save(subject="NVDA review", universe="NVDA", content="Margins held.", data_as_of="2026-10-20",
                    evidence=[{"artifact_path": str(runs / "hyp-run" / "metrics.csv"), "note": "metrics"}],
                    hypothesis_id=hyp.hypothesis_id, session_id="s-old")
    ra.save(artifact_id=saved.revision.artifact_id, content="Margins held again.", data_as_of="2026-10-27")
    ra.close()

    return {
        "sources": LegacySources(hypotheses=[hyp_path], strategy_store=[sdm_path],
                                 research_artifacts=[ra_path], evidence=[evidence_path]),
        "files": [hyp_path, sdm_path, evidence_path, ra_path],
        "hyp": hyp.hypothesis_id, "parent": parent, "orphan": orphan, "child": child,
        "artifact": saved.revision.artifact_id, "runs": runs,
    }


def test_everything_lands_once_in_the_imported_project(store, legacy):
    before = _digest(legacy["files"])
    report = Importer(store, legacy["sources"]).run()
    assert report.errors == []
    assert (report.hypotheses, report.strategies, report.notes, report.revisions) == (1, 3, 1, 2)
    assert (report.benches, report.decay_snapshots, report.evidence_rows) == (2, 1, 2)
    [project] = store.list_projects()
    assert project.name == "Imported"
    assert len(store.list_ideas()) == 4
    assert _digest(legacy["files"]) == before, "the old stores must stay untouched"


def test_hypotheses_keep_their_stage_and_run_cards(store, legacy):
    importer = Importer(store, legacy["sources"])
    importer.run()
    idea = store.get_idea(importer.resolve_legacy_id(legacy["hyp"]))
    assert (idea.kind, idea.stage, idea.title, idea.universe) == ("hypothesis", "testing", "Momentum persists", "CSI300")
    assert idea.data_sources == ("akshare",) and idea.legacy_ids == (legacy["hyp"],)
    [edge] = store.edges(idea.project_id, kind="run", src=idea.idea_id)
    assert edge.dst == {"root": "runs", "path": "hyp-run"}
    assert edge.attrs["metrics"] == {"sharpe": 1.3}
    assert edge.attrs["validation"] == {"walk_forward": {"n_windows": 5}}


def test_sdm_records_keep_governance_history_and_bindings(store, legacy):
    importer = Importer(store, legacy["sources"])
    report = importer.run()
    parent = store.get_idea(importer.resolve_legacy_id(legacy["parent"]))
    assert importer.resolve_legacy_id(f"sdm:{legacy['parent']}") == parent.idea_id
    assert (parent.lifecycle, parent.validation_status, parent.model_tier) == ("active", "approved", "tier_2_significant")
    assert (parent.developer, parent.approver, parent.limitations) == ("Ada", "Bob", "daily bars")
    assert parent.run_ref == {"root": "runs", "path": "parent"}
    benches = store.benches(parent.idea_id)
    assert sorted(b.sharpe for b in benches) == [1.1, 1.4]
    assert "/somewhere/else/bench-2" in report.unrooted_paths
    assert [s.decay_signal for s in store.decay_history(parent.idea_id)] == [DecaySignal.WARNING]
    # A monitoring record with no bench history must not be judged on nothing.
    assert store.get_idea(importer.resolve_legacy_id(legacy["orphan"])).lifecycle == "benching"
    assert report.moved_to_benching == [legacy["orphan"]]
    child = store.get_idea(importer.resolve_legacy_id(legacy["child"]))
    [edge] = store.edges(child.project_id, kind="derived_from", src=child.idea_id)
    assert edge.dst == parent.idea_id
    assert edge.attrs["contract"]["run_ref"] == {"root": "runs", "path": "adaptation-x"}
    hyp_edge = store.edges(parent.project_id, kind="idea", src=parent.idea_id)[0]
    assert hyp_edge.dst == importer.resolve_legacy_id(legacy["hyp"])


def test_evidence_rows_are_rekeyed_to_the_idea(store, legacy):
    importer = Importer(store, legacy["sources"])
    importer.run()
    ids = EvidenceStore(evidence_db_path(store)).strategy_ids()
    assert sorted(ids) == sorted([importer.resolve_legacy_id(legacy["parent"]), "alpha_zoo:alpha101_001"])


def test_research_artifacts_keep_numbers_and_hashes(store, legacy):
    importer = Importer(store, legacy["sources"])
    importer.run()
    note_id = importer.resolve_legacy_id(legacy["artifact"])
    revisions = store.revisions(note_id)
    assert [r.revision_number for r in revisions] == [1, 2]
    assert all(store.verify_revision(r) for r in revisions)
    first = revisions[0]
    assert first.idea_id == importer.resolve_legacy_id(legacy["hyp"])
    assert first.legacy_provenance["artifact_id"] == legacy["artifact"]
    # The evidence path is normalized only in an edge; the hash inputs keep it verbatim.
    assert first.legacy_provenance["inputs"]["evidence"][0]["artifact_path"] == str(legacy["runs"] / "hyp-run" / "metrics.csv")
    path_edges = store.edges(first.project_id, kind="evidence_path", src=note_id)
    assert {e.dst["path"] for e in path_edges} == {"hyp-run/metrics.csv"}
    assert store.edges(first.project_id, kind="idea", src=note_id)[0].dst == first.idea_id


def test_a_revision_written_after_import_appends_to_the_series(store, legacy):
    importer = Importer(store, legacy["sources"])
    importer.run()
    note_id = importer.resolve_legacy_id(legacy["artifact"])
    same, created = store.save_note(note_id=note_id, content="Margins held again.", data_as_of="2026-10-27")
    assert not created and same.revision_number == 2
    third, created = store.save_note(note_id=note_id, content="Margins slipped.", data_as_of="2026-11-03")
    assert created and third.revision_number == 3 and store.verify_revision(third)


def test_reimporting_changes_nothing(store, legacy):
    Importer(store, legacy["sources"]).run()
    before = _tree(store.root)
    again = Importer(store, legacy["sources"]).run()
    assert (again.hypotheses, again.strategies, again.revisions, again.notes) == (0, 0, 0, 0)
    assert _tree(store.root) == before


def test_copied_databases_with_diverging_histories_are_reported_not_merged(store, home, tmp_path):
    """Revision 1 shared by three databases, a different revision 2 in two copies."""
    default_db = tmp_path / "default" / "sessions.db"
    goal_db = tmp_path / "goal" / "goal.db"
    artifact_db = tmp_path / "artifact" / "artifacts.db"
    base = ResearchArtifactStore(default_db)
    first = base.save(subject="Copied", content="Revision one.", data_as_of="2026-10-01", run_id="run-1")
    base.close()
    for target in (goal_db, artifact_db):
        target.parent.mkdir(parents=True)
        shutil.copy(default_db, target)
    for target, conclusion in ((goal_db, "Goal copy conclusion."), (artifact_db, "Artifact copy conclusion.")):
        copy = ResearchArtifactStore(target)
        second = copy.save(artifact_id=first.revision.artifact_id, content=conclusion, data_as_of="2026-10-02",
                           run_id=f"run-{target.parent.name}")
        assert second.revision.revision_number == 2
        copy.close()
    files = [default_db, goal_db, artifact_db]
    before = _digest(files)

    importer = Importer(store, LegacySources(research_artifacts=files))
    report = importer.run()

    note_id = importer.resolve_legacy_id(first.revision.artifact_id)
    assert [r.revision_number for r in store.revisions(note_id)] == [1]
    assert store.revisions(note_id)[0].legacy_provenance["sources"] == sorted(str(p) for p in files)
    [conflict] = report.conflicts
    assert (conflict["artifact_id"], conflict["revision_number"], conflict["imported_through"]) == (
        first.revision.artifact_id, 2, 1)
    named = sorted(source for variant in conflict["variants"] for source in variant["sources"])
    assert named == sorted([str(goal_db), str(artifact_db)])
    assert len({v["identity_hash"] for v in conflict["variants"]}) == 2
    assert _digest(files) == before
    # The conflict stays reported and nothing moves on a re-run.
    again = Importer(store, LegacySources(research_artifacts=files)).run()
    assert again.revisions == 0 and len(again.conflicts) == 1


def test_one_bad_record_does_not_stop_the_rest(store, legacy, tmp_path):
    second_sdm = tmp_path / "second.db"
    other = SqliteStrategyStore(second_sdm)
    other.register_artifact(Artifact(id="art_dupe", type=ArtifactType.STRATEGY, name="momentum", universe="CSI300"))
    other.register_artifact(Artifact(id="art_fine", type=ArtifactType.STRATEGY, name="carry", universe="CSI300"))
    other.close()
    sources = legacy["sources"]
    sources.strategy_store.append(second_sdm)
    importer = Importer(store, sources)
    report = importer.run()
    assert any("art_dupe" in error for error in report.errors)
    assert importer.resolve_legacy_id("art_fine") is not None
    assert report.revisions == 2


def test_missing_sources_are_skipped(store, tmp_path):
    report = Importer(store, LegacySources(hypotheses=[tmp_path / "none.json"],
                                           research_artifacts=[tmp_path / "none.db"])).run()
    assert report.errors == [] and report.sources_read == []
    assert json.loads((store.root / "_import" / "report.json").read_text())["hypotheses"] == 0
    assert store.list_ideas() == []


def test_discovered_sources_cover_every_override(home, monkeypatch, tmp_path):
    from src.config.accessor import reset_env_config
    from src.projects import discover_sources

    for name in ("HYPOTHESES_PATH", "STRATEGY_STORE_DB_PATH", "STRATEGY_DISCOVERY_DB_PATH",
                 "RESEARCH_ARTIFACT_DB_PATH", "GOAL_DB_PATH"):
        monkeypatch.setenv(f"VIBE_TRADING_{name}", str(tmp_path / name.lower()))
    reset_env_config()
    try:
        sources = discover_sources()
    finally:
        for name in ("HYPOTHESES_PATH", "STRATEGY_STORE_DB_PATH", "STRATEGY_DISCOVERY_DB_PATH",
                     "RESEARCH_ARTIFACT_DB_PATH", "GOAL_DB_PATH"):
            monkeypatch.delenv(f"VIBE_TRADING_{name}")
        reset_env_config()
    assert tmp_path / "hypotheses_path" in sources.hypotheses
    assert Path.home() / ".vibe-trading" / "hypotheses.json" in sources.hypotheses
    assert tmp_path / "strategy_store_db_path" in sources.strategy_store
    assert {home / "sessions.db", tmp_path / "goal_db_path", tmp_path / "research_artifact_db_path"} <= set(
        p.resolve() if p.exists() else p for p in sources.research_artifacts)
    assert tmp_path / "strategy_discovery_db_path" in sources.evidence


def test_evidence_refreshed_after_import_is_not_overwritten(store, legacy):
    from dataclasses import replace

    importer = Importer(store, legacy["sources"])
    importer.run()
    target = EvidenceStore(evidence_db_path(store))
    idea_id = importer.resolve_legacy_id(legacy["parent"])
    [row] = target.get_rows(strategy_id=idea_id)
    target.upsert_rows([replace(row, trades_in_regime=99)])
    Importer(store, legacy["sources"]).run()
    assert target.get_rows(strategy_id=idea_id)[0].trades_in_regime == 99


def _point_sources_at(monkeypatch: pytest.MonkeyPatch, sources: LegacySources) -> None:
    import src.projects.importer as importer

    monkeypatch.setattr(importer, "discover_sources", lambda: sources)


def test_the_first_open_of_a_root_imports_once(home, legacy, monkeypatch) -> None:
    from src.projects import shared

    _point_sources_at(monkeypatch, legacy["sources"])
    shared.reset()
    store = shared.get_store()
    imported = [p for p in store.list_projects() if p.name == "Imported"]
    assert len(imported) == 1
    assert {i.legacy_ids[0] for i in store.list_ideas() if i.legacy_ids} >= {legacy["hyp"], legacy["parent"]}
    before = _tree(store.root)
    shared.reset()
    shared.get_store()
    assert _tree(store.root) == before, "a later start re-imports nothing"


def test_a_fresh_install_gets_no_empty_import_project(home, tmp_path, monkeypatch) -> None:
    import sqlite3

    from src.projects import shared

    sessions_db = tmp_path / "sessions.db"
    sqlite3.connect(sessions_db).execute("CREATE TABLE sessions (id TEXT)").connection.commit()
    _point_sources_at(monkeypatch, LegacySources(research_artifacts=[sessions_db],
                                                 hypotheses=[tmp_path / "missing.json"]))
    shared.reset()
    store = shared.get_store()
    assert store.list_projects() == []
    assert (store.root / "_import" / "report.json").exists()


def test_an_import_failure_does_not_block_the_store(home, monkeypatch) -> None:
    import src.projects.importer as importer
    from src.projects import shared

    def boom(self):
        raise RuntimeError("disk")

    monkeypatch.setattr(importer.Importer, "run", boom)
    shared.reset()
    store = shared.get_store()
    assert store.list_projects() == []
    assert not (store.root / "_import" / "report.json").exists(), "retried on the next start"
