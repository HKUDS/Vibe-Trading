"""Fixtures for the project-store tests: an isolated runtime root and store."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.projects import ProjectStore


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the runtime root at a temporary directory."""
    root = tmp_path / "vt-home"
    root.mkdir()
    monkeypatch.setenv("VIBE_TRADING_HOME", str(root))
    return root


@pytest.fixture()
def store(home: Path):
    """A project store under the temporary runtime root."""
    s = ProjectStore()
    yield s
    s.close()


@pytest.fixture()
def project(store: ProjectStore):
    """One project to write into."""
    return store.create_project("NVDA research", "Is NVDA's margin durable?")
