"""Hooks that tie runs, goals and scheduled jobs to research projects (#2518, step 5)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

from src.config.accessor import get_env_config
from src.projects import ProjectStore, shared
from src.projects.runrefs import to_ref
from src.projects.session import session_state_project
from src.tools.path_utils import FileRoots


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Runtime root inside tmp_path; files there are readable evidence."""
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_FILE_ROOTS", str(tmp_path))
    (tmp_path / "runs").mkdir()
    shared.reset()
    yield tmp_path
    shared.reset()


@pytest.fixture()
def store(home: Path) -> ProjectStore:
    """The shared project store."""
    return shared.get_store()


def _attach(home: Path, session_id: str, project_id: str) -> None:
    from src.session.thread import ThreadLog

    ThreadLog(home / "sessions" / session_id / "thread.jsonl").append(
        "state", "attach-1", project={"id": project_id, "pinned": True})


def _complete_goal(home: Path, session_id: str):
    from src.goal import AuditRow, EvidenceInput, GoalStatus, GoalStore

    goals = GoalStore(home / "goals.db")
    goal = goals.replace_goal(session_id=session_id, objective="Evaluate NVDA momentum.",
                              criteria=["Check price action"])
    criterion = goals.list_criteria(goal.goal_id)[0]
    artifact = home / "nvda.txt"
    artifact.write_text("NVDA outperformed QQQ.", encoding="utf-8")
    evidence = goals.append_evidence(
        roots=FileRoots.from_config(get_env_config().api), session_id=session_id, goal_id=goal.goal_id,
        expected_goal_id=goal.goal_id,
        evidence=EvidenceInput(criterion_id=criterion.criterion_id, text="NVDA outperformed QQQ.",
                               source_provider="yfinance", data_as_of="2026-05-23", artifact_path=str(artifact),
                               artifact_hash=hashlib.sha256(artifact.read_bytes()).hexdigest()),
    )
    goals.update_status(session_id=session_id, goal_id=goal.goal_id, expected_goal_id=goal.goal_id,
                        status=GoalStatus.COMPLETE, recap="Momentum held over the window.",
                        audit=[AuditRow(criterion_id=criterion.criterion_id, result="satisfied",
                                        evidence_ids=[evidence.evidence_id], notes="checked")])
    return goals, goal


def test_a_goal_completed_in_an_attached_session_leaves_a_note(home, store) -> None:
    project = store.create_project("Momentum", "")
    _attach(home, "sess-1", project.project_id)
    _, goal = _complete_goal(home, "sess-1")
    [note] = store.list_notes(project.project_id)
    assert note.goal_id == goal.goal_id and note.subject == "Goal: Evaluate NVDA momentum."
    assert "Momentum held over the window." in note.content
    assert note.evidence and note.evidence[0]["text"] == "NVDA outperformed QQQ."
    [edge] = store.edges(project.project_id, kind="goal")
    assert (edge.src, edge.dst) == (goal.goal_id, note.note_id)


def test_a_goal_in_an_unattached_session_leaves_nothing(home, store) -> None:
    project = store.create_project("Momentum", "")
    _complete_goal(home, "sess-2")
    assert store.list_notes(project.project_id) == []


def test_deleting_a_session_stales_only_its_goal_edges(home, store) -> None:
    project = store.create_project("P", "")
    _attach(home, "sess-1", project.project_id)
    goals, goal = _complete_goal(home, "sess-1")
    store.add_edge(project.project_id, kind="thesis", src=project.project_id, dst="memory:thesis/AAPL",
                   session_id="sess-1")
    goals.delete_session_goals("sess-1")
    live = store.edges(project.project_id, include_stale=False)
    assert [e.kind for e in live] == ["thesis"], "the session's other links outlive it"
    assert [n.goal_id for n in store.list_notes(project.project_id)] == [goal.goal_id], "the snapshot stays"


def test_a_study_of_a_linked_run_is_linked_to_the_same_idea(home, store) -> None:
    from src.projects.run_links import link_study

    project = store.create_project("P", "")
    idea = store.create_idea(project.project_id, kind="hypothesis", title="h")
    source = home / "runs" / "src"
    source.mkdir()
    store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=to_ref(source).to_dict())
    study = home / "runs" / "study-abc"
    study.mkdir()
    assert link_study(source, study, "abc") == 1
    assert link_study(source, study, "abc") == 0
    dsts = [e.dst for e in store.edges(project.project_id, kind="run", src=idea.idea_id)]
    assert to_ref(study).to_dict() in dsts
    unlinked = home / "runs" / "other"
    unlinked.mkdir()
    assert link_study(unlinked, home / "runs" / "study-x", "x") == 0


def test_a_scheduled_job_saves_each_briefing_as_a_revision(home, store) -> None:
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob

    project = store.create_project("P", "")
    job = ScheduledResearchJob(id="job-1", prompt="p", schedule="3600000", title="Daily momentum",
                               project_id=project.project_id)
    note_id = save_briefing(job, "sess-1", "Momentum held.", 1_765_000_000_000)
    job.project_note_id = note_id
    assert save_briefing(job, "sess-2", "Momentum broke.", 1_765_086_400_000) == note_id
    revision = store.latest_revision(note_id)
    assert revision.revision_number == 2 and revision.subject == "Scheduled: Daily momentum"
    assert save_briefing(job, "sess-3", "  ", 1_765_086_400_000) is None


def test_a_job_round_trips_its_project_target_and_rejects_a_bad_one() -> None:
    from src.scheduled_research.models import ScheduledResearchJob

    job = ScheduledResearchJob(id="j", prompt="p", schedule="3600000", project_id="prj_000000000001",
                               project_note_id="note_000000000001")
    assert ScheduledResearchJob.from_dict(job.to_dict()).project_id == "prj_000000000001"
    old = job.to_dict()
    del old["project_id"], old["project_note_id"]
    assert ScheduledResearchJob.from_dict(old).project_id is None
    with pytest.raises(ValueError, match="prj_"):
        ScheduledResearchJob.from_dict({**job.to_dict(), "project_id": "../etc"})


def test_dispatch_attaches_the_job_session_pinned(home, store, monkeypatch) -> None:
    from src.api import scheduled_routes
    from src.product.tool_policy import ToolPolicy
    from src.scheduled_research.models import ScheduledResearchJob
    from src.session.events import EventBus
    from src.session.service import SessionService
    from src.session.store import SessionStore

    service = SessionService(SessionStore(base_dir=home / "sessions"), EventBus(), runs_dir=home / "runs",
                             policy=ToolPolicy.from_config(get_env_config()))
    sent: list[str] = []

    async def send_message(session_id: str, content: str) -> dict:
        sent.append(session_id)
        return {}

    monkeypatch.setattr(service, "send_message", send_message)
    monkeypatch.setitem(sys.modules, "api_server", types.SimpleNamespace(_get_session_service=lambda: service))
    project = store.create_project("P", "")
    job = ScheduledResearchJob(id="job-1", prompt="p", schedule="3600000", project_id=project.project_id)
    session_id = asyncio.run(scheduled_routes._dispatch_scheduled_research_job(job))
    assert sent == [session_id]
    assert session_state_project(session_id, home / "sessions") == {
        "id": project.project_id, "pinned": True, "summary_digest": None, "summary_turn": None}
    assert service.get_session(session_id).config["attach_policy"] == "explicit"

    gone = ScheduledResearchJob(id="job-2", prompt="p", schedule="3600000", project_id="prj_ffffffffffff")
    session_id = asyncio.run(scheduled_routes._dispatch_scheduled_research_job(gone))
    assert sent[-1] == session_id, "a missing project never stops the run"
    assert session_state_project(session_id, home / "sessions") is None


def test_a_swarm_run_records_its_session(tmp_path: Path) -> None:
    from src.run_store.models import SwarmRun

    run = SwarmRun(id="r", preset_name="p", created_at="2026-12-09T00:00:00Z")
    assert run.session_id is None
    run.session_id = "sess-1"
    assert json.loads(run.model_dump_json())["session_id"] == "sess-1"


def test_swarm_workers_never_get_project_write() -> None:
    from src.product.tool_policy import ToolPolicy
    from src.tools import build_swarm_registry

    registry = build_swarm_registry(["project", "project_write"], policy=ToolPolicy.from_config(get_env_config()))
    assert "project" in registry.tool_names and "project_write" not in registry.tool_names


def test_the_api_rejects_an_unknown_attach_policy() -> None:
    from fastapi import HTTPException

    from src.api.session_actions import _validated_session_config

    assert asyncio.run(_validated_session_config({"attach_policy": "auto"})) == {"attach_policy": "auto"}
    with pytest.raises(HTTPException):
        asyncio.run(_validated_session_config({"attach_policy": "always"}))


def test_the_cli_repl_creates_auto_sessions(home, monkeypatch) -> None:
    import importlib

    from src.session.store import SessionStore

    cli_main = importlib.import_module("cli.main")

    store = SessionStore(base_dir=home / "sessions")
    monkeypatch.setattr(cli_main, "_session_store", lambda: store)
    session_id = cli_main._new_session("hello")
    assert store.get_session(session_id).config["attach_policy"] == "auto"
