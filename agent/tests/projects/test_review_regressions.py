"""Failure cases found by the 2026-12-09 review of the project store, one test each."""

from __future__ import annotations

import math
import sqlite3

import pytest

from src.projects import Importer, IdeaArtifacts, LegacySources, ProjectRefused, ProjectStore
from src.projects.files import append_jsonl, read_jsonl
from tests.projects.legacy_writers import LegacyResearchArtifacts as ResearchArtifactStore
from src.projects.sdm_models import Artifact, ArtifactType, BenchResult
from tests.projects.legacy_writers import LegacySdm as SqliteStrategyStore


def test_carriage_returns_survive_a_round_trip(store, project):
    rev, _ = store.save_note(project_id=project.project_id, subject="CRLF", content="a\r\nb\rc", data_as_of="2026-12-01")
    [read] = store.revisions(rev.note_id)
    assert read.content == "a\r\nb\rc" and store.verify_revision(read)
    again, created = store.save_note(note_id=rev.note_id, content="a\r\nb\rc", data_as_of="2026-12-01")
    assert not created and again.revision_number == 1


def test_an_imported_crlf_note_still_verifies(store, tmp_path):
    db = tmp_path / "ra.db"
    old = ResearchArtifactStore(db)
    saved = old.save(subject="CRLF", content="line one\r\nline two", data_as_of="2026-10-01")
    old.close()
    importer = Importer(store, LegacySources(research_artifacts=[db]))
    importer.run()
    [rev] = store.revisions(importer.resolve_legacy_id(saved.revision.artifact_id))
    assert rev.content == "line one\r\nline two" and store.verify_revision(rev)


def test_surrounding_whitespace_is_not_a_new_revision(store, project):
    rev, _ = store.save_note(project_id=project.project_id, subject="S", content="x", data_as_of="2026-12-01")
    again, created = store.save_note(note_id=rev.note_id, content="x\n", data_as_of="2026-12-01")
    assert not created and again.revision_id == rev.revision_id


def test_saving_an_imported_revision_again_returns_it(store, tmp_path):
    db = tmp_path / "ra.db"
    old = ResearchArtifactStore(db)
    first = old.save(subject="S", content="old text", data_as_of="2026-10-01")
    old.save(artifact_id=first.revision.artifact_id, content="old text v2", data_as_of="2026-10-01")
    old.close()
    importer = Importer(store, LegacySources(research_artifacts=[db]))
    importer.run()
    note_id = importer.resolve_legacy_id(first.revision.artifact_id)
    again, created = store.save_note(note_id=note_id, content="old text", data_as_of="2026-10-01",
                                     verification_status="unverified")
    assert not created and again.revision_number == 1


def test_a_torn_line_does_not_swallow_the_next_record(tmp_path):
    path = tmp_path / "links.jsonl"
    append_jsonl(path, {"n": 1})
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"n": 2, "tor')
    append_jsonl(path, {"n": 3})
    assert [row["n"] for row in read_jsonl(path)] == [1, 3]


def test_a_failed_index_write_is_repaired_on_the_next_open(store, project, home, monkeypatch):
    from src.projects import runrefs

    idea = store.create_idea(project.project_id, kind="strategy", title="s", universe="U")
    run = runrefs.to_ref(home / "runs" / "r1").to_dict()

    def locked_db(*_args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(store.index, "put_edge", locked_db)
        _, added = store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=run)
    assert added and (store.root / "index.stale").exists()
    # The next read repairs it in this process...
    assert store.projects_for_run(home / "runs" / "r1") == [project.project_id]
    assert not (store.root / "index.stale").exists()
    # ...and a store opened over a marked index rebuilds before serving.
    (store.root / "index.stale").touch()
    store.index.clear()
    store.close()
    reopened = ProjectStore(store.root)
    assert not (store.root / "index.stale").exists()
    assert [row["idea_id"] for row in reopened.index.search("ideas")] == [idea.idea_id]
    reopened.close()


def test_search_caps_its_page(store, project):
    for n in range(3):
        store.create_idea(project.project_id, kind="hypothesis", title=f"h{n}")
    assert len(store.search("ideas", limit=2)) == 2
    assert len(store.search("ideas", limit=10_000)) == 3
    assert len(store.search("ideas", limit=0)) == 1


def test_the_sdm_adapter_cannot_rewrite_a_user_idea(store, project):
    from dataclasses import replace

    idea = store.create_idea(project.project_id, kind="factor", title="Mine", universe="U", source="user")
    sdm = IdeaArtifacts(store, source="agent")
    with pytest.raises(ProjectRefused):
        sdm.update_artifact(replace(sdm.get_artifact(idea.idea_id), name="AgentRenamed"))
    assert store.get_idea(idea.idea_id).title == "Mine"


def test_an_agent_resaving_a_user_note_unchanged_is_not_refused(store, project):
    rev, _ = store.save_note(project_id=project.project_id, subject="S", content="mine", data_as_of="2026-12-01",
                             source="user")
    again, created = store.save_note(note_id=rev.note_id, content="mine", data_as_of="2026-12-01")
    assert not created and again.revision_id == rev.revision_id
    with pytest.raises(ProjectRefused):
        store.save_note(note_id=rev.note_id, content="changed", data_as_of="2026-12-01")


def test_infinite_and_missing_metrics_import_like_sqlite_kept_them(store, tmp_path):
    db = tmp_path / "sdm.db"
    old = SqliteStrategyStore(db)
    aid = old.register_artifact(Artifact(id="a1", type=ArtifactType.STRATEGY, name="s", universe="U"))
    old.record_bench(BenchResult(artifact_id=aid, sharpe=1.0, calmar=math.inf))
    old.record_bench(BenchResult(artifact_id=aid, sharpe=2.0, calmar=math.nan))
    old.close()
    importer = Importer(store, LegacySources(strategy_store=[db]))
    report = importer.run()
    assert report.errors == [] and report.benches == 2
    benches = {b.sharpe: b.calmar for b in store.benches(importer.resolve_legacy_id("a1"))}
    assert benches == {1.0: math.inf, 2.0: None}


def test_one_bad_hypothesis_does_not_block_the_rest(store, tmp_path):
    from tests.projects.legacy_writers import LegacyHypotheses as HypothesisRegistry

    path = tmp_path / "hypotheses.json"
    registry = HypothesisRegistry(path)
    bad = registry.create(title="Too long", thesis="x" * 9000)
    good = registry.create(title="Fine", thesis="ok")
    importer = Importer(store, LegacySources(hypotheses=[path]))
    report = importer.run()
    assert any(bad.hypothesis_id in error for error in report.errors)
    assert importer.resolve_legacy_id(good.hypothesis_id) is not None


def test_a_run_killed_halfway_does_not_import_twice(store, tmp_path, monkeypatch):
    db = tmp_path / "ra.db"
    old = ResearchArtifactStore(db)
    first = old.save(subject="S1", content="one", data_as_of="2026-10-01")
    old.save(artifact_id=first.revision.artifact_id, content="two", data_as_of="2026-10-01")
    old.save(subject="S2", content="other", data_as_of="2026-10-01")
    old.close()
    calls = {"n": 0}
    original = Importer._write_imported_revision

    def dies_after_one(self, *args, **kwargs):
        if calls["n"] == 1:
            raise KeyboardInterrupt
        calls["n"] += 1
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(Importer, "_write_imported_revision", dies_after_one)
        Importer(store, LegacySources(research_artifacts=[db])).run()
    importer = Importer(store, LegacySources(research_artifacts=[db]))
    importer.run()
    subjects = sorted(note.subject for note in store.list_notes())
    assert subjects == ["S1", "S2"]
    assert [r.revision_number for r in store.revisions(importer.resolve_legacy_id(first.revision.artifact_id))] == [1, 2]


def test_history_recorded_after_an_import_is_picked_up_on_a_rerun(store, tmp_path, home):
    from tests.projects.legacy_writers import LegacyHypotheses as HypothesisRegistry

    hyp_path, sdm_path = tmp_path / "h.json", tmp_path / "sdm.db"
    registry = HypothesisRegistry(hyp_path)
    hyp = registry.create(title="H", thesis="t")
    old = SqliteStrategyStore(sdm_path)
    old.register_artifact(Artifact(id="a1", type=ArtifactType.STRATEGY, name="s", universe="U"))
    old.record_bench(BenchResult(artifact_id="a1", sharpe=1.0))
    sources = LegacySources(hypotheses=[hyp_path], strategy_store=[sdm_path])
    Importer(store, sources).run()
    registry.link_backtest(hyp.hypothesis_id, backtest_run_dir=str(home / "runs" / "late"), metrics={})
    old.record_bench(BenchResult(artifact_id="a1", sharpe=2.0))
    old.close()
    importer = Importer(store, sources)
    report = importer.run()
    assert (report.hypotheses, report.strategies, report.run_edges, report.benches) == (0, 0, 1, 1)
    assert sorted(b.sharpe for b in store.benches(importer.resolve_legacy_id("a1"))) == [1.0, 2.0]


def test_a_lost_id_map_is_rebuilt_from_the_store(store, tmp_path):
    db = tmp_path / "ra.db"
    old = ResearchArtifactStore(db)
    old.save(subject="S", content="one", data_as_of="2026-10-01")
    old.close()
    Importer(store, LegacySources(research_artifacts=[db])).run()
    (store.root / "_import" / "id_map.json").unlink()
    report = Importer(store, LegacySources(research_artifacts=[db])).run()
    assert (report.notes, report.revisions) == (0, 0)
    assert len(store.list_projects()) == 1 and len(store.list_notes()) == 1


def test_an_unknown_project_leaves_no_folder_behind(store):
    with pytest.raises(KeyError):
        store.update_project("prj_000000000000", name="x")
    assert not (store.root / "prj_000000000000").exists()
