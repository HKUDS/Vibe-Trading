"""REST routes for research projects and session attach (#2518, step 6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api_server
from src.projects import shared


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An API client on a runtime root inside tmp_path, from loopback."""
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(api_server, "_session_service", None)
    monkeypatch.setattr(api_server, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(api_server, "RUNS_DIR", tmp_path / "runs")
    shared.reset()
    yield TestClient(api_server.app, client=("127.0.0.1", 50000))
    shared.reset()


def _project(client: TestClient, name: str = "Momentum") -> str:
    reply = client.post("/api/projects", json={"name": name, "question": "Does it persist?"})
    assert reply.status_code == 201, reply.text
    return reply.json()["project"]["project_id"]


def test_create_list_get_and_archive(client) -> None:
    pid = _project(client)
    assert client.get("/api/projects").json()["projects"][0]["project_id"] == pid
    idea = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "12-1 momentum"})
    assert idea.status_code == 201
    note = client.post(f"/api/projects/{pid}/notes", json={"subject": "s", "body": "b", "data_as_of": "2026-12-01"})
    assert note.status_code == 201
    note_id = note.json()["revision"]["note_id"]
    client.post(f"/api/projects/notes/{note_id}/revisions", json={"body": "b2", "data_as_of": "2026-12-02"})
    detail = client.get(f"/api/projects/{pid}").json()
    assert [i["title"] for i in detail["ideas"]] == ["12-1 momentum"] and detail["notes"][0]["revision"] == 2
    row = client.get("/api/projects").json()["projects"][0]
    assert (row["idea_count"], row["note_count"], row["run_count"]) == (1, 1, 0)
    assert client.get(f"/api/projects/notes/{note_id}").json()["revisions"][-1]["revision_number"] == 2
    assert "comparison" in client.get(f"/api/projects/notes/{note_id}/compare").json()
    assert "export" in client.get(f"/api/projects/notes/{note_id}/export?format=markdown").json()
    assert client.patch(f"/api/projects/{pid}", json={"status": "archived"}).json()["project"]["status"] == "archived"
    assert client.get("/api/projects").json()["projects"] == []
    assert len(client.get("/api/projects?status=all").json()["projects"]) == 1


def test_user_writes_are_user_owned(client) -> None:
    pid = _project(client)
    idea_id = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "t"}).json()[
        "idea"]["idea_id"]
    store = shared.get_store()
    assert store.get_idea(idea_id).source == "user"
    from src.projects import ProjectRefused

    with pytest.raises(ProjectRefused):
        store.update_idea(idea_id, source="agent", thesis="overwritten")


def test_errors_map_to_status_codes(client) -> None:
    assert client.get("/api/projects/prj_ffffffffffff").status_code == 404
    assert client.post("/api/projects/prj_ffffffffffff/ideas", json={"title": "x"}).status_code == 404
    pid = _project(client)
    assert client.post(f"/api/projects/{pid}/ideas", json={"title": "x", "bogus": 1}).status_code == 422
    assert client.post(f"/api/projects/{pid}/ideas", json={"title": "x", "action": "scan"}).status_code == 422
    secret = client.post(f"/api/projects/{pid}/notes",
                         json={"subject": "s", "body": "key sk-ant-api03-" + "a" * 90, "data_as_of": "2026-12-01"})
    assert secret.status_code == 409
    assert client.get("/api/projects/linked").status_code == 422
    assert client.get("/api/projects/linked?run_id=../etc").status_code == 422


def test_writes_reject_cross_site_browsers(client) -> None:
    reply = client.post("/api/projects", json={"name": "x"},
                        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert reply.status_code == 403
    assert shared.get_store().list_projects() == []


def test_user_links_any_run_and_the_run_lists_its_project(client, tmp_path: Path) -> None:
    pid = _project(client)
    idea_id = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "t"}).json()[
        "idea"]["idea_id"]
    run = tmp_path / "runs" / "r1"
    run.mkdir()
    (run / "req.json").write_text(json.dumps({"prompt": "p", "context": {"session_id": "someone-else"}}))
    (run / "run_card.json").write_text('{"metrics": {"sharpe": 1.2}}')
    linked = client.post("/api/projects/links", json={"id": idea_id, "runs": [{"run_dir": str(run)}]})
    assert linked.status_code == 200, linked.text
    assert client.get("/api/projects/linked?run_id=r1").json()["projects"][0]["project_id"] == pid
    assert client.get("/api/projects").json()["projects"][0]["run_count"] == 1
    assert client.get(f"/api/projects/ideas/{idea_id}").json()["runs"][0]["metrics"] == {"sharpe": 1.2}


def test_project_row_shows_the_latest_runs_own_card_figures(client, tmp_path: Path) -> None:
    pid = _project(client)
    idea_id = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "t"}).json()[
        "idea"]["idea_id"]
    run = tmp_path / "runs" / "r2"
    run.mkdir()
    (run / "run_card.json").write_text(json.dumps({
        "metrics": {"annual_return": -0.0674, "sharpe": float("nan"), "max_drawdown": -0.22, "calmar": -0.3},
        "backtest": {"codes": ["000001.SZ", "600519.SH", "AAPL.US", "BTC-USDT"]}}))
    # Metrics passed at link time are the agent's words, not the run's: the row must ignore them.
    linked = client.post("/api/projects/links", json={"id": idea_id, "runs": [
        {"run_dir": str(run), "metrics": {"annual_return": 9.99}}]})
    assert linked.status_code == 200, linked.text
    latest = client.get("/api/projects").json()["projects"][0]["latest_run"]
    assert latest["run_id"] == "r2" and latest["annual_return"] == -0.0674 and latest["max_drawdown"] == -0.22
    assert "sharpe" not in latest and "calmar" not in latest
    assert latest["codes"] == ["000001.SZ", "600519.SH", "AAPL.US"]
    (run / "run_card.json").write_text(json.dumps({
        "metrics": {"sharpe": 10**400, "total_return": 0}, "backtest": {"codes": "SPY"}}))
    latest = client.get("/api/projects").json()["projects"][0]["latest_run"]
    assert latest["total_return"] == 0 and "codes" not in latest and "sharpe" not in latest


def test_project_row_has_no_figure_without_a_readable_card(client, tmp_path: Path) -> None:
    pid = _project(client)
    idea_id = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "t"}).json()[
        "idea"]["idea_id"]
    run = tmp_path / "runs" / "r3"
    run.mkdir()
    outside = tmp_path / "elsewhere.json"
    outside.write_text('{"metrics": {"sharpe": 3.0}}')
    assert client.post("/api/projects/links", json={"id": idea_id, "runs": [
        {"run_dir": str(run), "metrics": {"sharpe": 3.0}}]}).status_code == 200
    (run / "run_card.json").symlink_to(outside)
    row = client.get("/api/projects").json()["projects"][0]
    assert row["run_count"] == 1 and "latest_run" not in row


def test_disable_enable_and_search(client) -> None:
    pid = _project(client)
    idea = client.post(f"/api/projects/{pid}/ideas", json={"kind": "strategy", "title": "rot", "universe": "US"})
    idea_id = idea.json()["idea"]["idea_id"]
    assert client.post(f"/api/projects/ideas/{idea_id}/disable", json={"reason": "decayed"}).json()[
        "idea"]["lifecycle"] == "disabled"
    assert client.post(f"/api/projects/ideas/{idea_id}/enable", json={}).json()["idea"]["lifecycle"] == "active"
    found = client.get("/api/projects/search?target=projects&query=Momentum").json()
    assert any(p["project_id"] == pid for p in found["projects"])
    assert client.post("/api/projects/scan", json={"dry_run": True}).status_code == 200


def test_session_attach_is_pinned_and_detachable(client) -> None:
    pid = _project(client)
    session_id = client.post("/sessions", json={"title": "t"}).json()["session_id"]
    assert client.get(f"/sessions/{session_id}/project").json() == {"project": None}
    attached = client.put(f"/sessions/{session_id}/project", json={"project_id": pid})
    assert attached.status_code == 200
    assert attached.json()["project"] == {"project_id": pid, "pinned": True, "name": "Momentum", "status": "active"}
    assert client.put(f"/sessions/{session_id}/project", json={"project_id": "prj_ffffffffffff"}).status_code == 404
    assert client.put(f"/sessions/{session_id}/project", json={"project_id": None}).json() == {"project": None}
    assert client.put("/sessions/missing/project", json={"project_id": pid}).status_code == 404
    assert client.put(f"/sessions/{session_id}/project", json={}).status_code == 422


def test_mcp_project_reads_the_same_store(client) -> None:
    import mcp_server

    pid = _project(client)
    reply = json.loads(mcp_server.project(action="search", target="projects", query="Momentum"))
    assert reply["status"] == "ok" and reply["projects"][0]["project_id"] == pid
    assert json.loads(mcp_server.project(action="get", id=pid))["project"]["name"] == "Momentum"


def test_mcp_writes_are_marked_mcp(client, monkeypatch) -> None:
    from src.tools.project_tool import ProjectWriteTool

    seen: list[str] = []
    original = ProjectWriteTool.__init__

    def spy(self, *args, **kwargs):
        seen.append(kwargs.get("source", "agent"))
        original(self, *args, **kwargs)

    monkeypatch.setattr(ProjectWriteTool, "__init__", spy)
    import mcp_server

    mcp_server.project_write(action="refresh_evidence", runs=[])
    assert seen == ["mcp"]


def test_thread_page_carries_the_attach_change(client) -> None:
    session_id = client.post("/sessions", json={"title": "t"}).json()["session_id"]
    from src.session.store import SessionStore

    log = SessionStore(base_dir=api_server.SESSIONS_DIR).thread_log(session_id)
    log.append("turn_start", "turn-1", prompt="p")
    reply = json.dumps({"status": "ok", "session_project": {"from": None, "to": "prj_000000000001", "pinned": False,
                                                             "reason": "save", "name": "A {b}", "message": "m"},
                        "project": {"name": "A {b}"}})
    log.append("tool_result", "turn-1", tool_call_id="c1", name="project_write", content=reply, status="ok")
    log.append("tool_result", "turn-1", tool_call_id="c2", name="project", content=reply, status="ok")
    log.append("turn_end", "turn-1", status="completed")
    items = client.get(f"/sessions/{session_id}/thread").json()["items"]
    changes = [item.get("project_change") for item in items if item["type"] == "tool_result"]
    assert changes == [{"from": None, "to": "prj_000000000001", "pinned": False, "reason": "save",
                        "name": "A {b}", "message": "m"}, None]


def test_research_records_pin_reports_and_studies(client, tmp_path):
    pid = _project(client)
    run = tmp_path / "runs" / "example"
    run.mkdir()
    card = run / "run_card.json"
    card.write_text('{"metrics":{"sharpe":1.2}}')
    study = "a" * 32
    root = run.parent / ("study-" + study)
    root.mkdir()
    state = root / "study.json"
    state.write_text(json.dumps({"id": study, "status": "running"}))

    def link(**spec):
        return client.post("/api/projects/links", json={"id": pid, "runs": [spec]})

    assert link(run_id="../example").is_error
    assert link(study_id=study).is_error
    assert link(run_id="example").is_success
    state.write_text(json.dumps({"id": study, "status": "completed", "request": {"run_dir": "example"}}))
    (root / "report.json").write_text('{"result":42}')
    from hashlib import sha256
    digest = sha256((root / "report.json").read_bytes()).hexdigest()
    assert link(study_id=study, report_sha256="b" * 64).is_error
    assert [r["kind"] for r in client.get(f"/api/projects/{pid}").json()["research"]] == ["run"]
    response = link(study_id=study, report_sha256=digest)
    assert response.is_success, response.text
    shared.reset()
    records = client.get(f"/api/projects/{pid}").json()["research"]
    assert {r["kind"] for r in records} == {"study", "run"}
    assert all(r["available"] and r["run_id"] == "example" and len(r["report_sha256"]) == 64 for r in records)
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob

    job = ScheduledResearchJob(id="study", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "review-study", "Review", 1_765_000_000_000)

    def check_links():
        detail = client.get(f"/api/projects/notes/{note}").json()
        links = detail["note"]["review_links"]
        assert len(next(link for link in links if link["kind"] == "study")["request_sha256"]) == 64
        return {link["kind"]: detail["review_checks"][link["edge_id"]]["status"] for link in links}

    assert check_links() == {"run": "matches", "study": "matches"}
    saved_state = state.read_text()
    state.write_text(json.dumps({**json.loads(saved_state), "result": {"result": 42.0}}))
    assert check_links() == {"run": "matches", "study": "unavailable"}
    state.write_text(saved_state)
    assert check_links() == {"run": "matches", "study": "matches"}
    changed = json.loads(saved_state)
    changed["request"]["scenarios"] = [{"name": "new assumption"}]
    state.write_text(json.dumps(changed))
    assert link(study_id=study).is_error
    records = client.get(f"/api/projects/{pid}").json()["research"]
    assert [r["kind"] for r in records if r["available"]] == ["run"]
    assert check_links() == {"run": "matches", "study": "unavailable"}
    state.write_text(saved_state)
    card.write_text("{}")
    assert check_links() == {"run": "unavailable", "study": "unavailable"}
    assert not any(r["available"] for r in client.get(f"/api/projects/{pid}").json()["research"])
    assert link(study_id=study).is_error
    (root / "report.json").unlink()
    assert not any(r["available"] for r in client.get(f"/api/projects/{pid}").json()["research"])


def test_inbox_investigation_owner_export_with_pinned_variant(client, tmp_path, capsys):
    from hashlib import sha256
    import time
    from src.scheduling import inbox
    from src.tools.project_tool import ProjectWriteTool

    pid = _project(client)
    idea = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "Test"}).json()["idea"]["idea_id"]
    inbox.subscribe(inbox.Rule(source="local", topic="portfolio_weight_pp", symbol="AAPL.US", kind="agent",
                               threshold=1, objective="Explain the move", include_weight_effects=True))
    ticket, = inbox.ingest(inbox.Event(source="local", topic="portfolio_weight_pp", symbol="AAPL.US",
                                      key="weight:private:AAPL.US", value=5, observed=time.time()), internal=True,
                           weight_effects={"fx": 1, "price": 2, "inventory": 2, "denominator": 0})
    spec = {"investigation_id": ticket}

    def save():
        return client.post("/api/projects/links", json={"id": idea, "runs": [spec]})

    assert save().status_code == 422
    path = tmp_path / "runs" / "variant"
    path.mkdir()
    card = path / "run_card.json"
    equity = path / "equity.csv"
    equity.write_bytes(b"nav\n105\n")
    card.write_text(json.dumps({"metrics": {"total_return": 0.05}, "artifacts": [
        {"path": equity.name, "sha256": sha256(equity.read_bytes()).hexdigest()},
    ]}))
    original = card.read_bytes()
    variant = {"run_id": path.name, "fast": 10, "slow": 40, "report_sha256": sha256(original).hexdigest()}
    result = dict(summary="Test conclusion", evidence=["backtest"], model="offline", variants=[variant],
                  timeline=[{"private": "private-worker-state"}])
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET state='completed',result=? WHERE id=?", (json.dumps(result), ticket))
        # This historical weight trigger has neither a pair fingerprint nor a worker digest.
        db.execute("INSERT INTO legacy_completed_results(ticket) VALUES(?)", (ticket,))
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    writer = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api))
    response = json.loads(writer.execute(action="link", id=idea, runs=[spec]))
    assert response["status"] == "error" and "owner" in response["error"]
    item = next(x for x in inbox.snapshot()["items"] if x["id"] == ticket)
    spec["receipt_sha256"] = "0" * 64
    assert save().status_code == 422
    spec["receipt_sha256"] = item["receipt_sha256"]
    card.write_text("{}")
    stale = {"run_id": path.name, "report_sha256": variant["report_sha256"]}
    assert client.post("/api/projects/links", json={"id": idea, "runs": [stale]}).status_code == 422
    assert save().status_code == 422
    assert not client.get(f"/api/projects/{pid}").json()["notes"]
    card.write_bytes(original)
    saved = save()
    assert saved.status_code == 200, saved.text
    link, = saved.json()["linked"]
    assert link["reports"] == 1 and link["added"]
    assert not save().json()["linked"][0]["added"]
    detail = client.get(f"/api/projects/{pid}").json()
    assert len(detail["notes"]) == 1
    report, = detail["research"]
    assert report["available"] and report["entry_id"] == link["note_id"]
    note = client.get("/api/projects/notes/" + link["note_id"]).json()["note"]
    assert note["idea_id"] == idea and note["verification_status"] == "unverified"
    assert note["source"] == "user" and note["content"] == "Explain the move\n\nTest conclusion"
    evidence, = note["evidence"]
    assert evidence["ticket_id"] == ticket and evidence["trigger"]["value"] == 5
    assert evidence["variants"] == [variant]
    assert "private" not in json.dumps(note) and "denominator" not in json.dumps(note)
    card.write_text("{}")
    assert not client.get(f"/api/projects/{pid}").json()["research"][0]["available"]

    def read_check():
        response = client.get("/api/projects/notes/" + link["note_id"]).json()
        assert response["note"] == note
        assert "private" not in json.dumps(response)
        return response["investigation_check"]

    assert read_check()["reports"][0]["status"] == "unavailable"
    card.write_bytes(original)
    check = read_check()
    # This legacy trigger predates pair fingerprints. Report checks remain independent.
    assert check.pop("snapshots") == "no_baseline"
    assert check.pop("note_text") == "matches"
    assert check.pop("details") == "matches"
    assert check == {"receipt": "matches", "reports": [
        {"run_id": "variant", "report_sha256": variant["report_sha256"], "status": "matches", "checked_files": 1},
    ]}
    from src.projects.scheduled import file_briefing
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.project_tool import ProjectTool

    job = ScheduledResearchJob(id="review", prompt="Review", schedule="60000", project_id=pid)
    review = file_briefing(job, "first", "Initial review", 1_765_000_000_000)
    url = "/api/projects/notes/" + review.filed_reference
    record, = [r for r in review.review_links if r["kind"] == "investigation"]
    assert record["idea_id"] == idea and record["idea_title"] == "Test"
    key = link["note_id"]
    before = client.get(url).json()["review_checks"][key]
    assert before["status"] == "no_baseline" and before["idea_status"] == "matches"
    assert client.patch("/api/projects/ideas/" + idea, json={"thesis": "Private premise", "stage": "testing"}).is_success
    changed = client.get(url).json()["review_checks"][key]
    assert changed == {**before, "idea_status": "changed", "current_stage": "testing"}
    from cli.commands import project as project_cli
    from cli.commands.parser import build_parser
    capsys.readouterr()
    assert project_cli.dispatch(build_parser().parse_args(["project", "show", review.filed_reference])) == 0
    assert json.loads(capsys.readouterr().out)["review_checks"][key] == changed
    assert json.loads(ProjectTool().execute(action="get", id=review.filed_reference))["review_checks"][key] == changed
    for fmt in ("markdown", "json"):
        content = client.get(url + "/export?format=" + fmt).json()["export"]["content"]
        assert record["idea_definition_sha256"] in content
        assert "Private premise" not in content and "weight:private" not in content and "denominator" not in content
    equity.write_bytes(b"nav\n106\n")
    assert read_check()["reports"][0]["status"] == "unavailable"
    equity.write_bytes(b"nav\n105\n")
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET result=? WHERE id=?", (json.dumps({"summary": "private change"}), ticket))
    assert read_check() == {**check, "receipt": "changed"}
    with inbox._db(True) as db:
        db.execute("DELETE FROM tickets WHERE id=?", (ticket,))
    assert read_check() == {**check, "receipt": "unavailable"}


@pytest.mark.parametrize("legacy_prefix", [False, True])
def test_followup_checks_earlier_receipts_independently(client, monkeypatch, legacy_prefix):
    from src.scheduling import inbox, inbox_worker, inquiry
    from src.tools.project_tool import ProjectTool

    pid = _project(client)
    root = inbox.submit(inbox.Request(
        kind="agent", symbol="AAPL.US", objective="Start", start="2026-10-01", end="2026-11-30",
    ))
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET state='running' WHERE id=?", (root,))
        row = db.execute("SELECT * FROM tickets WHERE id=?", (root,)).fetchone()
    # An instruction received while the first answer is being committed.
    inbox.steer(root, inbox.Direction(message="Check"))
    prefix = "x" * 3000
    summary = prefix + "m" * 2000 + "private suffix"
    with monkeypatch.context() as patch:
        if legacy_prefix:
            # Recreate a ticket saved before follow-ups included closing caveats.
            patch.setattr(inbox, "_prior_excerpt", lambda answer: answer[:3000])
        inbox_worker._save_receipt(row, "completed", "manual", {"summary": summary})
    with inbox._db() as db:
        child = db.execute("SELECT * FROM tickets WHERE state='queued'").fetchone()
    seen = []

    def answer(*args, prior, **kwargs):
        seen.append(prior)
        return {"summary": "Answer"}

    monkeypatch.setattr(inquiry, "investigate", answer)
    inbox_worker._complete(child)
    last = inbox.steer(child["id"], inbox.Direction(message="Compare"))
    with inbox._db() as db:
        row = db.execute("SELECT * FROM tickets WHERE id=?", (last,)).fetchone()
    inbox_worker._complete(row)
    marker = "\n[… middle omitted …]\n"
    left = (3000 - len(marker)) // 2
    excerpt = summary[:left] + marker + summary[-(3000 - len(marker) - left):]
    assert seen == [prefix if legacy_prefix else excerpt, "Answer"]
    filed = client.post("/api/projects/links", json={"id": pid, "runs": [{"investigation_id": last}]})
    ref = filed.json()["linked"][0]["project_revision"]

    def verify(status):
        response = client.get("/api/projects/notes/" + ref).json()
        assert "private suffix" not in json.dumps(response)
        check = response["investigation_check"]
        assert check["receipt"] == check["note_text"] == "matches"
        assert check["prior_receipts"] == status
        assert json.loads(ProjectTool().execute(action="get", id=ref))["investigation_check"] == check

    verify("matches")
    with inbox._db(True) as db:
        # The edit is outside both excerpts. Only a full receipt check can detect it.
        edited = summary[:3200] + "y" + summary[3201:]
        db.execute("UPDATE tickets SET result=? WHERE id=?", (json.dumps({"summary": edited}), root))
    verify("changed")
    with inbox._db(True) as db:
        db.execute("DELETE FROM tickets WHERE id=?", (root,))
    verify("unavailable")
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET payload=json_remove(payload,'$.parent_receipt_sha256') WHERE id=?", (last,))
    with pytest.raises(ValueError, match="Research result changed"):
        inbox.investigation_note(last)
    # A real legacy follow-up predates both the parent reference and the worker digest.
    with inbox._db(True) as db:
        db.execute("DELETE FROM completed_results WHERE ticket=?", (last,))
    with pytest.raises(ValueError, match="Research result changed"):
        inbox.investigation_note(last)
    with inbox._db(True) as db:
        db.execute("INSERT INTO legacy_completed_results(ticket) VALUES(?)", (last,))
    legacy = inbox.investigation_note(last)["evidence"][0]
    assert inbox.receipt_checks(legacy)["prior_receipts"] == "no_baseline"


def _complete_manual_investigation(ticket):
    from src.scheduling import inbox, inbox_worker

    with inbox._db() as db:
        row = db.execute("SELECT * FROM tickets WHERE id=?", (ticket,)).fetchone()
    inbox_worker._save_receipt(row, "completed", "manual", {"summary": "Original conclusion"})


def test_investigation_retry_reopens_the_exact_note_after_owner_edits(client, capsys):
    from cli.commands import project
    from cli.commands.parser import build_parser
    from src.scheduling import inbox
    from src.tools.project_tool import ProjectTool

    pid = _project(client)
    ticket = inbox.submit(inbox.Request(
        kind="agent", symbol="AAPL.US", objective="Explain the move", start="2026-10-01", end="2026-11-30",
    ))
    _complete_manual_investigation(ticket)

    def file_note():
        response = client.post("/api/projects/links", json={"id": pid, "runs": [{"investigation_id": ticket}]})
        assert response.status_code == 200, response.text
        return response.json()["linked"][0]

    first = file_note()
    ref = first["project_revision"]
    base = "/api/projects/notes/"
    note = first["note_id"]
    assert client.post(base + note + "/revisions", json={
        "body": "Owner correction", "data_as_of": "2026-12-15",
    }).status_code == 201
    retry = file_note()
    assert not retry["added"] and retry["project_revision"] == ref
    latest = client.get(base + note).json()
    assert latest["note"]["content"] == "Owner correction"
    assert latest["investigation_check"] == {"receipt": "matches", "note_text": "changed", "details": "matches", "reports": []}
    assert latest["revisions"][0]["project_revision"] == ref
    assert latest["revisions"][0]["filing_kind"] == "investigation"
    original = client.get(base + ref).json()
    assert original["note"]["content"].endswith("Original conclusion")
    assert original["investigation_check"] == {"receipt": "matches", "note_text": "matches", "details": "matches", "reports": []}
    assert json.loads(ProjectTool().execute(action="get", id=ref))["note"] == original["note"]
    exported = client.get(base + ref + "/export?format=json").json()["export"]
    assert json.loads(exported["content"])["revisions"] == [original["note"]]
    args = build_parser().parse_args(["project", "export", ref, "--format", "json"])
    capsys.readouterr()
    assert project.dispatch(args) == 0
    assert capsys.readouterr().out == exported["content"]
    path = shared.get_store()._note_dir(pid, note) / "r0001.md"
    path.write_text(path.read_text().replace("Original conclusion", "Changed findings"))
    assert client.get(base + ref).status_code == 422
    assert client.get(base + ref + "/export").status_code == 422


def test_check_missing_inbox_does_not_create_queue(client, tmp_path):
    from src.scheduling.inbox import receipt_status

    path = tmp_path / "scheduled_research" / "inbox.db"
    assert receipt_status("a" * 32, "b" * 64) == "unavailable"
    assert not path.exists()
    assert receipt_status("a" * 32, None) == "no_baseline"


def test_filed_revision_never_falls_back_to_latest_or_accepts_modified_content(client, capsys):
    from hashlib import sha256
    from cli.commands import project
    from cli.commands.parser import build_parser
    from src.tools.project_tool import ProjectTool
    from src.projects.scheduled import save_briefing
    from src.scheduled_research.models import ScheduledResearchJob

    pid = _project(client)
    store = shared.get_store()
    job = ScheduledResearchJob(id="monitor", prompt="check", schedule="60000", project_id=pid)
    job.project_note_id = note = save_briefing(job, "first", "Filed reply", 1_765_000_000_000)
    original = store.latest_revision(note)
    assert save_briefing(job, "first", "Different reply", 1_765_000_000_000) is None
    assert save_briefing(job, "second", "New reply", 1_765_100_000_000) == note
    base = f"/api/projects/notes/{note}"
    url = base + "_r1@" + original.identity_hash
    detail = client.get(base).json()
    assert detail["note"]["content"] == "New reply"
    assert detail["revisions"][0]["project_revision"] == original.filed_reference
    assert detail["revisions"][1]["project_revision"] != original.filed_reference
    assert client.get(url).json()["note"]["content"] == "Filed reply"
    parser = build_parser()
    for fmt, suffix in (("json", "json"), ("markdown", "md")):
        exported = client.get(url + "/export?format=" + fmt).json()["export"]
        assert exported["filename"] == note + "_r1." + suffix
        assert exported["sha256"] == sha256(exported["content"].encode()).hexdigest()
        assert original.filed_reference in exported["content"]
        assert "New reply" not in exported["content"] and "Filed reply" in exported["content"]
        if fmt == "json":
            data = json.loads(exported["content"])
            assert data["revision_count"] == 1 and data["note_id"] == note
            assert data["revisions"][0] == client.get(url).json()["note"]
        assert json.loads(ProjectTool().execute(action="export", id=original.filed_reference, format=fmt))["export"] == exported
        args = parser.parse_args(["project", "export", original.filed_reference, "--format", fmt])
        capsys.readouterr()
        assert project.dispatch(args) == 0
        assert capsys.readouterr().out == exported["content"]
    assert client.get(url + "/export?from_revision=1").status_code == 422
    assert client.get(url.replace("_r1@", "_r2@") + "/export").status_code == 422
    assert client.get(url.replace("_r1@", "_r9@") + "/export").status_code == 404
    assert client.get(url.replace("_r1@", "_r9@")).status_code == 404
    assert client.get(url.replace("_r1@", "_r2@")).status_code == 422
    path = store._note_dir(pid, note) / "r0001.md"
    path.write_text(path.read_text().replace("Filed reply", "Changed reply"))
    assert client.get(url).status_code == 422
    assert client.get(url + "/export").status_code == 422
    assert project.dispatch(args) != 0
    captured = capsys.readouterr()
    assert not captured.out and "Filed review changed" in captured.err
    assert save_briefing(job, "first", "Filed reply", 1_765_000_000_000) is None


def test_cardless_replay_review_checks_original_measurements(client, tmp_path):
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.research_lab_tool import ResearchLabTool

    pid = _project(client)
    source = tmp_path / "runs" / "agent-run"
    (source / "artifacts").mkdir(parents=True)
    state = service.run("replay", {"run_dir": source.name, "case_ids": ["research.no_trades.v1"]})
    assert state["status"] == "completed", state
    spec = {"id": pid, "runs": [{"study_id": state["id"], "report_sha256": state["report_sha256"]}]}
    linked = client.post("/api/projects/links", json=spec)
    assert linked.is_success, linked.text
    job = ScheduledResearchJob(id="replay", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "review-replay", "Review", 1_765_000_000_000)

    def check():
        detail = client.get(f"/api/projects/notes/{note}").json()
        link, = detail["note"]["review_links"]
        assert link["replay_sha256"] == state["result"]["replay_sha256"]
        assert link["replay_files"] == 1
        return detail["review_checks"][link["edge_id"]]["status"]

    assert check() == "matches"
    task = source / "artifacts/task_result.json"
    task.write_text('{"trade_count":0,"win_rate":null}')
    assert check() == "unavailable"
    assert client.post("/api/projects/links", json=spec).is_error
    path = "/api/research-lab/jobs/" + state["id"]
    assert client.get(path).json()["source_check"]["status"] == "unavailable"
    assert client.get(path + "/report").json() == json.loads(json.dumps(state["result"]))
    reply = ResearchLabTool().execute(action="show", request={"job_id": state["id"]})
    assert json.loads(reply)["source_check"]["status"] == "unavailable"
    task.unlink()
    assert check() == "matches"


def test_factor_audit_rechecks_definitions_and_preserves_filed_review(client, monkeypatch):
    from src.factors.registry import Registry
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.research_lab_tool import ResearchLabTool

    pid = _project(client)
    state = service.run("factor_audit", {"alpha_ids": ["alpha101_001"]})
    assert state["status"] == "completed", state.get("error")
    spec = {"id": pid, "runs": [{"study_id": state["id"], "report_sha256": state["report_sha256"]}]}
    linked = client.post("/api/projects/links", json=spec)
    assert linked.is_success, linked.text
    job = ScheduledResearchJob(id="audit", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "review-audit", "Review", 1_765_000_000_000)
    path = "/api/research-lab/jobs/" + state["id"]
    url = f"/api/projects/notes/{note}"
    filed = client.get(url).json()
    link, = filed["note"]["review_links"]
    assert link["audit_sha256"] == state["result"]["audit_sha256"]
    assert link["audit_files"] == 5
    assert filed["review_checks"][link["edge_id"]]["status"] == "matches"
    assert client.get(path).json()["source_check"] == {"status": "verified", "checked_files": 5}

    get_source = Registry.get_source
    with monkeypatch.context() as changed:
        changed.setattr(Registry, "get_source", lambda registry, name: get_source(registry, name) + "\n# edited")
        reviewed = client.get(url).json()
        assert reviewed["note"] == filed["note"]
        assert reviewed["review_checks"][link["edge_id"]]["status"] == "unavailable"
        assert client.post("/api/projects/links", json=spec).is_error
        assert client.get(path).json()["source_check"]["status"] == "unavailable"
        assert client.get(path + "/report").json() == state["result"]
        tool = ResearchLabTool()
        query = dict(job_id=state["id"])
        assert json.loads(tool.execute(action="show", request=query))["source_check"]["status"] == "unavailable"
        query["report_sha256"] = state["report_sha256"]
        assert json.loads(tool.execute(action="show", request=query))["status"] == "error"
    assert client.get(url).json()["review_checks"][link["edge_id"]]["status"] == "matches"


def test_scheduled_review_distinguishes_idea_edits_from_lab_changes(client, tmp_path, capsys):
    from cli.commands import project
    from cli.commands.parser import build_parser
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.project_tool import ProjectTool

    pid = _project(client)
    idea = client.post(f"/api/projects/{pid}/ideas", json={
        "kind": "hypothesis", "title": "Breakout", "thesis": "Private premise", "stage": "exploring",
    }).json()["idea"]["idea_id"]
    source = tmp_path / "runs" / "baseline"
    (source / "artifacts").mkdir(parents=True)
    study = service.run("replay", {"run_dir": source.name, "case_ids": ["research.no_trades.v1"]})
    for entry in (pid, idea):
        link = client.post("/api/projects/links", json={
            "id": entry, "runs": [{"study_id": study["id"], "report_sha256": study["report_sha256"]}],
        })
        assert link.is_success, link.text
    job = ScheduledResearchJob(id="lab", prompt="review", schedule="60000", project_id=pid)
    job.project_note_id = note = save_briefing(job, "review-a", "First", 1_765_000_000_000)
    url = f"/api/projects/notes/{note}"
    filed = client.get(url).json()
    direct, = [r for r in filed["note"]["review_links"] if "idea_id" in r]
    general, = [r for r in filed["note"]["review_links"] if "idea_id" not in r]
    assert direct["idea_id"] == idea and direct["idea_title"] == "Breakout"
    assert direct["idea_stage"] == "exploring" and len(direct["idea_definition_sha256"]) == 64
    assert "Private premise" not in json.dumps(filed["note"])

    def check():
        result = client.get(url).json()
        assert result["note"] == filed["note"]
        assert result["review_checks"][general["edge_id"]] == {"status": "matches"}
        return result["review_checks"][direct["edge_id"]]

    assert check() == {"status": "matches", "idea_status": "matches"}
    path = f"/api/projects/ideas/{idea}"
    assert client.patch(path, json={"title": "Renamed", "stage": "testing"}).is_success
    assert check() == {"status": "matches", "idea_status": "matches", "current_stage": "testing"}
    assert client.patch(path, json={"thesis": "Different premise"}).is_success
    assert check() == {"status": "matches", "idea_status": "changed", "current_stage": "testing"}
    result = json.loads(ProjectTool().execute(action="get", id=note))
    assert result["review_checks"][direct["edge_id"]] == check()
    assert save_briefing(job, "review-b", "Second", 1_765_100_000_000) == note
    latest = client.get(url).json()
    assert latest["review_checks"][direct["edge_id"]] == {"status": "matches", "idea_status": "matches"}
    old = shared.get_store().revisions(note)[0]
    old_url = f"/api/projects/notes/{old.filed_reference}"
    checks = client.get(old_url).json()["review_checks"]
    assert checks[direct["edge_id"]]["idea_status"] == "changed"
    capsys.readouterr()
    assert project.dispatch(build_parser().parse_args(["project", "show", old.filed_reference])) == 0
    assert json.loads(capsys.readouterr().out)["review_checks"] == checks
    for fmt in ("markdown", "json"):
        content = client.get(old_url + "/export?format=" + fmt).json()["export"]["content"]
        assert direct["idea_definition_sha256"] in content and "Breakout" in content
        assert "Private premise" not in content and "Different premise" not in content
    shared.get_store().find_idea_path(idea).write_text("broken")
    assert client.get(old_url).json()["review_checks"][direct["edge_id"]] == {
        "status": "matches", "idea_status": "unavailable",
    }


def test_review_checks_original_investigation_after_note_edit_and_receipt_change(client, capsys):
    from cli.commands import project as project_cli
    from cli.commands.parser import build_parser
    from src.projects.scheduled import file_briefing
    from src.scheduled_research.models import ScheduledResearchJob
    from src.scheduling import inbox
    from src.tools.project_tool import ProjectTool

    pid = _project(client)
    ticket = inbox.submit(inbox.Request(
        kind="agent", symbol="AAPL.US", objective="Explain the move", start="2026-10-01", end="2026-11-30",
    ))
    _complete_manual_investigation(ticket)
    linked, = client.post("/api/projects/links", json={"id": pid, "runs": [{"investigation_id": ticket}]}).json()["linked"]
    project = json.loads(ProjectTool().execute(action="get", id=pid))
    note = linked["note_id"]
    assert project["notes"][0]["investigation_revision"] == linked["project_revision"]
    job = ScheduledResearchJob(id="review", prompt="Review", schedule="60000", project_id=pid)
    filed = file_briefing(job, "first", "Initial review", 1_765_000_000_000)
    url = "/api/projects/notes/" + filed.filed_reference
    assert client.get(url).json()["review_checks"][note]["status"] == "matches"
    assert client.post("/api/projects/notes/" + note + "/revisions", json={
        "body": "Owner correction", "data_as_of": "2026-12-15",
    }).status_code == 201
    detail = client.get(url).json()
    assert detail["note"]["review_links"][0]["project_revision"] == linked["project_revision"]
    assert detail["review_checks"][note] == {"status": "matches", "current_status": "matches", "newer_revision": True}
    sibling = shared.get_store()._note_dir(pid, note) / "r0002.md"
    saved = sibling.read_bytes()
    sibling.write_bytes(saved + b"altered")
    assert client.get(url).json()["review_checks"][note] == {
        "status": "matches", "current_status": "matches", "revision_history_incomplete": True,
    }
    sibling.write_bytes(saved)
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET result=? WHERE id=?", (json.dumps({"summary": "new result"}), ticket))
    check = json.loads(ProjectTool().execute(action="get", id=filed.filed_reference))["review_checks"][note]
    assert check["status"] == "changed" and check["newer_revision"]
    capsys.readouterr()
    assert project_cli.dispatch(build_parser().parse_args(["project", "show", filed.filed_reference])) == 0
    assert json.loads(capsys.readouterr().out)["review_checks"][note] == check


def test_project_cannot_adopt_relabelled_study_even_on_first_link(client):
    from src.research_lab import service
    from src.research_lab.provenance import request_hash

    pid = _project(client)
    state = service.run("factor_audit", {"alpha_ids": ["alpha101_001"]})
    assert state["status"] == "completed"
    key = state["id"]
    path = service.job_root(key) / "study.json"
    original = path.read_bytes()
    state["request"]["alpha_ids"].append("alpha101_001")
    state["input_hashes"]["request_sha256"] = request_hash(state)
    service._write(path, state)
    spec = {"id": pid, "runs": [{"study_id": key, "report_sha256": state["report_sha256"]}]}
    assert client.post("/api/projects/links", json=spec).is_error
    assert not client.get(f"/api/projects/{pid}").json()["research"]
    path.write_bytes(original)
    assert client.post("/api/projects/links", json=spec).is_success
    assert client.get(f"/api/projects/{pid}").json()["research"][0]["available"]


def test_personal_backtest_link_keeps_the_original_evidence(client, tmp_path):
    from hashlib import sha256
    from src.paper.ledger import encode
    from src.personal.experiment import _publish_card, _build_card

    pid = _project(client)
    root = tmp_path / "runs" / ("personal-" + "b" * 32)
    out = root / "artifacts"
    out.mkdir(parents=True)
    (root / "code").mkdir()
    (root / "code/signal_engine.py").write_text("# simulated strategy")
    config = encode(dict(initial_cash=100, codes=["SPY.US"], benchmark="SPY.US",
                         evaluation_start_date="2026-01-05", end_date="2026-01-06"))
    (root / "config.json").write_text(config)
    (out / "equity.csv").write_text(
        "timestamp,equity,drawdown,benchmark_open,benchmark_close\n2026-01-05,100,0,20,21\n2026-01-06,100,0,21,22\n")
    (out / "fills.jsonl").write_text("")
    (out / "skipped.json").write_text("[]")
    (out / "corporate_actions.json").write_text("{}")
    report = dict(run_id=root.name, execution="native_ledger", market="us", benchmark="SPY.US",
                  start="2026-01-05", end="2026-01-06", sessions=2, derived=False,
                  periods=[dict(quarter="2026Q1", bars=2, market_return=0.1, **{"return": 0})],
                  configuration=sha256(config.encode()).hexdigest(),
                  metrics=dict(total_return=0, max_drawdown=0, fees=0, gross_turnover=0, total_trades=0))
    validation = out / "personal_validation.json"
    validation.write_text(encode(report))
    pin = _publish_card(root, report)
    card = root / "run_card.json"
    original = card.read_bytes()

    def link(digest):
        return client.post("/api/projects/links", json={"id": pid, "runs": [
            {"run_id": root.name, "report_sha256": digest}]})

    def current():
        row, = client.get(f"/api/projects/{pid}").json()["research"]
        assert row["report_sha256"] == pin and row["run_id"] == root.name
        return row["available"]

    assert link(pin).is_success and current()
    report["periods"][0]["market_return"] = 0.9
    validation.write_text(encode(report))
    card.write_text(encode(_build_card(root, report)))
    assert not current()
    assert link(sha256(card.read_bytes()).hexdigest()).is_error
    assert client.get(f"/runs/{root.name}").status_code == 409
    card.write_bytes(original)
    assert not current()
    report["periods"][0]["market_return"] = 0.1
    validation.write_text(encode(report))
    assert current()


@pytest.mark.parametrize("relative", ["artifacts/task_result.json", "state.json", "req.json"])
def test_same_run_redirect_cannot_reverify_a_filed_replay(client, tmp_path, relative):
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob

    pid = _project(client)
    source = tmp_path / "runs" / "replayed"
    (source / "artifacts").mkdir(parents=True)
    (source / "artifacts/task_result.json").write_text('{"trade_count":0,"win_rate":null}')
    (source / "state.json").write_text('{"status":"success"}')
    (source / "req.json").write_text('{"prompt":"fixture"}')
    request = {"run_dir": source.name, "case_ids": ["research.no_trades.v1"]}
    state = service.run("replay", request)
    spec = {"id": pid, "runs": [{"study_id": state["id"], "report_sha256": state["report_sha256"]}]}
    assert client.post("/api/projects/links", json=spec).is_success
    job = ScheduledResearchJob(id="replay", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "review-redirect", "Review", 1_765_000_000_000)
    path = "/api/research-lab/jobs/" + state["id"]
    detail = f"/api/projects/notes/{note}"
    original = client.get(detail).json()
    edge = original["note"]["review_links"][0]["edge_id"]
    assert original["review_checks"][edge]["status"] == "matches"
    archived = client.get(path + "/report").content
    file = source / relative
    copied = source / "copy.json"
    file.rename(copied)
    file.symlink_to(copied)
    changed = client.get(detail).json()
    assert changed["note"] == original["note"]
    assert changed["review_checks"][edge]["status"] == "unavailable"
    assert client.get(path).json()["source_check"]["status"] == "unavailable"
    assert client.get(path + "/report").content == archived
    assert client.post("/api/projects/links", json=spec).is_error
    with pytest.raises(ValueError, match="Replay inputs"):
        service.review_job(state["id"], state["report_sha256"])
    file.unlink()
    copied.rename(file)
    assert client.get(detail).json()["review_checks"][edge]["status"] == "matches"


def test_research_cross_surface(client):
    import mcp_server
    pid = _project(client)
    idea = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "Revisions"}).json()["idea"]
    key = idea["idea_id"]
    path = f"/api/projects/ideas/{key}/research"
    config = dict(schema="data-coverage/v1", input=dict(market="us", symbol="X", source="local",
        start="2026-01-05", end="2026-01-05", observed=["2026-01-05"]))
    pin = client.post(path, json=config).json()["revision"]
    result = json.loads(mcp_server.project(action="research", id=key))
    assert result["documents"][0]["revision"] == pin
    config["input"]["observed"] = []
    second = json.loads(mcp_server.project_write(action="research", id=key, config=config))
    assert second["status"] == "ok"
    selected = client.get(path, params={"query": pin}).json()["documents"]
    assert [item["revision"] for item in selected] == [pin]
    assert client.get(path, params={"query": "audit:" + pin}).status_code == 422
    docs = client.get(path).json()["documents"]
    assert len(docs) == 2 and not docs[0]["document"]["result"]["comparable"]
    assert client.post(path, json={"schema":"data-coverage/v1","input":{}}).status_code == 422


def test_desk_offline_packet_round_trip(client):
    pid = _project(client)
    idea = client.post(f"/api/projects/{pid}/ideas", json={"kind": "hypothesis", "title": "Audit"}).json()["idea"]
    path = f"/api/projects/ideas/{idea['idea_id']}/research"
    config = dict(schema="desk-comparison/v1", input={})
    reply = client.post(path, json=config)
    assert reply.status_code == 200, reply.text
    catalog = reply.json()["document"]["result"]
    key = catalog["tasks"][0]
    assert len(catalog["tasks"]) == 12
    config["input"][key["task"]] = {arm: dict(
        receipt=dict(task_sha256=key["task_sha256"], roles=roles, model="control", usd=.1, seconds=12),
        answer=dict(answer=-2.87232)
    ) for arm, roles in catalog["arms"].items()}
    scored = client.post(path, json=config)
    assert scored.status_code == 200, scored.text
    assert scored.json()["document"]["result"]["summary"]["single"]["correct"] == 1
