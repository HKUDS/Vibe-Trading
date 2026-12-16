"""Projects, ideas, benches, decay, edges, run references and the index."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.projects import ProjectRefused, ProjectStore, RunRef
from src.projects import runrefs
from src.projects.sdm_models import BenchCategory, BenchResult, DecaySignal, DecaySnapshot


def _strategy(store, project, **values):
    payload = {"kind": "strategy", "title": "Momentum 12-1", "universe": "CSI300"}
    payload.update(values)
    return store.create_idea(project.project_id, **payload)


# -- ids and paths -----------------------------------------------------------------


@pytest.mark.parametrize("bad", ["../prj_000000000000", "prj_ZZZ", "prj_000000000000/..", "", "idea_000000000000"])
def test_a_crafted_project_id_never_reaches_a_path(store, bad):
    with pytest.raises(ValueError):
        store.project_dir(bad)


def test_ideas_are_found_by_global_id(store, project):
    idea = _strategy(store, project)
    assert store.find_idea_path(idea.idea_id) == store.project_dir(project.project_id) / "ideas" / f"{idea.idea_id}.md"
    assert store.get_idea(idea.idea_id) == idea
    with pytest.raises(ValueError):
        store.get_idea("../../etc/passwd")


# -- projects -----------------------------------------------------------------------


def test_project_names_keep_any_script(store):
    project = store.create_project("Ａ股 低波动", "低波动是否在熊市更稳？")
    assert store.get_project(project.project_id).name == "Ａ股 低波动"
    assert project.project_id.startswith("prj_")


def test_project_limits_and_owner(store):
    with pytest.raises(ValueError, match="needs a name"):
        store.create_project("  ")
    with pytest.raises(ProjectRefused, match="limit"):
        store.create_project("x" * 121)
    mine = store.create_project("Mine", source="user")
    with pytest.raises(ProjectRefused, match="written by the user"):
        store.update_project(mine.project_id, name="Renamed")
    assert store.update_project(mine.project_id, status="archived", source="user").status == "archived"


# -- ideas --------------------------------------------------------------------------


def test_hypotheses_have_a_stage_and_strategies_a_lifecycle(store, project):
    hyp = store.create_idea(project.project_id, kind="hypothesis", title="Momentum persists", thesis="Winners keep winning.")
    strat = _strategy(store, project)
    assert (hyp.stage, hyp.lifecycle) == ("exploring", None)
    assert (strat.stage, strat.lifecycle) == ("exploring", "created")
    assert store.get_idea(hyp.idea_id).thesis == "Winners keep winning."
    with pytest.raises(ValueError, match="stage, not a lifecycle"):
        store.set_lifecycle(hyp.idea_id, "active")
    with pytest.raises(ValueError, match="stage must be"):
        store.update_idea(hyp.idea_id, stage="done")


def test_sdm_name_and_universe_stay_unique_across_projects(store, project):
    _strategy(store, project)
    other = store.create_project("Other")
    with pytest.raises(ValueError, match="already exists in universe"):
        _strategy(store, other)
    assert _strategy(store, other, universe="SP500").universe == "SP500"
    # Hypotheses never take part in the SDM name rule.
    store.create_idea(project.project_id, kind="hypothesis", title="Momentum 12-1", universe="CSI300")


def test_kind_and_lifecycle_cannot_be_changed_through_update(store, project):
    idea = _strategy(store, project)
    for field in ("kind", "lifecycle", "project_id", "created_at"):
        with pytest.raises(ValueError, match="cannot be changed"):
            store.update_idea(idea.idea_id, **{field: "x"})


def test_validation_status_cannot_skip_validated(store, project):
    with pytest.raises(ValueError, match="VALIDATED first"):
        _strategy(store, project, validation_status="approved")
    idea = _strategy(store, project)
    with pytest.raises(ValueError, match="VALIDATED first"):
        store.update_idea(idea.idea_id, validation_status="approved")
    store.update_idea(idea.idea_id, validation_status="validated")
    assert store.update_idea(idea.idea_id, validation_status="approved").validation_status == "approved"


def test_disable_sets_and_enable_clears_the_disabled_fields(store, project):
    idea = _strategy(store, project)
    disabled = store.set_lifecycle(idea.idea_id, "disabled", reason="regime broke")
    assert disabled.disabled_at and disabled.disabled_reason == "regime broke"
    again = store.set_lifecycle(idea.idea_id, "disabled")
    assert again.disabled_reason == "regime broke"
    enabled = store.set_lifecycle(idea.idea_id, "active")
    assert enabled.disabled_at is None and enabled.disabled_reason is None


def test_user_written_ideas_are_not_changed_by_the_agent(store, project):
    idea = _strategy(store, project, source="user")
    with pytest.raises(ProjectRefused):
        store.update_idea(idea.idea_id, thesis="rewritten")
    with pytest.raises(ProjectRefused):
        store.set_lifecycle(idea.idea_id, "disabled", reason="agent")
    assert store.update_idea(idea.idea_id, thesis="mine", source="user").thesis == "mine"


def test_secrets_in_ideas_are_refused(store, project):
    with pytest.raises(ProjectRefused, match="identity number"):
        store.create_idea(project.project_id, kind="hypothesis", title="x", thesis="passport no. E12345678")


def test_list_ideas_filters(store, project):
    a = _strategy(store, project)
    b = store.create_idea(project.project_id, kind="factor", title="Low vol", universe="CSI300")
    store.set_lifecycle(b.idea_id, "active")
    assert [i.idea_id for i in store.list_ideas(kind="factor")] == [b.idea_id]
    assert [i.idea_id for i in store.list_ideas(lifecycle="created")] == [a.idea_id]
    assert len(store.list_ideas(project_id=project.project_id, universe="CSI300")) == 2


# -- benches and decay -------------------------------------------------------------------


def test_a_copied_run_is_never_a_second_reading(store, project, home):
    idea = _strategy(store, project)
    bench = BenchResult(artifact_id=idea.idea_id, bench_type="initial", sharpe=1.2, annual_return=0.1,
                        train_start="2020-01-01", test_end="2024-12-31", run_dir=str(home / "runs" / "a"))
    assert store.record_bench(bench, once=True) == 1
    copy = BenchResult(**{**bench.__dict__, "run_dir": str(home / "runs" / "copy"), "bench_type": "periodic",
                          "category": BenchCategory.ALIVE})
    assert store.record_bench(copy, once=True) is None
    changed = BenchResult(**{**bench.__dict__, "sharpe": 1.3})
    assert store.record_bench(changed, once=True) == 2
    assert store.has_bench_result(copy)


def test_bench_history_is_newest_first_filtered_and_root_relative(store, project, home):
    idea = _strategy(store, project)
    for n, kind in enumerate(["initial", "manual", "periodic"], start=1):
        store.record_bench(BenchResult(artifact_id=idea.idea_id, bench_type=kind, sharpe=float(n),
                                       run_dir=str(home / "runs" / f"r{n}"), created_at=f"2026-0{n}-01"))
    history = store.benches(idea.idea_id)
    assert [b.sharpe for b in history] == [3.0, 2.0, 1.0]
    assert [b.bench_type for b in store.benches(idea.idea_id, bench_types=["initial", "periodic"], limit=1)] == ["periodic"]
    assert store.benches(idea.idea_id, bench_types=[]) == []
    rows = (store.project_dir(project.project_id) / "ideas" / f"{idea.idea_id}.benches.jsonl").read_text()
    assert '"root": "runs"' in rows and str(home) not in rows
    with pytest.raises(ValueError, match="bench_type"):
        store.record_bench(BenchResult(artifact_id=idea.idea_id, bench_type="weekly"))


def test_hypotheses_take_no_benches(store, project):
    hyp = store.create_idea(project.project_id, kind="hypothesis", title="h")
    with pytest.raises(ValueError, match="strategies and factors"):
        store.record_bench(BenchResult(artifact_id=hyp.idea_id))


def test_decay_history_is_newest_first(store, project):
    idea = _strategy(store, project)
    for n in range(3):
        store.record_decay(DecaySnapshot(artifact_id=idea.idea_id, decay_signal=DecaySignal.WARNING,
                                         consecutive_warnings=n, created_at=f"2026-0{n + 1}-01"))
    assert [s.consecutive_warnings for s in store.decay_history(idea.idea_id, limit=2)] == [2, 1]


# -- edges --------------------------------------------------------------------------


def test_edges_deduplicate_and_go_stale_with_their_goal(store, project, home):
    idea = _strategy(store, project)
    run = runrefs.to_ref(home / "runs" / "r1").to_dict()
    edge, added = store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=run, session_id="s1",
                                 attrs={"metrics": {"sharpe": 1}})
    again, added_again = store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=run)
    assert added and not added_again and again.edge_id == edge.edge_id
    assert store.projects_for_run(home / "runs" / "r1") == [project.project_id]
    assert store.mark_goals_stale(["goal_x"]) == 0
    goal_edge, _ = store.add_edge(project.project_id, kind="goal", src="goal_x", dst=idea.idea_id, session_id="s1")
    assert store.mark_goals_stale(["goal_x"]) == 1
    assert [e.edge_id for e in store.edges(project.project_id, include_stale=False)] == [edge.edge_id]
    assert store.projects_for_run(home / "runs" / "r1") == [project.project_id]
    with pytest.raises(ValueError, match="edge kind"):
        store.add_edge(project.project_id, kind="likes", src=idea.idea_id, dst="x")


# -- run references -------------------------------------------------------------------


def test_run_refs_name_the_deepest_root_and_survive_a_moved_home(home, tmp_path, monkeypatch):
    run = home / "runs" / "2026" / "bt"
    run.mkdir(parents=True)
    ref = runrefs.to_ref(run)
    assert ref == RunRef("runs", "2026/bt")
    assert runrefs.to_ref(home / "swarm" / "runs" / "s1").root == "swarm"
    moved = tmp_path / "moved-home"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(moved))
    assert runrefs.resolve(ref) == (moved / "runs" / "2026" / "bt").resolve()


def test_unknown_roots_are_kept_absolute_and_flagged(home, tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere" / "run"
    ref = runrefs.to_ref(outside)
    assert ref.root == "abs" and ref.unrooted and ref.path == str(outside.resolve())
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "elsewhere"))
    from src.config.accessor import reset_env_config

    reset_env_config()
    try:
        assert not runrefs.to_ref(outside).unrooted
    finally:
        monkeypatch.delenv("VIBE_TRADING_ALLOWED_RUN_ROOTS")
        reset_env_config()


def test_a_relative_path_cannot_escape_its_root(home):
    with pytest.raises(ValueError, match="escapes"):
        runrefs.resolve(RunRef("runs", "../../etc"))
    with pytest.raises(ValueError, match="unknown run root"):
        runrefs.resolve(RunRef("nowhere", "x"))


# -- index --------------------------------------------------------------------------------


def test_a_deleted_index_rebuilds_itself_to_the_same_answers(store, project, home):
    idea = _strategy(store, project)
    store.save_note(project_id=project.project_id, subject="Gross margin", content="Margins held.", data_as_of="2026-10-01")
    store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=runrefs.to_ref(home / "runs" / "r9").to_dict())
    before = (store.index.search("ideas"), store.index.search("notes"), store.index.search("projects"),
              store.projects_for_run(home / "runs" / "r9"))
    store.close()
    (store.root / "index.db").unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(store.root / "index.db") + suffix).unlink(missing_ok=True)
    fresh = ProjectStore(store.root)
    assert fresh.rebuild_index() == {"projects": 1, "ideas": 1, "notes": 1, "edges": 1}
    after = (fresh.index.search("ideas"), fresh.index.search("notes"), fresh.index.search("projects"),
             fresh.projects_for_run(home / "runs" / "r9"))
    assert after == before
    fresh.close()


def test_paper_pin_applies_across_ideas_and_upgrades_only_the_explicit_link(store, project):
    pid = project.project_id
    idea = _strategy(store, project)
    legacy = dict(account_id="account", binding_id="binding", version="a" * 64, run_id="source")
    pinned = dict(legacy, report_sha256="b" * 64, attachment_sha256="c" * 64)

    def link(src, attrs):
        return store.add_edge(pid, kind="paper", src=src, dst="binding", attrs=attrs)

    first, _ = link(pid, legacy)
    upgraded, added = link(pid, pinned)
    assert not added and first.edge_id == upgraded.edge_id and upgraded.attrs == pinned
    for field in ("attachment_sha256", "report_sha256", "version"):
        with pytest.raises(ValueError, match="changed"):
            link(idea.idea_id, {**pinned, field: "d" * 64})
    assert store.edges(pid, kind="paper") == [upgraded]
    second, added = link(idea.idea_id, pinned)
    assert added and second.edge_id != first.edge_id
