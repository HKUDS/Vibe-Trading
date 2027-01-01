"""Offline merging preserves actual thread views, memory and search indices."""

import json
from pathlib import Path
import shutil

import pytest

from src.memory.store import MemoryStore
from src.product.history_merge import HistoryMergeError, merge_history
from src.session.models import Session
from src.session.search import SessionSearchIndex
from src.session.store import SessionStore
from src.session.thread import ThreadLog


def session(root: Path, sid: str, text: str) -> None:
    store = SessionStore(root / "sessions")
    store.create_session(
        Session(
            session_id=sid, title=text, created_at="2026-01-02T00:00:00+00:00", updated_at="2026-01-02T00:00:00+00:00"
        )
    )
    log = store.thread_log(sid)
    log.append("turn_start", "turn-one", prompt=text)
    log.append("user", "turn-one", content=text, llm_content=text)
    log.append("assistant", "turn-one", content="Answer " + text, llm_content="Answer " + text, phase="final")
    log.append("turn_end", "turn-one", status="completed", summary="Answer " + text)


def files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def roots(tmp_path):
    a, b, dest = [tmp_path / name for name in ("a", "b", "merged")]
    a.mkdir()
    b.mkdir()
    return a, b, dest


def test_merge_keeps_forks_deduplicates_and_rebuilds_real_views(roots):
    a, b, dest = roots
    session(a, "sameid", "helium desktop")
    session(b, "sameid", "helium mobile")
    session(a, "duplicate", "exact duplicate")
    shutil.copytree(a / "sessions" / "duplicate", b / "sessions" / "duplicate")
    memory_a, memory_b = MemoryStore(a / "memory"), MemoryStore(b / "memory")
    memory_a.save("language", "Prefer English.", "preference", source="user")
    memory_b.save("language", "Prefer Chinese.", "preference", source="user")
    memory_b.save("units", "Show percentages.", "preference", session_id="sameid")
    memory_a.profile_path.write_text("Primary user profile.\n")
    memory_b.profile_path.write_text("Incoming user profile.\n")
    (memory_a.journal_dir / "2026-01-02.md").write_text("- shared\n- desktop\n")
    (memory_b.journal_dir / "2026-01-02.md").write_text("- shared\n- mobile\n")
    for root in (a, b):
        (root / ".env").write_text("A_TEST_VALUE=not_for_export")
        (root / "agent.json").write_text('{"api_key":"do-not-copy"}')
    before = [files(root) for root in (a, b)]
    preview = merge_history(a, b, dest)
    assert preview["ready"] and not preview["created"]
    assert preview["counts"]["sessions"] == 3
    assert preview["counts"]["duplicates"] == 1
    assert preview["counts"]["forked_sessions"] == 1
    assert preview["counts"]["memory_conflicts"] == 2
    assert not dest.exists()
    assert [files(root) for root in (a, b)] == before
    result = merge_history(a, b, dest, dry_run=False)
    assert result["created"] and result["counts"] == preview["counts"]
    new_id = result["session_ids"]["incoming"]["sameid"]
    store = SessionStore(dest / "sessions")
    assert {s.title for s in store.list_sessions()} == {"helium desktop", "helium mobile", "exact duplicate"}
    assert store.get_messages(new_id)[-1].content == "Answer helium mobile"
    assert store.get_session(new_id).session_id == new_id
    memory = MemoryStore(dest / "memory")
    assert memory.find("language").body == "Prefer English."
    assert memory.find("language").user_owned
    assert memory.find("units").session_id == new_id
    assert memory.profile() == "Primary user profile."
    journal = (memory.journal_dir / "2026-01-02.md").read_text()
    assert journal.count("- shared") == 1 and "- desktop" in journal and "- mobile" in journal
    index = SessionSearchIndex(dest / "sessions.db")
    try:
        assert {hit.session_id for hit in index.search("helium", max_sessions=10)} == {"sameid", new_id}
    finally:
        index.close()
    assert [files(root) for root in (a, b)] == before
    assert not (dest / ".env").exists() and not (dest / "agent.json").exists()
    assert (dest / "merge-conflicts/incoming/memory/USER.md").read_text() == "Incoming user profile.\n"
    assert "Prefer Chinese." in (dest / "merge-conflicts/incoming/memory/notes/preference_language.md").read_text()
    assert "Prefer Chinese." not in memory.index()
    assert "Chinese" not in json.dumps(result)
    again = merge_history(a, b, dest, dry_run=False)
    assert again["already_merged"] and not again["created"]


def test_semantic_memory_conflict_isolated_despite_renamed_filename(roots):
    a, b, dest = roots
    for root, value in [(a, "English"), (b, "Chinese")]:
        mem = MemoryStore(root / "memory")
        note = mem.save("language", value, "preference", source="user")
        if root == b:
            note.rename(note.with_name("custom_language.md"))
    result = merge_history(a, b, dest, dry_run=False)
    assert result["counts"]["memory_conflicts"] == 1
    assert len(MemoryStore(dest / "memory").notes()) == 1
    assert (dest / "merge-conflicts/incoming/memory/notes/custom_language.md").is_file()


def test_dependencies_preserve_bytes_and_structured_paths(roots):
    a, b, dest = roots
    session(b, "incoming", "report")
    run = b / "runs" / "report-one"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"total_return":0.1}')
    (run / ".env").write_text("private fixture")
    (b / "uploads").mkdir()
    (b / "uploads" / "data.csv").write_text("column\n1\n")
    path = b / "sessions" / "incoming" / "thread.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[-1]["run_dir"] = str(run)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = merge_history(a, b, dest, dry_run=False)
    assert result["ready"] and result["created"]
    assert (dest / "runs/report-one/metrics.json").read_bytes() == (run / "metrics.json").read_bytes()
    assert not (dest / "runs/report-one/.env").exists()
    assert str(dest / "runs/report-one") in (dest / "sessions/incoming/thread.jsonl").read_text()
    assert (dest / "uploads/data.csv").read_text() == "column\n1\n"


def test_configuration_keys_and_live_permissions_do_not_leave_sources(roots):
    a, b, dest = roots
    session(a, "test", "history")
    meta = a / "sessions/test/session.json"
    record = json.loads(meta.read_text())
    record["config"] = {"provider": "custom", "api_key": "unprefixed-credential-fixture"}
    meta.write_text(json.dumps(record))
    (a / "live").mkdir()
    (a / "live/consent.json").write_text('{"active":true}')
    merge_history(a, b, dest, dry_run=False)
    assert "unprefixed-credential-fixture" not in (dest / "sessions/test/session.json").read_text()
    assert not (dest / "live").exists()
    assert "unprefixed-credential-fixture" in meta.read_text()


def test_distinct_projects_remain_indexed_and_readable(roots):
    from src.projects.store import ProjectStore

    a, b, dest = roots
    ids = []
    for root, name in [(a, "Desktop project"), (b, "Mobile project")]:
        store = ProjectStore(root / "projects")
        try:
            project = store.create_project(name)
            idea = store.create_idea(project.project_id, kind="hypothesis", title=name + " idea")
            ids.append((project.project_id, idea.idea_id))
        finally:
            store.close()
    result = merge_history(a, b, dest, dry_run=False)
    assert result["ready"]
    store = ProjectStore(dest / "projects")
    try:
        assert {p.name for p in store.list_projects()} == {"Desktop project", "Mobile project"}
        assert all(store.get_idea(idea_id).project_id == project_id for project_id, idea_id in ids)
    finally:
        store.close()


@pytest.mark.parametrize("active", ["turn", "attempt", "queue"])
def test_unfinished_work_prevents_apply(roots, active):
    a, b, dest = roots
    session(a, "active", "history")
    folder = a / "sessions/active"
    if active == "turn":
        ThreadLog(folder / "thread.jsonl").append("turn_start", "unclosed", prompt="pending action")
    elif active == "attempt":
        (folder / "attempts/attempt").mkdir()
        (folder / "attempts/attempt/attempt.json").write_text('{"status":"running"}')
    else:
        (folder / "pending_inputs.json").write_text('{"schema_version":1,"inputs":[{"content":"queued"}]}')
    result = merge_history(a, b, dest, dry_run=False)
    assert not result["ready"] and result["blockers"]
    assert not dest.exists()


def test_report_dependency_collisions_block_without_rewriting_evidence(roots):
    a, b, dest = roots
    for root, text in [(a, "one"), (b, "two")]:
        (root / "runs/shared").mkdir(parents=True)
        (root / "runs/shared/metrics.json").write_text(json.dumps({"value": text}))
    result = merge_history(a, b, dest, dry_run=False)
    assert not result["ready"]
    assert result["blockers"] == [{"kind": "dependency_collision", "path": "runs/shared/metrics.json"}]
    assert not dest.exists()


def test_symlinks_unknown_output_and_active_source_are_refused(roots):
    from src.session.runtime_lock import claim_sessions_dir, release_sessions_dir

    a, b, dest = roots
    session(a, "test", "history")
    claim_sessions_dir(a / "sessions", "history-merge-test")
    try:
        with pytest.raises(HistoryMergeError, match="Stop the service"):
            merge_history(a, b, dest)
    finally:
        release_sessions_dir(a / "sessions", "history-merge-test")
    before = files(a)
    (a / "memory").mkdir()
    (a / "memory/USER.md").symlink_to(b / "profile.md")
    with pytest.raises(HistoryMergeError, match="Unsupported history entry"):
        merge_history(a, b, dest)
    (a / "memory/USER.md").unlink()
    dest.mkdir()
    (dest / "original").write_text("preserve")
    with pytest.raises(HistoryMergeError, match="Output already exists"):
        merge_history(a, b, dest, dry_run=False)
    assert (dest / "original").read_text() == "preserve"
    assert files(a) == before
    with pytest.raises(HistoryMergeError, match="non-overlapping"):
        merge_history(a, b, a / "nested")


def test_changed_source_does_not_publish_partial_output(roots, monkeypatch):
    import src.product.history_merge as module

    a, b, dest = roots
    session(a, "test", "history")
    original = module._rebuild

    def rebuild(stage):
        original(stage)
        (a / "sessions/test/session.json").write_text('{"changed":true}')

    monkeypatch.setattr(module, "_rebuild", rebuild)
    with pytest.raises(HistoryMergeError, match="Source changed"):
        merge_history(a, b, dest, dry_run=False)
    assert not dest.exists()


def test_cli_merge_fork_keeps_workspace_and_journal_ownership(roots, capsys):
    from cli.commands.dispatch import main

    a, b, dest = roots
    for root, label in [(a, "desktop"), (b, "mobile")]:
        session(root, "abcd1234", label)
        workspace = root / "sessions/abcd1234/workspace"
        workspace.mkdir(exist_ok=True)
        (workspace / "file.bin").write_bytes(b"\xff" + label.encode())
        (workspace / ".env").write_text("excluded")
        journal = root / "memory/journal"
        journal.mkdir(parents=True)
        (journal / "2026-01-01.md").write_text(f"- 12:00 UTC · abcd1234 · {label} · {workspace}/file.bin\n")
    args = ["sessions", "merge", str(a), str(b), "--output", str(dest)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] and not dest.exists()
    assert main([*args, "--apply"]) == 0
    report = json.loads(capsys.readouterr().out)
    fork = report["session_ids"]["incoming"]["abcd1234"]
    lines = (dest / "memory/journal/2026-01-01.md").read_text().splitlines()
    for line, sid, label in zip(lines, ("abcd1234", fork), ("desktop", "mobile"), strict=True):
        workspace = dest / "sessions" / sid / "workspace"
        assert line == f"- 12:00 UTC · {sid[:8]} · {label} · {workspace}/file.bin"
        assert (workspace / "file.bin").read_bytes() == b"\xff" + label.encode()
        assert not (workspace / ".env").exists()
    assert main([*args[:-1], str(a), "--apply"]) == 1
    assert not json.loads(capsys.readouterr().out)["ready"]
