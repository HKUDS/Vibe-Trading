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
