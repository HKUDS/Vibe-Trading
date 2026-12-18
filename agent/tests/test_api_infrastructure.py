"""Regression tests for the extracted API infrastructure modules."""

from __future__ import annotations

import os
import pytest

import api_server
from src.api import _compat, security, models, helpers, state
from src.config.accessor import reset_env_config


# ============================================================================
# Re-export identity tests
# ============================================================================


def test_security_reexports():
    assert api_server.require_auth is security.require_auth
    assert api_server.require_event_stream_auth is security.require_event_stream_auth
    assert api_server.require_local_or_auth is security.require_local_or_auth
    assert api_server.require_settings_write_auth is security.require_settings_write_auth
    assert api_server._parse_cors_origins is security._parse_cors_origins
    assert api_server._is_loopback_bind_host is security._is_loopback_bind_host
    assert api_server._is_local_client is security._is_local_client


def test_models_reexports():
    assert api_server.Artifact is models.Artifact
    assert api_server.BacktestMetrics is models.BacktestMetrics
    assert api_server.RAGSelection is models.RAGSelection
    assert api_server.RunInfo is models.RunInfo
    assert api_server.RunResponse is models.RunResponse


def test_helpers_reexports():
    assert api_server.RUNS_DIR is helpers.RUNS_DIR
    assert api_server.SESSIONS_DIR is helpers.SESSIONS_DIR
    assert api_server.ENV_PATH is helpers.ENV_PATH
    assert api_server._is_spa_html_route is helpers._is_spa_html_route
    assert api_server._read_env_values is helpers._read_env_values
    assert api_server._validate_path_param is helpers._validate_path_param


def test_state_reexports():
    assert api_server._get_session_service is state._get_session_service


def test_api_key_tracks_refreshed_config(monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_API_KEY", "alias-key")
    monkeypatch.setenv("API_AUTH_KEY", "current-key")
    reset_env_config()
    assert security._configured_api_key() == "current-key"
    monkeypatch.delenv("API_AUTH_KEY")
    reset_env_config()
    assert security._configured_api_key() == "alias-key"
    monkeypatch.delenv("VIBE_TRADING_API_KEY")
    reset_env_config()
    assert security._configured_api_key() == ""


def test_no_circular_imports():
    import importlib
    for mod_name in [
        "src.api._compat",
        "src.api.security",
        "src.api.models",
        "src.api.helpers",
        "src.api.state",
    ]:
        importlib.import_module(mod_name)


def test_api_server_is_thin_assembler():
    import inspect
    source = inspect.getsource(api_server)
    total_lines = len(source.splitlines())
    assert total_lines < 400, f"api_server.py has {total_lines} lines, expected < 400"


# ============================================================================
# _compat shared module tests
# ============================================================================


def test_compat_host_attr_reads_api_server():
    """host_attr should read attributes from the api_server module when present."""
    assert _compat.host_attr("_default_gateway_ips", None) is api_server._default_gateway_ips


def test_compat_host_attr_fallback():
    """host_attr should return fallback when attribute is missing."""
    assert _compat.host_attr("_nonexistent_attr_xyz", "default") == "default"


def test_compat_set_host_attr():
    """set_host_attr should write attributes onto the api_server module."""
    _compat.set_host_attr("_test_compat_marker", 42)
    assert api_server._test_compat_marker == 42
    del api_server._test_compat_marker


# ============================================================================
# security._parse_cors_origins edge cases
# ============================================================================


def test_parse_cors_origins_none_returns_defaults():
    result = security._parse_cors_origins(None)
    assert result == list(security._DEFAULT_CORS_ORIGINS)


def test_parse_cors_origins_empty_returns_defaults():
    result = security._parse_cors_origins("")
    assert result == list(security._DEFAULT_CORS_ORIGINS)
    result = security._parse_cors_origins("   ")
    assert result == list(security._DEFAULT_CORS_ORIGINS)


def test_parse_cors_origins_custom():
    result = security._parse_cors_origins("http://a.com, http://b.com")
    assert result == ["http://a.com", "http://b.com"]


def test_parse_cors_origins_wildcard_raises():
    with pytest.raises(RuntimeError, match="not allowed"):
        security._parse_cors_origins("*")


def test_default_cors_origins_is_immutable():
    assert isinstance(security._DEFAULT_CORS_ORIGINS, tuple)


# ============================================================================
# security._host_without_port edge cases
# ============================================================================


def test_host_without_port_plain():
    assert security._host_without_port("localhost:8080") == "localhost"


def test_host_without_port_ipv6():
    assert security._host_without_port("[::1]:8080") == "[::1]"


def test_host_without_port_ipv6_no_port():
    assert security._host_without_port("[::1]") == "[::1]"


def test_host_without_port_empty():
    assert security._host_without_port("") == ""


def test_host_without_port_trailing_dot():
    assert security._host_without_port("example.com.") == "example.com"


# ============================================================================
# helpers._validate_path_param security tests
# ============================================================================


def test_validate_path_param_valid():
    helpers._validate_path_param("abc-123_test", "run_id")


def test_validate_path_param_path_traversal():
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        helpers._validate_path_param("..", "run_id")
    with pytest.raises(HTTPException):
        helpers._validate_path_param("foo/../bar", "run_id")
    with pytest.raises(HTTPException):
        helpers._validate_path_param("foo/..", "run_id")


def test_validate_path_param_empty():
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        helpers._validate_path_param("", "run_id")


def test_validate_path_param_special_chars():
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        helpers._validate_path_param("foo bar", "run_id")
    with pytest.raises(HTTPException):
        helpers._validate_path_param("foo\x00bar", "run_id")


# ============================================================================
# helpers._is_spa_html_route tests
# ============================================================================


def test_is_spa_html_route_correlation():
    assert helpers._is_spa_html_route("/correlation") is True


def test_is_spa_html_route_runs_detail():
    assert helpers._is_spa_html_route("/runs/abc123") is True
    assert helpers._is_spa_html_route("/runs/abc123/") is True


def test_is_spa_html_route_runs_subpath_not_spa():
    assert helpers._is_spa_html_route("/runs/abc123/code") is False
    assert helpers._is_spa_html_route("/runs/abc123/pine") is False


def test_is_spa_html_route_runs_collection_not_spa():
    assert helpers._is_spa_html_route("/runs") is False


def test_is_spa_html_route_unknown():
    assert helpers._is_spa_html_route("/api/health") is False


# ============================================================================
# helpers dotenv round-trip
# ============================================================================


def test_read_write_env_values_roundtrip(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nFOO=bar\nBAZ=qux\n", encoding="utf-8")

    values = helpers._read_env_values(env_file)
    assert values == {"FOO": "bar", "BAZ": "qux"}

    helpers._write_env_values(env_file, {"FOO": "updated", "NEW_KEY": "new_val"})
    updated = helpers._read_env_values(env_file)
    assert updated["FOO"] == "updated"
    assert updated["NEW_KEY"] == "new_val"
    assert updated["BAZ"] == "qux"


def test_settings_default_to_user_writable_config_path() -> None:
    """Web settings must not target the installed package directory."""
    from pathlib import Path

    assert helpers.ENV_PATH == Path.home() / ".vibe-trading" / ".env"
    assert helpers.LEGACY_ENV_PATH == helpers.AGENT_DIR / ".env"


def test_write_env_values_creates_private_parent_directory(tmp_path) -> None:
    target = tmp_path / "nested" / ".env"

    helpers._write_env_values(target, {"KEY": "value"})

    assert helpers._read_env_values(target) == {"KEY": "value"}
    if os.name != "nt":
        assert (target.parent.stat().st_mode & 0o777) == 0o700
        assert (target.stat().st_mode & 0o777) == 0o600


def test_strip_env_value_quotes():
    assert helpers._strip_env_value('"hello"') == "hello"
    assert helpers._strip_env_value("'hello'") == "hello"


def test_strip_env_value_inline_comment():
    assert helpers._strip_env_value("value # comment") == "value"


def test_write_env_values_updates_last_duplicate_active_key(tmp_path):
    """Duplicate active KEY= lines: read is last-wins; upsert must update last."""
    env_file = tmp_path / ".env"
    env_file.write_text("K=old\nK=older\n", encoding="utf-8")
    assert helpers._read_env_values(env_file)["K"] == "older"

    helpers._write_env_values(env_file, {"K": "new"})
    assert helpers._read_env_values(env_file)["K"] == "new"
    lines = [ln for ln in env_file.read_text(encoding="utf-8").splitlines() if ln.startswith("K=")]
    assert lines[-1] == "K=new"


def test_write_env_values_skips_commented_keys(tmp_path):
    """A commented `# KEY=` must not steal an upsert from a later active KEY (#738)."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# LANGCHAIN_PROVIDER=openrouter\nLANGCHAIN_PROVIDER=deepseek\nOTHER=1\n",
        encoding="utf-8",
    )

    helpers._write_env_values(env_file, {"LANGCHAIN_PROVIDER": "ollama"})

    text = env_file.read_text(encoding="utf-8")
    assert "# LANGCHAIN_PROVIDER=openrouter\n" in text
    assert "LANGCHAIN_PROVIDER=ollama\n" in text
    assert text.count("LANGCHAIN_PROVIDER=") == 2  # one comment + one active
    assert helpers._read_env_values(env_file)["LANGCHAIN_PROVIDER"] == "ollama"
    assert helpers._read_env_values(env_file)["OTHER"] == "1"


def test_strip_env_value_quoted_hash_preserves_value():
    """Quoted dotenv values may contain ' #'; do not treat as comment."""
    assert helpers._strip_env_value('"secret # still-part-of-value"') == "secret # still-part-of-value"
    assert helpers._strip_env_value("'secret # still-part-of-value'") == "secret # still-part-of-value"


def test_strip_env_value_quoted_then_inline_comment():
    """Trailing comments after a closed quote must still be stripped."""
    assert helpers._strip_env_value('"secret" # comment') == "secret"
    assert helpers._strip_env_value("'secret' # comment") == "secret"
    assert helpers._strip_env_value('"a # b" # outer') == "a # b"
    assert helpers._strip_env_value("'a # b' # outer") == "a # b"


def test_read_write_env_quoted_hash_roundtrip(tmp_path):
    env_file = tmp_path / ".env"
    secret = "secret # still-part-of-value"
    helpers._write_env_values(env_file, {"K": secret})
    assert helpers._read_env_values(env_file)["K"] == secret
    # Re-read the formatted line directly through strip
    raw = env_file.read_text(encoding="utf-8")
    assert ' #' in raw
    line = [ln for ln in raw.splitlines() if ln.startswith("K=")][0]
    assert helpers._strip_env_value(line.split("=", 1)[1]) == secret


def test_read_env_values_strips_export_prefix(tmp_path):
    """Shell-style ``export KEY=`` must read as KEY (python-dotenv parity)."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "export OPENAI_API_KEY=sk-real\nLANGCHAIN_PROVIDER=openai\n",
        encoding="utf-8",
    )
    values = helpers._read_env_values(env_file)
    assert values["OPENAI_API_KEY"] == "sk-real"
    assert values["LANGCHAIN_PROVIDER"] == "openai"
    assert "export OPENAI_API_KEY" not in values


def test_write_env_values_updates_export_prefixed_key(tmp_path):
    """Upsert must rewrite ``export KEY=`` in place, not append a duplicate KEY=."""
    env_file = tmp_path / ".env"
    env_file.write_text("export TUSHARE_TOKEN=old-token\nOTHER=1\n", encoding="utf-8")

    helpers._write_env_values(env_file, {"TUSHARE_TOKEN": "new-token"})

    text = env_file.read_text(encoding="utf-8")
    assert "export TUSHARE_TOKEN=new-token\n" in text
    assert text.count("TUSHARE_TOKEN=") == 1
    assert helpers._read_env_values(env_file)["TUSHARE_TOKEN"] == "new-token"
    assert helpers._read_env_values(env_file)["OTHER"] == "1"


# ============================================================================
# state._get_session_service writeback
# ============================================================================


def test_session_service_writeback_to_host(monkeypatch):
    """_get_session_service should write back to api_server for monkeypatch compat."""
    monkeypatch.setenv("ENABLE_SESSION_RUNTIME", "false")
    import src.api.state as state_mod
    state_mod._session_service = None
    _compat.set_host_attr("_session_service", None)

    result = state_mod._get_session_service()
    assert result is None
