"""Decay validation gate for #2518: lifecycle moves over a scan history.

The scan's thresholds are counted over the recorded snapshot history, so
these tests drive a scripted signal per scan and check where each idea lands.
A scan through ``project_write`` in a scheduled job's pinned session (the
path a scheduled decay job takes) must reach the same states as a direct one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pytest

from src.config.accessor import get_env_config
from src.projects import ProjectStore
from src.projects import decay_scan
from src.projects.sdm_models import BenchResult, DecaySignal
from src.projects.session import SessionProject, bind, unbind
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectWriteTool

H, W, D, C = DecaySignal.HEALTHY, DecaySignal.WARNING, DecaySignal.DECAYED, DecaySignal.CRITICAL


def _seed(root: Path) -> tuple[ProjectStore, str, dict[str, str]]:
    """One project with a strategy idea in each lifecycle, each with enough benches."""
    store = ProjectStore(root)
    project = store.create_project("decay", "Does momentum decay?")
    ids: dict[str, str] = {}
    for lifecycle in ("active", "recovering", "created", "benching", "decayed", "disabled"):
        idea = store.create_idea(project.project_id, kind="strategy", title=f"s-{lifecycle}",
                                 universe="CSI300", signal_definition="close > sma(20)")
        target = "active" if lifecycle == "recovering" else lifecycle
        path = {"created": [], "benching": ["benching"], "active": ["benching", "active"],
                "decayed": ["benching", "active", "monitoring", "decayed"],
                "disabled": ["benching", "disabled"]}[target]
        for step in path:
            store.set_lifecycle(idea.idea_id, step, reason="fixture")
        for day in range(1, 5):
            store.record_bench(BenchResult(artifact_id=idea.idea_id, bench_type="initial" if day == 1 else "periodic",
                                           sharpe=1.5, created_at=f"2026-01-0{day}T00:00:00"))
        ids[lifecycle] = idea.idea_id
    return store, project.project_id, ids


@pytest.fixture()
def script(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, list[DecaySignal]]]:
    """Per-idea queue of signals the next scans will read."""
    queues: dict[str, list[DecaySignal]] = {}
    current: list[str] = []
    real_benches = ProjectStore.benches

    def benches(self, idea_id, **kwargs):
        current[:] = [idea_id]
        return real_benches(self, idea_id, **kwargs)

    monkeypatch.setattr(ProjectStore, "benches", benches)
    monkeypatch.setattr(decay_scan.DecayEvaluator, "evaluate_decay",
                        lambda self, **_: queues[current[0]].pop(0))
    yield queues


def _lifecycles(store: ProjectStore, ids: dict[str, str]) -> dict[str, str]:
    return {name: store.get_idea(idea_id).lifecycle for name, idea_id in ids.items()}


def test_thresholds_hold_over_a_history(tmp_path, script) -> None:
    store, _, ids = _seed(tmp_path / "p")
    script[ids["active"]] = [W, W, W, D, D]
    script[ids["recovering"]] = [W, C, W, H, H]
    seen = []
    for _ in range(5):
        decay_scan.scan(store)
        seen.append((store.get_idea(ids["active"]).lifecycle, store.get_idea(ids["recovering"]).lifecycle))
    assert seen == [
        ("active", "active"),
        ("active", "active"),
        ("monitoring", "monitoring"),   # three non-healthy readings
        ("monitoring", "active"),       # one healthy reading recovers
        ("decayed", "active"),          # two decayed-or-worse readings while monitoring
    ]
    assert script[ids["active"]] == [] and len(store.decay_history(ids["active"])) == 5


def test_the_scan_covers_only_active_and_monitoring(tmp_path, script) -> None:
    store, _, ids = _seed(tmp_path / "p")
    script[ids["active"]] = [W]
    script[ids["recovering"]] = [W]
    result = decay_scan.scan(store)
    assert result["summary"]["total_scanned"] == 2
    for name in ("created", "benching", "decayed", "disabled"):
        assert store.decay_history(ids[name]) == [], name


def test_a_dry_run_changes_nothing(tmp_path, script) -> None:
    store, _, ids = _seed(tmp_path / "p")
    script[ids["active"]] = [W, W, W]
    script[ids["recovering"]] = [W, W, W]
    before = _lifecycles(store, ids)
    for _ in range(3):
        decay_scan.scan(store, dry_run=True)
    assert _lifecycles(store, ids) == before
    assert all(store.decay_history(i) == [] for i in ids.values())


def test_a_scheduled_job_scan_reaches_the_same_states(tmp_path, script) -> None:
    direct, _, direct_ids = _seed(tmp_path / "direct")
    via_job, project_id, job_ids = _seed(tmp_path / "job")
    plan = {"active": [W, W, W, D, D], "recovering": [W, C, W, H, W]}
    for name, signals in plan.items():
        script[direct_ids[name]] = list(signals)
        script[job_ids[name]] = list(signals)
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=via_job)
    token = bind(SessionProject("sched-1", "turn-1", policy="explicit",
                                state={"id": project_id, "pinned": True}))
    try:
        for _ in range(5):
            decay_scan.scan(direct)
            reply = json.loads(tool.execute(action="scan"))
            assert reply["status"] == "ok", reply
    finally:
        unbind(token)
    assert list(_lifecycles(direct, direct_ids).values()) == list(_lifecycles(via_job, job_ids).values())
    for name in plan:
        assert ([s.decay_signal for s in direct.decay_history(direct_ids[name])]
                == [s.decay_signal for s in via_job.decay_history(job_ids[name])])
