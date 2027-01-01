"""``vibe-trading project`` and ``--project`` (#2518, step 6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.projects import shared
from src.projects.session import session_state_project


@pytest.fixture()
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run the CLI on a runtime root inside tmp_path; returns (main, sessions_dir)."""
    from cli.commands import common
    from cli.commands.dispatch import main

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(common, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(common, "RUNS_DIR", tmp_path / "runs")
    shared.reset()
    yield main, tmp_path / "sessions"
    shared.reset()


def _session(sessions: Path, **fields) -> str:
    from src.session.models import Session
    from src.session.store import SessionStore

    session = Session(title="t", **fields)
    SessionStore(base_dir=sessions).create_session(session)
    return session.session_id


def test_create_note_list_and_archive(cli, capsys) -> None:
    main, _ = cli
    assert main(["project", "create", "Momentum", "--question", "Does it persist?"]) == 0
    store = shared.get_store()
    [project] = store.list_projects()
    assert project.source == "user"
    assert main(["project", "note", project.project_id, "--subject", "s", "--body", "b",
                 "--data-as-of", "2026-12-01"]) == 0
    [note] = store.list_notes(project.project_id)
    assert main(["project", "note", "--note", note.note_id, "--body", "b2", "--data-as-of", "2026-12-02"]) == 0
    assert store.latest_revision(note.note_id).revision_number == 2
    assert main(["project", "note", "--body", "b", "--data-as-of", "2026-12-01"]) == 2
    capsys.readouterr()
    assert main(["project", "list"]) == 0
    assert "Momentum" in capsys.readouterr().out
    assert main(["project", "archive", project.project_id]) == 0
    assert store.get_project(project.project_id).status == "archived"
    assert main(["project", "archive", project.project_id, "--undo"]) == 0
    assert main(["project", "show", project.project_id]) == 0
    assert main(["project", "show", "prj_ffffffffffff"]) == 1


@pytest.mark.parametrize("kind", ["hypothesis", "strategy", "factor"])
def test_project_idea_is_user_owned_and_readable_by_agent(cli, capsys, kind):
    from src.tools.project_tool import ProjectTool

    main, _ = cli
    assert main(["project", "create", "Costs"]) == 0
    store = shared.get_store()
    pid = store.list_projects()[0].project_id
    args = ["project", "idea", pid, "Test costs", "--thesis", "Costs reduce returns",
            "--signal-definition", "close > 10", "--stage", "testing", "--universe", "US",
            "--data-source", "prices", "--data-source", "fees", "--instrument", "AAPL.US"]
    if kind != "hypothesis":
        args.extend(["--kind", kind])
    capsys.readouterr()
    assert main(args) == 0
    saved = json.loads(capsys.readouterr().out)["idea"]
    assert saved["source"] == "user" and saved["kind"] == kind
    assert saved["stage"] == "testing" and saved["signal_definition"] == "close > 10"
    assert saved["data_sources"] == ["prices", "fees"] and saved["instruments"] == ["AAPL.US"]
    assert json.loads(ProjectTool().execute(action="get", id=saved["idea_id"]))["idea"] == saved
    assert main(["project", "idea", pid, "Invalid", "--thesis", "sk-ant-api03-" + "a" * 90]) == 1
    assert main(["project", "idea", "prj_ffffffffffff", "Missing"]) == 1
    assert len(store.list_ideas(project_id=pid)) == 1


def test_link_any_run_and_refused_secret(cli, tmp_path: Path) -> None:
    main, _ = cli
    main(["project", "create", "P"])
    project = shared.get_store().list_projects()[0]
    run = tmp_path / "runs" / "r1"
    run.mkdir()
    (run / "run_card.json").write_text('{"metrics": {"sharpe": 0.8}}')
    assert main(["project", "link", project.project_id, "--run-dir", str(run)]) == 0
    assert shared.get_store().projects_for_run(run) == [project.project_id]
    assert main(["project", "note", project.project_id, "--subject", "s", "--data-as-of", "2026-12-01",
                 "--body", "sk-ant-api03-" + "a" * 90]) == 1


def test_attach_detach_and_a_running_turn_refuses(cli) -> None:
    main, sessions = cli
    main(["project", "create", "P"])
    pid = shared.get_store().list_projects()[0].project_id
    session_id = _session(sessions)
    assert main(["project", "attach", session_id, pid]) == 0
    assert session_state_project(session_id, sessions)["pinned"] is True
    assert main(["project", "detach", session_id]) == 0
    assert session_state_project(session_id, sessions) is None
    assert main(["project", "attach", "missing", pid]) == 1
    assert main(["project", "attach", session_id, "prj_ffffffffffff"]) == 1

    from src.session.models import Attempt, AttemptStatus
    from src.session.store import SessionStore

    store = SessionStore(base_dir=sessions)
    attempt = Attempt(session_id=session_id, prompt="p", status=AttemptStatus.RUNNING)
    store.create_attempt(attempt)
    session = store.get_session(session_id)
    session.last_attempt_id = attempt.attempt_id
    store.update_session(session)
    assert main(["project", "attach", session_id, pid]) == 1


def test_run_with_project_pins_the_session(cli, monkeypatch) -> None:
    from cli.commands import execution

    main, sessions = cli
    main(["project", "create", "P"])
    pid = shared.get_store().list_projects()[0].project_id
    seen: dict = {}

    def fake_execute(prompt, max_iter, *, session_id, **kwargs):
        seen["project"] = session_state_project(session_id, sessions)
        return {"status": "success", "content": "done", "run_id": None, "run_dir": None}

    monkeypatch.setattr(execution, "_execute_prompt", fake_execute)
    assert main(["run", "--json", "-p", "hello", "--project", pid]) == 0
    assert seen["project"]["id"] == pid and seen["project"]["pinned"] is True
    seen.clear()
    assert main(["run", "--json", "-p", "hello", "--project", "prj_ffffffffffff"]) == 2
    assert seen == {}, "an unknown project stops the run before it starts"
    assert main(["--json", "-p", "hello", "--project", pid]) == 0
    assert seen["project"]["id"] == pid
    seen.clear()
    # The global flag before the subcommand pins too; it used to be dropped silently.
    assert main(["--project", pid, "run", "--json", "-p", "hello"]) == 0
    assert seen["project"]["id"] == pid and seen["project"]["pinned"] is True
    seen.clear()
    assert main(["--project", pid, "run", "--json", "-p", "hello", "--project", "prj_ffffffffffff"]) == 2
    assert main(["--project", pid, "list"]) == 2
    assert seen == {}
    monkeypatch.setattr("sys.stdin", type("Tty", (), {"isatty": staticmethod(lambda: True)})())
    assert main(["--project", pid]) == 2, "--project alone would open an unpinned chat"


def test_session_chat_with_project_pins_first(cli, monkeypatch) -> None:
    import importlib

    from cli.commands import sessions as sessions_cmd

    cli_main = importlib.import_module("cli.main")

    main, sessions = cli
    main(["project", "create", "P"])
    pid = shared.get_store().list_projects()[0].project_id
    session_id = _session(sessions)
    monkeypatch.setattr(sessions_cmd.common, "SESSIONS_DIR", sessions)
    seen: dict = {}

    def enter_chat(*args, **kwargs):
        seen["project"] = session_state_project(session_id, sessions)
        return 7

    monkeypatch.setattr(cli_main, "_interactive_loop", enter_chat)
    assert main(["--session-chat", "missing"]) == 1
    assert main(["--session-chat", "../invalid"]) == 2
    assert main(["--session-chat", session_id, "--project", "prj_ffffffffffff"]) != 0
    assert not seen
    assert main(["--session-chat", session_id, "--project", pid]) == 7
    assert seen["project"]["id"] == pid


def test_refresh_and_scan_run(cli, tmp_path: Path) -> None:
    main, _ = cli
    assert main(["project", "scan", "--dry-run"]) == 0
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps([]))
    assert main(["project", "refresh", "--runs-json", str(runs), "--scope", "strategies"]) in (0, 1)


def test_ambiguous_project_files_fail_before_write(cli, tmp_path, capsys, monkeypatch):
    from cli.commands import project

    main, _ = cli
    monkeypatch.setattr(project, "_write", lambda **kw: pytest.fail("ambiguous input reached project write"))
    path = tmp_path / "input.json"
    path.write_text('[{"run_dir":"one","run_dir":"two"}]')
    assert main(["project", "refresh", "--runs-json", str(path), "--scope", "strategies"]) == 2
    path.write_text('{"signal_parameters":{"fraction":0.2,"fraction":1}}')
    assert main(["project", "adapt", "idea_parent", "--name", "test", "--universe", "US",
                 "--config-file", str(path)]) == 2
    assert capsys.readouterr().out.count("Duplicate JSON field") == 2
