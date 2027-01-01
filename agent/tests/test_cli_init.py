from __future__ import annotations

import cli.commands.common as _cmd_common
import cli.commands.setup_memory as _cmd_setup_memory

from pathlib import Path
from unittest.mock import patch



def _provider_choice_number(provider: str) -> int:
    """Return the rendered one-based menu number for a provider."""
    return next(
        index
        for index, choice in enumerate(_cmd_common._PROVIDER_CHOICES, start=1)
        if choice["provider"] == provider
    )


class TestCliInit:
    def test_render_env_content_openrouter(self) -> None:
        content = _cmd_common._render_env_content(
            {
                "LANGCHAIN_TEMPERATURE": "0.0",
                "LANGCHAIN_PROVIDER": "openrouter",
                "OPENROUTER_API_KEY": "sk-or-test",
                "OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
                "LANGCHAIN_MODEL_NAME": "deepseek/deepseek-v4-pro",
                "TIMEOUT_SECONDS": "120",
                "MAX_RETRIES": "2",
                "TUSHARE_TOKEN": "ts-token",
            }
        )

        assert "LANGCHAIN_PROVIDER=openrouter" in content
        assert "OPENROUTER_API_KEY=sk-or-test" in content
        assert "OPENROUTER_BASE_URL=https://openrouter.ai/api/v1" in content
        assert "LANGCHAIN_MODEL_NAME=deepseek/deepseek-v4-pro" in content
        assert "TUSHARE_TOKEN=ts-token" in content
        assert "TIMEOUT_SECONDS=120" in content
        assert "MAX_RETRIES=2" in content

    def test_render_env_content_gemini(self) -> None:
        content = _cmd_common._render_env_content(
            {
                "LANGCHAIN_TEMPERATURE": "0.0",
                "LANGCHAIN_PROVIDER": "gemini",
                "GEMINI_API_KEY": "gem-key",
                "GEMINI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
                "LANGCHAIN_MODEL_NAME": "gemini-3.5-flash",
                "TIMEOUT_SECONDS": "120",
                "MAX_RETRIES": "2",
            }
        )

        assert "LANGCHAIN_PROVIDER=gemini" in content
        assert "GEMINI_API_KEY=gem-key" in content
        assert "GEMINI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/" in content
        assert "LANGCHAIN_MODEL_NAME=gemini-3.5-flash" in content

    def test_validate_api_key_prefix(self) -> None:
        assert _cmd_setup_memory._validate_api_key("sk-or-abc", "sk-or-") is True
        assert _cmd_setup_memory._validate_api_key("bad-key", "sk-or-") is False
        assert _cmd_setup_memory._validate_api_key("anything", None) is True

    def test_cmd_init_writes_agent_env_for_openrouter(self, tmp_path: Path) -> None:
        env_path = tmp_path / ".env"

        with patch.object(_cmd_common, "_INIT_ENV_PATH", env_path), \
             patch.object(_cmd_common.IntPrompt, "ask", return_value=1), \
             patch.object(
                 _cmd_common.Prompt,
                 "ask",
                 side_effect=[
                     "sk-or-test-key",
                     "https://openrouter.ai/api/v1",
                     "deepseek/deepseek-v4-pro",
                     "ts-token",
                 ],
             ):
            result = _cmd_setup_memory.cmd_init()

        assert result == 0
        content = env_path.read_text(encoding="utf-8")
        assert "LANGCHAIN_PROVIDER=openrouter" in content
        assert "OPENROUTER_API_KEY=sk-or-test-key" in content
        assert "OPENROUTER_BASE_URL=https://openrouter.ai/api/v1" in content
        assert "LANGCHAIN_MODEL_NAME=deepseek/deepseek-v4-pro" in content
        assert "TUSHARE_TOKEN=ts-token" in content

    def test_cmd_init_ollama_skips_api_key(self, tmp_path: Path) -> None:
        env_path = tmp_path / ".env"

        env_path.write_text("OPENROUTER_API_KEY=old-key\nLANGCHAIN_REASONING_EFFORT=high\n")

        with patch.object(_cmd_common, "_INIT_ENV_PATH", env_path), \
             patch.object(_cmd_common.Confirm, "ask", return_value=True), \
             patch.object(
                 _cmd_common.IntPrompt,
                 "ask",
                 return_value=_provider_choice_number("ollama"),
             ), \
             patch.object(
                 _cmd_common.Prompt,
                 "ask",
                 side_effect=[
                     "http://localhost:11434",
                     "qwen2.5:32b",
                     "",
                     "",
                 ],
             ):
            result = _cmd_setup_memory.cmd_init()

        assert result == 0
        content = env_path.read_text(encoding="utf-8")
        assert "LANGCHAIN_PROVIDER=ollama" in content
        assert "OLLAMA_BASE_URL=http://localhost:11434" in content
        assert "LANGCHAIN_MODEL_NAME=qwen2.5:32b" in content
        assert "OPENAI_API_KEY=" not in content
        assert "OPENROUTER_API_KEY=" not in content
        assert "LANGCHAIN_REASONING_EFFORT=" not in content

    def test_cmd_init_openai_codex_uses_supported_default_and_oauth(self, tmp_path: Path) -> None:
        env_path = tmp_path / ".env"

        with patch.object(_cmd_common, "_INIT_ENV_PATH", env_path), \
             patch.object(
                 _cmd_common.IntPrompt,
                 "ask",
                 return_value=_provider_choice_number("openai-codex"),
             ), \
             patch.object(
                 _cmd_common.Prompt,
                 "ask",
                 side_effect=[
                     "https://chatgpt.com/backend-api/codex/responses",
                     "openai-codex/gpt-6-sol",
                     "",
                 ],
             ):
            result = _cmd_setup_memory.cmd_init()

        assert result == 0
        content = env_path.read_text(encoding="utf-8")
        assert "LANGCHAIN_PROVIDER=openai-codex" in content
        assert "OPENAI_CODEX_BASE_URL=https://chatgpt.com/backend-api/codex/responses" in content
        assert "LANGCHAIN_MODEL_NAME=openai-codex/gpt-6-sol" in content
        assert "OPENAI_API_KEY=" not in content


def test_init_does_not_write_examples_or_treat_them_as_credentials(tmp_path, monkeypatch):
    from src.providers.selection import LLM_PROVIDER_BY_NAME, credential_status

    path = tmp_path / ".env"
    monkeypatch.setattr(_cmd_common, "_INIT_ENV_PATH", path)
    monkeypatch.setattr(_cmd_common.IntPrompt, "ask", lambda *a, **kw: 1)
    monkeypatch.setattr(_cmd_common.Prompt, "ask", lambda *a, **kw: kw["default"])
    assert _cmd_setup_memory.cmd_init() == 0
    assert not path.exists()
    for option in _cmd_common._PROVIDER_CHOICES:
        if placeholder := option.get("key_placeholder"):
            assert not _cmd_setup_memory._validate_api_key(placeholder, option["key_prefix"])
            assert not credential_status(LLM_PROVIDER_BY_NAME[option["provider"]], placeholder)[0]


def test_both_cli_flows_reject_invalid_header_credentials():
    from cli import onboard

    provider = next(p for p in onboard.PROVIDERS if p.key == "openai")
    for key in ("sk-synthetic key", "sk-synthetic中文"):
        assert onboard._validate_key(provider, key)
        assert not _cmd_setup_memory._validate_api_key(key, "sk-")


def test_init_rejects_non_codex_address_before_saving(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(_cmd_common, "_INIT_ENV_PATH", path)
    monkeypatch.setattr(_cmd_common.IntPrompt, "ask", lambda *a, **kw: _provider_choice_number("openai-codex"))
    monkeypatch.setattr(_cmd_common.Prompt, "ask", lambda *a, **kw: "https://example.invalid/v1")
    assert _cmd_setup_memory.cmd_init() == _cmd_common.EXIT_USAGE_ERROR
    assert not path.exists()


def test_init_hides_every_credential_prompt(tmp_path, monkeypatch):
    hidden: dict[str, bool] = {}
    answers = iter(["sk-or-test-key", "https://openrouter.ai/api/v1", "deepseek/deepseek-v4-pro", "ts-token"])

    def ask(prompt: str, **kwargs) -> str:
        hidden[prompt] = kwargs.get("password", False)
        return next(answers)

    monkeypatch.setattr(_cmd_common, "_INIT_ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(_cmd_common.IntPrompt, "ask", lambda *a, **kw: _provider_choice_number("openrouter"))
    monkeypatch.setattr(_cmd_common.Prompt, "ask", ask)

    assert _cmd_setup_memory.cmd_init() == 0
    assert [prompt for prompt, is_hidden in hidden.items() if is_hidden] == [
        "Enter your Openrouter API key (blank to cancel)",
        "(Optional) Enter Tushare token for China A-share data",
    ]
