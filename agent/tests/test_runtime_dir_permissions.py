"""The CLI startup paths must create the runtime root owner-only.

``~/.vibe-trading`` holds API keys, prompt history and session transcripts. The
mode requested at creation is checked on every platform; the resulting mode is
only meaningful on POSIX.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli import input as cli_input
from cli import onboard
from src.config.paths import get_runtime_root
from src.desk import migrate, presets


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """Return a runtime root that does not exist yet, under a temporary home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    runtime_root = tmp_path / ".vibe-trading"
    monkeypatch.setattr(presets, "USER_PRESETS_DIR", runtime_root / "swarm" / "presets")
    # A real prompt session needs a console, which CI does not have.
    monkeypatch.setattr(cli_input, "_VibePromptSession", lambda **kwargs: SimpleNamespace(**kwargs))
    assert get_runtime_root() == onboard._env_dir() == runtime_root
    assert not runtime_root.exists()
    return runtime_root


@pytest.fixture
def created_modes(root, monkeypatch) -> list[int]:
    """Record the mode of each ``mkdir`` that creates the root, including implicit parent creation."""
    modes: list[int] = []
    real_mkdir = Path.mkdir

    def recording_mkdir(self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        existed = self.exists()
        real_mkdir(self, mode, parents, exist_ok)
        # With parents=True, a missing parent is created by a nested call, so
        # only the call that made the root itself may be recorded.
        if self == root and not existed:
            modes.append(mode)

    monkeypatch.setattr(Path, "mkdir", recording_mkdir)
    return modes


CREATORS = pytest.mark.parametrize(
    "create",
    [
        pytest.param(lambda: onboard._save_partial({"TUSHARE_TOKEN": "synthetic"}), id="onboarding"),
        pytest.param(lambda: cli_input.make_session(), id="prompt-history"),
        pytest.param(lambda: migrate.ensure_user_presets_migrated(), id="startup-preset-migration"),
    ],
)


@CREATORS
def test_new_runtime_root_is_requested_owner_only(root, created_modes, create):
    create()

    assert root.is_dir()
    assert created_modes == [0o700]


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not meaningful on Windows")
@CREATORS
def test_new_runtime_root_is_owner_only_on_disk(root, create):
    previous = os.umask(0o022)
    try:
        create()
    finally:
        os.umask(previous)

    assert stat.S_IMODE(root.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not meaningful on Windows")
@CREATORS
def test_existing_runtime_root_mode_is_left_alone(root, create):
    root.mkdir()
    root.chmod(0o755)

    create()

    assert stat.S_IMODE(root.stat().st_mode) == 0o755
