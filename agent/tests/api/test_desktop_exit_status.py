"""Exit checks exercise the same activity records that own shutdown."""

from types import SimpleNamespace
import threading

from fastapi.testclient import TestClient

import api_server
from src.api import state
from src.scheduled_research import store as scheduled


def test_exit_status(tmp_path, monkeypatch):
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    monkeypatch.setattr(api_server, "_scheduled_research_scheduler_enabled", lambda: False)
    monkeypatch.setattr(api_server, "_runner_tasks", {})
    monkeypatch.setattr(state, "_session_service", None)

    def inspect():
        response = client.get("/system/exit-status")
        assert response.status_code == 200
        return response.json()

    assert inspect() == {"busy": False, "live": False}
    assert state._session_service is None
    service = SimpleNamespace(
        store=SimpleNamespace(base_dir=tmp_path), _inflight_lock=threading.Lock(), _inflight=set(),
        _active_loops={}, _wake_timers={}, _active_tasks={}, _background_handles={},
    )
    monkeypatch.setattr(state, "_session_service", service)
    service._inflight.add("session")
    assert inspect()["busy"]
    service._inflight.clear()
    service._background_handles["session"] = SimpleNamespace(active_tools=lambda: ["backtest"])
    assert inspect()["busy"]
    service._background_handles.clear()
    (tmp_path / "session").mkdir()
    queued = tmp_path / "session/pending_inputs.json"
    queued.write_text("[]")
    assert inspect()["busy"]
    queued.unlink()
    assert not inspect()["busy"]
    api_server._runner_tasks["broker"] = SimpleNamespace(done=lambda: False)
    assert inspect() == {"busy": False, "live": True}
    monkeypatch.setattr(api_server, "_scheduled_research_scheduler_enabled", lambda: True)
    job = SimpleNamespace(status=SimpleNamespace(value="pending"))
    monkeypatch.setattr(scheduled, "default_store", lambda: SimpleNamespace(load=lambda: {"job": job}))
    assert inspect()["busy"]
