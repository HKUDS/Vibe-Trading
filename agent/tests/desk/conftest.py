"""Shared temporary Desk run storage."""

import pytest

import src.api.desk_run_routes as desk_run_routes
from src.run_store.store import SwarmStore
from src.config.accessor import reset_env_config


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Use temporary HOME and a real store for both Desk and its Swarm readers."""
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    store = SwarmStore(tmp_path / ".vibe-trading" / "swarm" / "runs")
    monkeypatch.setattr(desk_run_routes, "_get_run_store", lambda: store)
    return store
