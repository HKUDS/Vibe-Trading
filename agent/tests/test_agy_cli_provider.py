"""Unit tests for the local Antigravity CLI (agy) provider."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.providers.agy_cli import (
    AgyCliLLM,
    _usage,
    child_env,
    get_agy_cli_auth_status,
    resolve_agy_cli,
)
from src.providers.registry import provider_catalog


SAMPLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_quote",
            "description": "Fetch latest quote",
            "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trading_submit_order",
            "description": "Submit a live order",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class _FakeProc:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0, on_call=None):
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._on_call = on_call

    def communicate(self, stdin_text: str | None = None):
        if self._on_call:
            self._on_call(stdin_text)
        return self._stdout, self._stderr

    def kill(self):
        self.returncode = -9


def _agy_envelope(
    structured_output: dict | None,
    *,
    status: str = "SUCCESS",
    response: str = "",
    usage: dict | None = None,
) -> str:
    return json.dumps(
        {
            "conversation_id": "test-conv",
            "status": status,
            "response": response,
            "structured_output": structured_output,
            "usage": usage
            or {
                "input_tokens": 100,
                "output_tokens": 20,
                "thinking_tokens": 5,
                "cache_read_tokens": 10,
                "total_tokens": 120,
            },
        }
    )


def _policy() -> ToolPolicy:
    return ToolPolicy.from_config(get_env_config())


def test_registry_entry():
    spec = next((entry for entry in provider_catalog() if entry["name"] == "agy-cli"), None)
    assert spec is not None
    assert spec["backend"] == "agy_cli"
    assert spec["api_key_required"] is False
    assert spec["default_model"] == "gemini-helium-medium"


def test_child_env_strips_api_keys():
    env = child_env(
        {
            "PATH": "/usr/bin",
            "GEMINI_API_KEY": "secret-1",
            "GOOGLE_API_KEY": "secret-2",
            "ANTHROPIC_API_KEY": "secret-3",
        }
    )
    assert "GEMINI_API_KEY" not in env
    assert "GOOGLE_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert env["PATH"] == "/usr/bin"


def test_resolve_agy_cli_prefers_env_then_path():
    assert resolve_agy_cli({"AGY_CLI_PATH": "/opt/bin/agy", "PATH": ""}) == "/opt/bin/agy"
    with patch("src.providers.agy_cli.shutil.which", return_value="/usr/local/bin/agy"):
        assert resolve_agy_cli({"AGY_CLI_PATH": "", "PATH": "/usr/local/bin"}) == "/usr/local/bin/agy"


def test_auth_status_uses_models_subcommand():
    class _Res:
        def __init__(self, rc, out="", err=""):
            self.returncode = rc
            self.stdout = out
            self.stderr = err

    with patch("src.providers.agy_cli.resolve_agy_cli", return_value="/bin/agy"):
        with patch(
            "src.providers.agy_cli.subprocess.run",
            return_value=_Res(0, "gemini-helium-medium\tGemini Helium (Medium)\n"),
        ):
            ok, msg = get_agy_cli_auth_status()
            assert ok is True
            assert msg == "local login"

        with patch("src.providers.agy_cli.subprocess.run", return_value=_Res(1, "", "not signed in")):
            ok, msg = get_agy_cli_auth_status()
            assert ok is False
            assert "not signed in" in msg


def test_usage_preserves_cache_and_thinking_tokens():
    parsed = _usage(
        {
            "usage": {
                "input_tokens": 120,
                "output_tokens": 30,
                "thinking_tokens": 12,
                "cache_read_tokens": 40,
            }
        }
    )
    assert parsed["input_tokens"] == 120
    assert parsed["output_tokens"] == 30
    assert parsed["total_tokens"] == 150
    assert parsed["input_token_details"]["cache_read"] == 40
    assert parsed["output_token_details"]["reasoning"] == 12


def test_invoke_tool_calls_and_isolation_flags():
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs["env"]

        def record_stdin(text):
            captured["stdin"] = text

        return _FakeProc(
            _agy_envelope(
                {
                    "action": "tool_calls",
                    "content": "",
                    "tool_calls": [{"name": "get_quote", "arguments": {"symbol": "SPY"}}],
                }
            ),
            on_call=record_stdin,
        )

    llm = AgyCliLLM(
        policy=_policy(),
        model="gemini-helium-medium",
        reasoning_effort="low",
        environment={"AGY_CLI_PATH": "/bin/agy", "GEMINI_API_KEY": "should-strip"},
    ).bind_tools(SAMPLE_TOOLS)

    with patch("src.providers.agy_cli.subprocess.Popen", side_effect=fake_popen):
        msg = llm.invoke([{"role": "user", "content": "Check SPY"}])

    assert msg.tool_calls[0]["name"] == "get_quote"
    assert msg.tool_calls[0]["args"] == {"symbol": "SPY"}
    assert msg.response_metadata["finish_reason"] == "tool_calls"
    assert "--output-format" in captured["cmd"] and "json" in captured["cmd"]
    assert "--json-schema" in captured["cmd"]
    assert "--disable-slash-commands" in captured["cmd"]
    assert "--no-server" in captured["cmd"]
    assert "--effort" in captured["cmd"] and "low" in captured["cmd"]
    assert "GEMINI_API_KEY" not in captured["env"]
    assert "trading_submit_order" not in captured["stdin"]


def test_invoke_retries_empty_final_then_succeeds():
    replies = [
        _agy_envelope({"action": "final", "content": ""}),
        _agy_envelope({"action": "final", "content": "Recovered"}),
    ]
    count = 0

    def fake_popen(cmd, **kwargs):
        nonlocal count
        out = replies[count]
        count += 1
        return _FakeProc(out)

    llm = AgyCliLLM(policy=_policy(), environment={"AGY_CLI_PATH": "/bin/agy"})
    with patch("src.providers.agy_cli.subprocess.Popen", side_effect=fake_popen):
        msg = llm.invoke([{"role": "user", "content": "Hello"}])

    assert count == 2
    assert msg.content == "Recovered"
    assert msg.usage_metadata["calls"] == 2


def test_invoke_surfaces_error_status():
    def fake_popen(cmd, **kwargs):
        return _FakeProc(
            _agy_envelope(None, status="ERROR", response="rate limit"),
            returncode=1,
        )

    llm = AgyCliLLM(policy=_policy(), environment={"AGY_CLI_PATH": "/bin/agy"})
    with patch("src.providers.agy_cli.subprocess.Popen", side_effect=fake_popen):
        with pytest.raises(RuntimeError, match="rate limit"):
            llm.invoke([{"role": "user", "content": "Hi"}])


def test_stream_emits_final_chunk():
    def fake_popen(cmd, **kwargs):
        return _FakeProc(_agy_envelope({"action": "final", "content": "streamed"}))

    llm = AgyCliLLM(policy=_policy(), environment={"AGY_CLI_PATH": "/bin/agy"})
    with patch("src.providers.agy_cli.subprocess.Popen", side_effect=fake_popen):
        chunks = list(llm.stream([{"role": "user", "content": "Hi"}]))

    assert chunks
    assert "".join(str(c.content) for c in chunks) == "streamed"
