"""POSIX permission and durability tests for the onboarding ``.env.partial``.

``.env.partial`` holds half-entered onboarding answers, which include API keys,
so it must never be world-readable and must never be destroyed by a failed
write — it exists precisely to survive a crash mid-onboarding.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from cli import onboard
from src.config import dotenv
from tests.module_os_helpers import patch_module_os

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX file modes are not meaningful on Windows"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    """Point ``Path.home()`` at a temp dir so no real ~/.vibe-trading is touched."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    assert onboard._env_dir() == home / ".vibe-trading"
    return home


def test_new_partial_is_owner_only(fake_home):
    onboard._save_partial({"TUSHARE_TOKEN": "secret-token"})

    partial = onboard._partial_path()
    assert partial.read_text(encoding="utf-8") == "TUSHARE_TOKEN=secret-token\n"
    assert _mode(partial) == 0o600


def test_pre_existing_world_readable_partial_is_tightened(fake_home):
    partial = onboard._partial_path()
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_text("TUSHARE_TOKEN=leaked\n", encoding="utf-8")
    partial.chmod(0o644)

    onboard._save_partial({"TUSHARE_TOKEN": "rotated"})

    assert partial.read_text(encoding="utf-8") == "TUSHARE_TOKEN=rotated\n"
    assert _mode(partial) == 0o600


def test_failed_write_preserves_the_previous_partial(fake_home, monkeypatch):
    onboard._save_partial({"TUSHARE_TOKEN": "first-answer"})
    partial = onboard._partial_path()

    def explode(*args, **kwargs):
        raise OSError(28, "No space left on device")

    patch_module_os(monkeypatch, dotenv, fdopen=explode)
    onboard._save_partial({"TUSHARE_TOKEN": "second-answer"})

    # The recovery state survives: a failed save must not leave the user with
    # nothing, which is what unlinking or truncating the destination would do.
    assert partial.read_text(encoding="utf-8") == "TUSHARE_TOKEN=first-answer\n"
    assert _mode(partial) == 0o600
    # A half-written temp file must not be left behind either — it would hold the
    # same secrets under a name nothing ever cleans up.
    assert [p.name for p in onboard._env_dir().iterdir()] == [".env.partial"]


def test_no_temp_files_are_left_behind(fake_home):
    onboard._save_partial({"TUSHARE_TOKEN": "a"})
    onboard._save_partial({"TUSHARE_TOKEN": "b"})

    assert [p.name for p in onboard._env_dir().iterdir()] == [".env.partial"]


def test_finalize_removes_the_partial_and_writes_owner_only_env(fake_home):
    onboard._save_partial({"TUSHARE_TOKEN": "draft"})

    onboard._env_path().write_text("LANGCHAIN_REASONING_EFFORT=high\n")
    env_path = onboard._finalize({"TUSHARE_TOKEN": "final"})

    assert dotenv._read_env_values(env_path) == {"TUSHARE_TOKEN": "final"}
    assert _mode(env_path) == 0o600
    assert not onboard._partial_path().exists()
    assert [p.name for p in onboard._env_dir().iterdir()] == [".env"]


def test_cancel_discards_entered_secret(fake_home, monkeypatch):
    answers = iter(["openai", "gpt-5.5", onboard.CANCEL])
    monkeypatch.setattr(onboard, "_select_with_back", lambda *a, **kw: next(answers))
    monkeypatch.setattr(onboard, "_prompt_secret", lambda *a, **kw: "sk-synthetic-entry")
    assert onboard.run_onboarding() is None
    assert not onboard._partial_path().exists()
    assert not onboard._env_path().exists()


def test_first_chat_with_data_only_and_provider_backtracking(fake_home, monkeypatch):
    import importlib
    from unittest.mock import patch

    cli = importlib.import_module("cli.main")
    monkeypatch.setattr(cli, "_ENV_PATH", onboard._env_path())
    onboard._env_dir().mkdir()
    onboard._env_path().write_text("TUSHARE_TOKEN=test-token\n")
    answers = iter(["openai", "gpt-5.5", onboard.BACK, onboard.BACK, "ollama", "local",
                    onboard.BACK, "local", "2400", "__skip__", "__skip__"])
    secrets = iter(["sk-synthetic-entry", onboard.BACK])
    monkeypatch.setattr(onboard, "_select_with_back", lambda *a, **kw: next(answers))
    monkeypatch.setattr(onboard, "_prompt_secret", lambda *a, **kw: next(secrets))
    with patch.dict(os.environ):
        for name in ("LANGCHAIN_PROVIDER", "LANGCHAIN_MODEL_NAME", "OPENAI_MODEL"):
            os.environ.pop(name, None)
        os.environ["TUSHARE_TOKEN"] = "synthetic-external"
        assert cli._maybe_run_onboarding()
        assert os.environ["TUSHARE_TOKEN"] == "synthetic-external"
        assert os.environ["LANGCHAIN_PROVIDER"] == "ollama"
    values = dotenv._read_env_values(onboard._env_path())
    assert values["TUSHARE_TOKEN"] == "test-token"
    assert values["TIMEOUT_SECONDS"] == "2400"
    assert "OPENAI_API_KEY" not in values and "OPENAI_BASE_URL" not in values
    assert not onboard._partial_path().exists()


def test_first_chat_keeps_legacy_connection_with_its_provider(fake_home, monkeypatch):
    from unittest.mock import patch

    onboard._env_dir().mkdir()
    onboard._env_path().write_text(
        "LANGCHAIN_PROVIDER=deepseek\nOPENAI_API_KEY=synthetic\nOPENAI_BASE_URL=https://legacy.invalid/v1\n"
    )
    with patch.dict(os.environ, {"HOME": str(Path.home())}, clear=True):
        onboard._finalize({"LANGCHAIN_PROVIDER": "ollama", "LANGCHAIN_MODEL_NAME": "local"}, merge=True)
        saved = dotenv._read_env_values(onboard._env_path())
        for values in (os.environ, saved):
            assert values["DEEPSEEK_API_KEY"] == "synthetic"
            assert values["DEEPSEEK_BASE_URL"] == "https://legacy.invalid/v1"
            assert not values.get("OPENAI_API_KEY") and not values.get("OPENAI_BASE_URL")


@pytest.mark.parametrize("previous,expected", [("persistent", ""), ("high", "high")])
def test_wizard_keeps_only_supported_reasoning_effort(fake_home, monkeypatch, previous, expected):
    from unittest.mock import patch

    onboard._env_dir().mkdir()
    onboard._env_path().write_text(
        "LANGCHAIN_PROVIDER=openai-codex\nLANGCHAIN_MODEL_NAME=gpt-5.5\n"
        f"LANGCHAIN_REASONING_EFFORT={previous}\n"
    )
    answers = iter(["openai", "gpt-5.5", "2400", "__skip__", "__skip__"])
    monkeypatch.setattr(onboard, "_select_with_back", lambda *a, **kw: next(answers))
    monkeypatch.setattr(onboard, "_prompt_secret", lambda *a, **kw: "sk-synthetic-entry")
    with patch.dict(os.environ, {"LANGCHAIN_REASONING_EFFORT": previous}):
        assert onboard.run_onboarding()
        assert os.environ.get("LANGCHAIN_REASONING_EFFORT", "") == expected
        saved = dotenv._read_env_values(onboard._env_path())
        assert saved.get("LANGCHAIN_REASONING_EFFORT", "") == expected
