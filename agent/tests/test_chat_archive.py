"""Check archive membership against disk, the HTTP API, desktop preview and CLI."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cli.commands import common, sessions
from src.api.desktop_history import _read_preview
from src.api.security import require_auth
from src.api.session_actions import register_session_actions
from src.api.session_reads import register_session_reads
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.session.events import EventBus
from src.session.service import SessionService
from src.session.store import SessionStore


def test_archive_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr("src.config.dotenv.ENV_CANDIDATES", [])
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "test-chat")
    root = tmp_path / "sessions"
    monkeypatch.setattr(common, "SESSIONS_DIR", root)
    service = SessionService(SessionStore(root), EventBus(), tmp_path / "runs",
                             policy=ToolPolicy.from_config(get_env_config()))
    first = service.create_session(title="First").session_id
    sid = service.create_session(title="Keep this").session_id
    service.store.thread_log(sid).append("turn_start", "one", prompt="hello")
    thread = service.store.thread_path(sid)
    before = thread.read_bytes()
    host = SimpleNamespace(require_auth=require_auth, require_event_stream_auth=require_auth,
                           _validate_path_param=lambda *_: None, _get_session_service=lambda: service)
    app = FastAPI()
    register_session_reads(app, host)
    register_session_actions(app, host)
    path = f"/sessions/{sid}/archive?archived=true"
    with TestClient(app, client=("192.0.2.1", 50000)) as client:
        assert client.put(path).status_code == 401
        client.headers["Authorization"] = "Bearer test-chat"
        service._reserve_session(sid)
        try:
            assert client.put(path).status_code == 409
        finally:
            service._release_session(sid)
        pin = f"/sessions/{first}/pin?pinned="
        modified = service.get_session(first).updated_at
        assert client.put(pin + "true").json()["pinned_at"]
        assert client.get("/sessions?limit=1").json()[0]["session_id"] == first
        assert _read_preview()[0]["pinned_at"]
        assert SessionStore(root).get_session(first).updated_at == modified
        assert client.put(pin + "false").json()["pinned_at"] is None
        assert client.get("/sessions?limit=1").json()[0]["session_id"] == sid
        assert client.put(f"/sessions/{sid}/pin?pinned=true").status_code == 200
        assert client.put(path).json()["status"] == "archived"
        assert client.put(f"/sessions/{sid}/pin?pinned=true").status_code == 409
        assert service.get_session(sid).pinned_at is None
        assert client.get("/sessions?limit=1").json()[0]["session_id"] == first
        assert [x["session_id"] for x in _read_preview()] == [first]
        assert client.get("/sessions?archived=true").json()[0]["session_id"] == sid
        assert client.get("/sessions?archived=true&offset=1").json() == []
        assert client.get(f"/sessions/{sid}").json()["title"] == "Keep this"
        assert client.put(f"/sessions/{sid}/archive?archived=false").json()["status"] == "active"
        assert client.get("/sessions").json()[0]["session_id"] == sid
        assert client.get("/sessions?archived=true").json() == []
    assert sessions.cmd_archive(sid, True) == 0
    assert SessionStore(root).get_session(sid).status == "archived"
    assert sessions.cmd_archive(sid, False) == 0
    assert thread.read_bytes() == before


def test_archive_pages_do_not_displace_recent_chats(tmp_path):
    from src.session.models import Session, SessionStatus

    store = SessionStore(tmp_path)
    for index in range(105):
        store.create_session(Session(
            session_id=f"item-{index}",
            updated_at=f"2026-12-01T{index // 60:02d}:{index % 60:02d}:00Z",
            status=SessionStatus.ARCHIVED if index >= 50 else SessionStatus.ACTIVE,
        ))
    recent = store.list_sessions()
    assert len(recent) == 50 and recent[0].session_id == "item-49"
    assert len(store.list_sessions(archived=True, offset=50)) == 5
    assert len(store.list_sessions(limit=200, archived=None)) == 105
    assert store.is_archived("item-104")
    assert not store.is_archived("item-49")
