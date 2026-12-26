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
    job = ScheduledResearchJob(id="job-1", prompt="Compare\n two closes", schedule="3600000", project_id=project.project_id)
    session_id = asyncio.run(scheduled_routes._dispatch_scheduled_research_job(job))
    assert sent == [session_id]
    assert service.get_session(session_id).title == "Compare two closes"
    assert session_state_project(session_id, home / "sessions") == {
        "id": project.project_id, "pinned": True, "summary_digest": None, "summary_turn": None}
    assert service.get_session(session_id).config["attach_policy"] == "explicit"

    gone = ScheduledResearchJob(id="job-2", prompt="p", schedule="3600000", project_id="prj_ffffffffffff")
    session_id = asyncio.run(scheduled_routes._dispatch_scheduled_research_job(gone))
    assert gone.project_attachment_failed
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


def test_recovery_links_only_projects_with_the_original_source(home, store, monkeypatch):
    from src.projects.lifecycle import research_records
    from src.research_lab import service, studies

    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(home / "runs"))
    source = home / "runs" / "costs"
    source.mkdir()
    card = source / "run_card.json"
    card.write_text('{"metrics":{"sharpe":1}}')
    current, stale = [store.create_project(name, "").project_id for name in ("Current", "Stale")]
    for pid, digest in ((current, hashlib.sha256(card.read_bytes()).hexdigest()), (stale, "0" * 64)):
        store.add_edge(pid, kind="run", src=pid, dst=to_ref(source).to_dict(), attrs={"report_sha256": digest})
    job = service.create_job("cost_sensitivity", {"run_dir": source.name, "scenarios": [{"name": "base"}]})
    write = service._write

    def interrupt(path, payload):
        if path.name == "study.json" and payload["status"] == "completed":
            raise SystemExit
        write(path, payload)

    with monkeypatch.context() as worker:
        worker.setattr(studies, "cost_sensitivity", lambda *args: {"kind": "cost_sensitivity"})
        worker.setattr(service, "_write", interrupt)
        with pytest.raises(SystemExit):
            service.execute_job(job["id"])
    monkeypatch.setattr(service, "pid_is_running", lambda pid: False)
    for _ in range(2):
        assert service.get_job(job["id"])["status"] == "completed"
    assert len(store.edges(stale)) == 1
    records = research_records(store.edges(current))
    assert sorted(r["kind"] for r in records if r["available"]) == ["run", "study"]
    card.write_text("{}")
    assert not any(r["available"] for r in research_records(store.edges(current)))


@pytest.mark.parametrize("destination", ["same", "other", "detach", "late_attach"])
def test_firing_never_files_a_result_in_a_different_project(home, store, destination):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    a, b = [store.create_project(name, "").project_id for name in ("A", "B")]
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="test", prompt="review", schedule="60000", next_run_at=0,
                                     project_id=None if destination == "late_attach" else a))

    async def dispatch(job):
        return "session-a"

    done = False

    def reader(session):
        return ("completed", "Experiment A") if done else None

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: 1000,
                                          enabled=False, briefing_reader=reader)

    asyncio.run(worker().tick(now_ms=1000))
    job = jobs.get("test")
    assert job.execution_result == "queued" and job.delivery.session_id == "session-a"
    assert job.delivery.project_id == job.project_id
    job.project_id = {"same": a, "other": b, "detach": None, "late_attach": b}[destination]
    assert jobs.update_current(job)
    done = True
    asyncio.run(worker().sweep_deliveries())
    assert not store.list_notes(b)
    assert len(store.list_notes(a)) == int(destination == "same")
    assert jobs.get("test").last_verdict.session_id == "session-a"


@pytest.mark.parametrize("have_sender", [True, False])
def test_local_project_briefing_survives_channel_failure_and_retries(home, store, have_sender):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    project = store.create_project("P", "")
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="test", prompt="review", schedule="60000", next_run_at=0,
                                     project_id=project.project_id, delivery_channel="email",
                                     delivery_target="unused@example.test"))

    async def dispatch(job):
        return "session-a"

    async def offline(*args, **kwargs):
        raise RuntimeError("offline")

    worker = ScheduledResearchExecutor(jobs, dispatch, now_fn=lambda: 1000, enabled=False,
                                       briefing_reader=lambda _: ("completed", "Review text"), channel_sender=offline if have_sender else None)
    asyncio.run(worker.tick(now_ms=1000))
    job = jobs.get("test")
    assert job.delivery.attempts == int(have_sender) and job.project_note_id
    assert store.latest_revision(job.project_note_id).content == "Review text"
    asyncio.run(worker.sweep_deliveries())
    assert len(store.revisions(job.project_note_id)) == 1


def test_a_new_scheduled_revision_does_not_reuse_old_citations(home, store):
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob

    project = store.create_project("P", "")
    revision, _ = store.save_note(project_id=project.project_id, subject="Earlier", content="Earlier claim.",
                                 data_as_of="2025-10-01", run_id="old", evidence=[{"run_id": "old"}], verification_status="verified")
    job = ScheduledResearchJob(id="review", prompt="review", schedule="60000", project_id=project.project_id,
                               project_note_id=revision.note_id)
    assert save_briefing(job, "session-new", "Changed claim.", 1_765_000_000_000) == revision.note_id
    old, new = store.revisions(revision.note_id)
    assert old.evidence and not new.evidence and new.verification_status == "unverified"
    assert old.run_id == "old" and new.run_id is None


def test_filed_links_survive_retries_changes_and_restart(home, store):
    from dataclasses import replace
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob

    pid = store.create_project("Study", "").project_id
    job = ScheduledResearchJob(id="job", prompt="review", schedule="60000", project_id=pid)
    study = "b" * 32
    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "study-" + study},
                   attrs={"study_id": study, "report_sha256": "a" * 64,
                          "input_hashes": {"source_card_sha256": "c" * 64}})
    first = save_briefing(job, "one", "Same", 1_765_000_000_000)
    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "next"},
                   attrs={"report_sha256": "d" * 64})
    assert save_briefing(job, "one", "Same", 1_765_000_000_000) == first
    job.project_note_id = first
    assert save_briefing(job, "two", "Same", 1_765_000_001_000) == first
    shared.reset()
    store = shared.get_store()
    old, new = store.revisions(first)
    assert len(old.review_links) == 1 and len(new.review_links) == 2
    assert old.review_links[0]["source_card_sha256"] == "c" * 64
    assert store.verify_revision(old) and store.verify_revision(new)
    assert not store.verify_revision(replace(old, review_links=new.review_links))
    diff = store.compare_revisions(first, old.revision_id, new.revision_id)
    assert diff["metadata"]["review_links"] == {"from": old.review_links, "to": new.review_links}
    exported = json.loads(store.export_note(first).content)["revisions"]
    assert exported[0]["review_links"] == old.review_links
    assert exported[1]["review_links"] == new.review_links
    assert all(row["evidence_missing"] for row in exported)


@pytest.mark.parametrize("channel", [False, True])
@pytest.mark.parametrize("after_write, lost", [(False, False), (True, False), (True, True)])
def test_project_filing_retry_survives_restart_without_dispatch_or_send(home, store, monkeypatch, channel, after_write, lost):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Review", "").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="test", prompt="check", schedule="60000", next_run_at=0, project_id=pid,
                                     delivery_channel="email" if channel else None,
                                     delivery_target="unused@example.test" if channel else None))
    calls = []
    now = 1000

    async def dispatch(job):
        calls.append("dispatch")
        return "original"

    async def sender(*args):
        calls.append("send")

    reply = ("completed", "  Original text\n")

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: now, enabled=False,
                                         briefing_reader=lambda sid: reply if sid == "original" else None,
                                         channel_sender=sender, retry_base_delay_ms=75000, retry_max_delay_ms=150000)

    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "original-report"},
                   attrs={"report_sha256": "a" * 64})
    original = store.save_note

    def fail(**kwargs):
        if after_write:
            original(**kwargs)
        raise OSError("test write failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "save_note", fail)
        asyncio.run(worker().tick())
    job = jobs.get("test")
    assert job.execution_result == "completed" and job.last_verdict.session_id == "original"
    assert job.run_history[0]["project_filing"] == "pending"
    assert not job.project_note_id and "Original text" not in json.dumps(job.run_history)
    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "later-report"},
                   attrs={"report_sha256": "b" * 64})
    assert "original-report" not in json.dumps(job.to_dict())
    if lost:
        prior, = store.list_notes(pid)
        store.save_note(note_id=prior.note_id, content="Later edit", data_as_of="1970-01-02")
        reply = ("completed", "Different reply") if channel else None
    now = 61001
    asyncio.run(worker().tick())
    assert not jobs.get("test").project_note_id
    now = 76000
    shared.reset()
    asyncio.run(worker().tick())
    asyncio.run(worker().sweep_deliveries())
    job = jobs.get("test")
    assert job.run_history[0]["project_filing"] == "filed"
    assert calls == (["dispatch", "send"] if channel else ["dispatch"])
    assert len(store.list_notes(pid)) == 1
    revisions = store.revisions(job.project_note_id)
    assert len(revisions) == (2 if lost else 1)
    revision = revisions[0]
    assert job.run_history[0]["project_revision"] == revision.filed_reference
    assert revision.session_id == "original" and revision.content == "Original text"
    assert [link["run_id"] for link in revision.review_links] == ["original-report"]
    assert job.last_verdict.previous is None


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("channel", [False, True])
def test_project_filing_recovers_paused_completion_or_stops_at_limit(home, store, changed, channel):
    from src.scheduled_research.executor import ScheduledResearchExecutor, is_due
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.service import public_job
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Review", "").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="review", prompt="check", schedule="60000", next_run_at=0, project_id=pid,
                                     delivery_channel="email" if channel else None,
                                     delivery_target="unused@example.test" if channel else None))
    sent = []

    async def capture(_channel, _target, text):
        sent.append(text)

    async def dispatch(job):
        return "first"

    result = None
    now = 1000

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: now,
                                         enabled=False, briefing_reader=lambda sid: result,
                                         channel_sender=capture, max_consecutive_failures=2, retry_base_delay_ms=10)

    asyncio.run(worker().tick())
    job = jobs.get("review")
    job.paused = True
    assert jobs.update_current(job)
    result = ("completed", "First reply")
    asyncio.run(worker().sweep_deliveries())
    job = jobs.get("review")
    assert not store.list_notes(pid)
    assert job.execution_result == "completed"
    assert public_job(job)["run_history"][0]["project_filing"] == "pending"
    assert "briefing_sha256" not in json.dumps(public_job(job))
    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "after-pause"},
                   attrs={"report_sha256": "c" * 64})
    now = 120000
    if changed:
        result = ("completed", "A later private message")
    job.paused = False
    assert jobs.update_current(job)
    assert not is_due(job, now)
    asyncio.run(worker().tick())
    now += 10
    asyncio.run(worker().sweep_deliveries())
    job = jobs.get("review")
    entry = job.run_history[0]
    assert sent == (["First reply"] if channel and not changed else [])
    assert is_due(job, now) and "filing_retry_at" not in entry
    if changed:
        assert entry["project_filing"] == "failed" and entry["filing_attempts"] == 2
        assert not job.last_verdict and not store.list_notes(pid)
    else:
        assert entry["project_filing"] == "filed" and entry["filing_attempts"] == 1
        assert store.latest_revision(job.project_note_id).content == "First reply"
        assert store.latest_revision(job.project_note_id).review_links == []


def test_each_firing_keeps_its_verified_revision_across_pause_restart_and_retarget(home, store):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.service import public_job
    from src.scheduled_research.store import ScheduledResearchJobStore
    from src.tools.project_tool import ProjectTool

    pid = store.create_project("Weekly", "").project_id
    other = store.create_project("Other", "").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="weekly", prompt="check", schedule="60000",
                                    next_run_at=86_399_000, project_id=pid))
    queue = iter(["first", "second", "third"])
    now = 86_399_000
    replies = {}

    async def dispatch(job):
        return next(queue)

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: now,
                                         enabled=False, briefing_reader=replies.get)

    asyncio.run(worker().tick())
    job = jobs.get("weekly")
    job.paused = True
    assert jobs.update_current(job)
    replies["first"] = ("completed", "First observation")
    asyncio.run(worker().sweep_deliveries())
    pending = jobs.get("weekly")
    assert pending.run_history[0]["briefing_observed_at"] == now
    assert "project_revision" not in pending.run_history[0]
    now += 90_000
    pending.paused = False
    assert jobs.update_current(pending)
    shared.reset()
    asyncio.run(worker().tick())
    replies["second"] = ("completed", "Second observation")
    asyncio.run(worker().tick())
    job = jobs.get("weekly")
    note_id = job.project_note_id
    job.project_id = other
    job.project_note_id = None
    assert jobs.update_current(job)
    now += 61_000
    replies["third"] = ("completed", "Third observation")
    asyncio.run(worker().tick())
    shared.reset()
    history = public_job(jobs.get("weekly"))["run_history"]
    assert [r["filed_project_id"] for r in history] == [other, pid, pid]
    assert [r["project_revision"].split("@")[0] for r in history[1:]] == [note_id + "_r2", note_id + "_r1"]
    for entry in history:
        note = json.loads(ProjectTool().execute(action="get", id=entry["project_revision"]))["note"]
        assert note["session_id"] == entry["session_id"]
        assert note["project_id"] == entry["filed_project_id"]
        assert note["content"] == replies[note["session_id"]][1]
        assert note["data_as_of"] == ("1970-01-01" if note["session_id"] == "first" else "1970-01-02")
    assert json.loads(ProjectTool().execute(action="get", id=note_id))["note"]["session_id"] == "second"


def test_auto_link_rechecks_the_parent_files_and_completed_report(home, store):
    from src.projects.run_links import link_study
    from src.research_lab.provenance import study_inputs

    project = store.create_project("P", "")
    idea = store.create_idea(project.project_id, kind="hypothesis", title="h")
    source = home / "runs" / "original"
    source.mkdir()
    store.add_edge(project.project_id, kind="run", src=idea.idea_id, dst=to_ref(source).to_dict())
    code = source / "strategy.py"
    code.write_bytes(b"pass")
    (source / "run_card.json").write_text(json.dumps({"artifacts": [
        {"path": code.name, "sha256": hashlib.sha256(code.read_bytes()).hexdigest()},
    ]}))
    study = home / "runs" / "study-example"
    study.mkdir()
    report = study / "report.json"
    report.write_bytes(b"{}")
    state = {"request": {"run_dir": source.name}, "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()}
    state["input_hashes"] = study_inputs(state, source)
    for path in (code, report):
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError):
            link_study(source, study, "example", state=state)
        assert len(store.edges(project.project_id, kind="run", src=idea.idea_id)) == 1
        path.write_bytes(original)
    assert link_study(source, study, "example", state=state) == 1


def test_project_review_requires_visible_confirmed_target_and_respects_session_pin(home, store, monkeypatch):
    from src.projects import session
    from src.scheduled_research import proposals
    from src.scheduled_research.store import ScheduledResearchJobStore
    from src.tools.scheduled_research_tool import ScheduledResearchTool

    jobs = ScheduledResearchJobStore()
    monkeypatch.setattr(proposals, "default_store", lambda: jobs)
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    a, b = [store.create_project(name, "").project_id for name in ("A", "B")]
    draft = dict(title="Review", source={"kind": "prompt", "prompt": "Compare Paper closes"},
                 schedule={"expression": "60000"}, delivery={"mode": "in_app"}, end_at=None, project_id=a)
    tool = ScheduledResearchTool()
    context = session.SessionProject("owner", "turn", state={"id": a, "pinned": True})
    token = session.bind(context)
    try:
        with pytest.raises(ValueError, match="pinned"):
            tool.execute(action="propose_create", draft={**draft, "project_id": b})
        proposal = json.loads(tool.execute(action="propose_create", draft=draft))
    finally:
        session.unbind(token)
    assert proposal["job"]["project_id"] == a and "target_digest" not in proposal
    assert not jobs.load()
    folder = store.project_dir(a)
    moved = folder.with_name("moved")
    folder.rename(moved)
    with pytest.raises(proposals.ProposalError, match="unavailable"):
        proposals.commit_proposal(proposal["proposal_id"])
    assert not jobs.load()
    moved.rename(folder)
    committed = proposals.commit_proposal(proposal["proposal_id"])
    job = jobs.get(committed["committed_job_id"])
    assert job.project_id == a and not job.project_note_id and not job.delivery_channel
    control = proposals.propose_control(job.id, "pause")
    job.last_run_at = 100
    job.run_history = [dict(at=100, result="completed")]
    assert jobs.update_current(job)
    proposals.commit_proposal(control["proposal_id"])
    assert jobs.get(job.id).paused and jobs.get(job.id).run_history == job.run_history


def test_missing_project_recorded_per_firing_does_not_suppress_verdict(home, store):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.service import public_job
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Later available", "").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="review", prompt="check", schedule="60000", next_run_at=0, project_id=pid))
    now = 1000

    async def dispatch(job):
        job.project_attachment_failed = now == 1000
        return f"session-{now}"

    def tick():
        worker = ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: now,
                                           enabled=False, briefing_reader=lambda sid: ("completed", "Review " + sid))
        asyncio.run(worker.tick())
        return jobs.get("review")

    first = tick()
    assert public_job(first)["run_history"][0]["project_attachment_failed"]
    assert first.last_verdict.session_id == "session-1000"
    assert not store.list_notes(pid)
    now = 62000
    second = tick()
    assert second.run_history[1]["project_attachment_failed"]
    assert "project_attachment_failed" not in second.run_history[0]
    assert second.run_history[0]["project_filing"] == "filed"
    assert store.latest_revision(second.project_note_id).content == "Review session-62000"


@pytest.mark.parametrize("damage", ["links", "legacy", "capture_failure", "wrong_day", "wrong_day_missing"])
def test_delayed_filing_never_substitutes_newer_evidence(home, store, monkeypatch, damage):
    from src.projects import scheduled
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Archive", "").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="review", prompt="check", schedule="60000", next_run_at=0, project_id=pid))
    reply = None

    async def dispatch_review(_job):
        return "pinned-session"

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch_review, now_fn=lambda: 1000,
                                         enabled=False, briefing_reader=lambda _: reply, max_consecutive_failures=1)

    asyncio.run(worker().tick())
    job = jobs.get("review")
    job.paused = True
    assert jobs.update_current(job)
    reply = ("completed", "Original")
    with monkeypatch.context() as patch:
        if damage == "capture_failure":
            def offline(*args):
                raise OSError("offline")
            patch.setattr(scheduled, "_review_links", offline)
        asyncio.run(worker().sweep_deliveries())
    job = jobs.get("review")
    if damage == "links":
        job._review_snapshot["links"].append({"kind": "run", "run_id": "invented"})
    elif damage == "legacy":
        job._review_snapshot = None
    elif damage.startswith("wrong_day"):
        store.save_note(project_id=pid, subject="Scheduled: review", content="Original",
                        session_id="pinned-session", data_as_of="1970-01-02", review_links=[])
        if damage == "wrong_day_missing":
            reply = None
    store.add_edge(pid, kind="run", src=pid, dst={"root": "runs", "path": "newer"},
                   attrs={"report_sha256": "c" * 64})
    job.paused = False
    assert jobs.update_current(job)
    asyncio.run(worker().sweep_deliveries())
    saved = jobs.get("review")
    assert saved._review_snapshot is None
    if damage.startswith("wrong_day"):
        assert saved.run_history[0]["project_filing"] == "failed"
        assert len(store.list_notes(pid)) == 1
    elif damage == "links":
        assert saved.run_history[0]["project_filing"] == "failed"
        assert not store.list_notes(pid)
    else:
        assert saved.run_history[0]["project_filing"] == "filed"
        assert store.latest_revision(saved.project_note_id).review_links == []


@pytest.mark.parametrize("damage", ["missing_series", "missing_tail", "replaced_tail", "other_project"])
def test_scheduled_review_retry_preserves_last_filed_revision(home, store, damage):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Original project").project_id
    other = store.create_project("Other project").project_id
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="weekly", prompt="review", schedule="60000",
                                     next_run_at=0, project_id=pid))
    calls = []
    now = 1000

    async def dispatch(job):
        calls.append(now)
        return f"session-{now}"

    def worker():
        return ScheduledResearchExecutor(ScheduledResearchJobStore(), dispatch, now_fn=lambda: now,
                                         enabled=False, briefing_reader=lambda sid: ("completed", "Review " + sid),
                                         retry_base_delay_ms=1000, retry_max_delay_ms=2000)

    asyncio.run(worker().tick())
    now += 61000
    asyncio.run(worker().tick())
    job = jobs.get("weekly")
    note_id = job.project_note_id
    first, second = store.revisions(note_id)
    assert job.run_history[0]["project_revision"] == second.filed_reference
    folder = store.project_dir(pid) / "notes" / note_id
    original = folder if damage in ("missing_series", "other_project") else folder / "r0002.md"
    moved = store.project_dir(other) / "notes" / note_id if damage == "other_project" else home / "backup"
    moved.parent.mkdir(parents=True, exist_ok=True)
    original.rename(moved)
    if damage == "replaced_tail":
        store.save_note(note_id=note_id, content="Unrelated replacement", data_as_of="1970-01-01")

    now += 61000
    asyncio.run(worker().tick())
    pending = jobs.get("weekly")
    assert pending.run_history[0]["project_filing"] == "pending"
    assert pending.project_note_id == note_id
    assert not (folder / "r0003.md").exists()
    if damage == "replaced_tail":
        original.rename(home / "replacement")
    moved.rename(original)
    now += 1000
    shared.reset()
    asyncio.run(worker().sweep_deliveries())
    filed = jobs.get("weekly")
    assert calls == [1000, 62000, 123000]
    assert filed.project_note_id == note_id
    assert filed.run_history[0]["project_filing"] == "filed"
    revisions = store.revisions(note_id)
    assert [r.filed_reference for r in revisions] == [
        first.filed_reference, second.filed_reference, filed.run_history[0]["project_revision"],
    ]
    assert revisions[2].content == "Review session-123000"
    assert len(store.list_notes(pid)) == 1 and not store.list_notes(other)


def test_last_review_survives_history_rollover_and_old_job_upgrade(home, store):
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduled_research.store import ScheduledResearchJobStore

    pid = store.create_project("Review").project_id
    job = ScheduledResearchJob(id="legacy", project_id=pid, prompt="verify", schedule="60000")
    job.project_note_id = save_briefing(job, "first", "First", 1000)
    note = store.latest_revision(job.project_note_id)
    job.run_history = [dict(project_filing="filed", filed_project_id=pid, project_revision=note.filed_reference)]
    jobs = ScheduledResearchJobStore()
    jobs.upsert(job)
    loaded = jobs.get(job.id)
    assert loaded._last_project_revision == note.filed_reference
    loaded.run_history = [dict(result="failed", at=n) for n in range(10)]
    assert jobs.update_current(loaded)
    current = ScheduledResearchJobStore().get(job.id)
    assert current._last_project_revision == note.filed_reference
    assert note.filed_reference not in json.dumps(current.to_dict())
    current.project_id = store.create_project("Another").project_id
    current.project_note_id = None
    assert jobs.update_current(current)
    assert jobs.get(job.id)._last_project_revision is None
