"""The web shell reads the existing index through the normal auth boundary."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.security import require_auth
from src.api.session_reads import register_session_reads
from src.session.search import SessionSearchIndex


@pytest.fixture
def search_api(tmp_path, monkeypatch):
    """Serve real indexed messages without starting an agent."""
    index = SessionSearchIndex(tmp_path / "search.db")

    for number in range(3):
        sid = f"session-{number}"
        index.index_session(sid, f"Research {number}")
        index.index_message(sid, "user", "贵州茅台 valuation")
    monkeypatch.setattr("src.session.search.get_shared_index", lambda: index)
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "shell-test-key")
    host = SimpleNamespace(require_auth=require_auth, require_event_stream_auth=require_auth)
    app = FastAPI()
    register_session_reads(app, host)
    with TestClient(app, client=("192.0.2.1", 50000)) as client:
        yield client, index
    index.close()


def test_search_requires_auth_before_reading_index(search_api, monkeypatch):
    client, index = search_api
    calls = []
    monkeypatch.setattr(index, "search", lambda *args, **kwargs: calls.append(args) or [])
    for headers in [{}, {"Authorization": "Bearer wrong"}]:
        assert client.post("/api/sessions/search", json={"q": "valuation"}, headers=headers).status_code == 401
    assert calls == []


def test_authenticated_search_is_read_only_bounded_and_omits_message_bodies(search_api):
    client, index = search_api
    connection = index._get_conn()
    changes = connection.total_changes
    response = client.post("/api/sessions/search", json={"q": "贵州茅台", "limit": 2}, headers={"Authorization": "Bearer shell-test-key"})
    assert response.status_code == 200
    assert len(response.json()) == 2
    assert all(set(item) == {"session_id", "title"} for item in response.json())
    assert all(item["title"].startswith("Research") for item in response.json())
    assert connection.total_changes == changes
    assert client.get("/api/sessions/search", headers={"Authorization": "Bearer shell-test-key"}).status_code == 405


@pytest.mark.parametrize("query", [{"q": ""}, {"q": "x", "limit": 0}, {"q": "x", "limit": 51}, {"q": "x" * 501}])
def test_search_validates_resource_bounds(search_api, query):
    client, _ = search_api
    assert client.post("/api/sessions/search", json=query, headers={"Authorization": "Bearer shell-test-key"}).status_code == 422
