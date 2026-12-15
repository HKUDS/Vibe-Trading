"""Shared temporary Desk run storage."""


import pytest

import api_server
import src.api.swarm_routes as swarm_routes
from src.run_store.store import SwarmStore


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Use temporary HOME and a real store for both Desk and its Swarm readers."""
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setattr(api_server, "_API_KEY", "")
    store = SwarmStore(tmp_path / ".vibe-trading" / "swarm" / "runs")
    monkeypatch.setattr(swarm_routes, "_get_swarm_store", lambda: store)
    return store
