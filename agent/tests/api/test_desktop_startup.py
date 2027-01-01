"""Regression tests for work on the critical path to Desktop chat."""

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from src.api import session_http


def test_api_and_tool_discovery_do_not_import_computation_stacks(tmp_path):
    """Test a fresh interpreter so unrelated tests cannot mask eager imports."""
    script = """
import sys
import api_server
from src.desk.entry import migrate_presets_best_effort
from src.projects import cadence
from src.tools import _discover_subclasses

from src.scheduling import automation
from src.data_gateway.api import BarsRequest

assert not list(automation._paper_rows(automation._now()))
BarsRequest(codes=["AAPL"], start_date="2026-01-01", end_date="2026-01-02")
assert not {"numpy", "pandas", "exchange_calendars"}.intersection(sys.modules)
assert 'langchain_openai' not in sys.modules
assert not {"httpx", "httpcore", "_brotli", "zstandard.backend_c"}.intersection(sys.modules)
tools = {cls.__name__ for cls in _discover_subclasses()}
assert 'OptionsPayoffTool' in tools
assert not {'scipy', 'openpyxl', 'sklearn'}.intersection(sys.modules)
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
             "VIBE_TRADING_HOME": str(tmp_path), "VIBE_TRADING_DESKTOP": "1"},
        check=True,
        timeout=90,
    )


def test_runtime_import_leaves_event_loop_available(monkeypatch):
    """A concurrent send can wait for the runtime without blocking unrelated requests."""
    calls = []
    main = threading.get_ident()

    def load(name):
        calls.append((name, threading.get_ident()))

    monkeypatch.setattr(session_http, "_chat_imported", False)
    monkeypatch.setattr(session_http, "import_module", load)
    monkeypatch.setenv("VIBE_TRADING_DESKTOP", "0")
    asyncio.run(session_http.prepare_desktop_chat())
    assert not calls
    monkeypatch.setenv("VIBE_TRADING_DESKTOP", "1")
    asyncio.run(session_http.prepare_desktop_chat())
    asyncio.run(session_http.prepare_desktop_chat())
    assert len(calls) == 1
    assert calls[0][0] == "src.agent.runtime"
    assert calls[0][1] != main


def test_history_scan_runs_off_the_api_loop(monkeypatch):
    """The first list can inspect thousands of metadata files while the API stays responsive."""
    import api_server
    import httpx

    loop_thread = threading.get_ident()
    calls = []

    class Store:
        def list_sessions(self, *, limit, archived, offset):
            assert not archived and offset == 0
            calls.append((limit, threading.get_ident()))
            return []

    monkeypatch.setenv("VIBE_TRADING_DESKTOP", "0")
    monkeypatch.setattr(api_server, "_get_session_service", Store)

    async def read():
        transport = httpx.ASGITransport(app=api_server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.get("/sessions?limit=3")

    response = asyncio.run(read())
    assert response.status_code == 200
    assert response.json() == []
    assert len(calls) == 1
    assert calls[0][0] == 3
    assert calls[0][1] != loop_thread


def test_desktop_defers_analysis_without_changing_authenticated_api(tmp_path):
    """Exercise the actual lifespan, concurrent first access and OpenAPI assembly."""
    script = """
import asyncio
import os
import secrets
import sys

os.environ["API_AUTH_KEY"] = secrets.token_hex()
from src.api.desktop_boot import prepare_server
prepare_server()
from api_server import app
assert not {"orjson", "yaml._yaml", "watchfiles", "watchfiles._rust_notify"}.intersection(sys.modules)
import yaml
assert yaml.safe_load("symbols: [A, B]") == {"symbols": ["A", "B"]}
assert yaml.safe_load(yaml.safe_dump({"symbols": ["A", "B"]})) == {"symbols": ["A", "B"]}


async def check():
    auth = {"Authorization": "Bearer " + os.environ["API_AUTH_KEY"]}
    async with app.router.lifespan_context(app):
        assert "rich.console" not in sys.modules
        import httpx  # The optional httpx CLI itself imports Rich.
        assert "src.trading.profiles" not in sys.modules
        assert "src.api.channels_config_routes" not in sys.modules
        assert not any(getattr(route, "path", None) == "/scheduled-runs" for route in app.routes)
        assert not {"src.run_store.store", "src.desk.entry", "src.desk.contracts"}.intersection(sys.modules)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            assert (await client.get("/live")).status_code == 200
            assert (await client.get("/_desktop/ready")).status_code == 401
            wrong = {"Authorization": "Bearer wrong"}
            assert (await client.get("/_desktop/ready", headers=wrong)).status_code == 401
            assert (await client.get("/_desktop/ready", headers=auth)).status_code == 204
            assert not {"src.api.settings_routes", "src.api.goal_routes", "src.api.runs_routes",
                        "src.data_gateway.history_api", "src.ui_services"}.intersection(sys.modules)
            for path in ("/live/halt", "/live/runner/stop"):
                assert (await client.post(path)).status_code == 401
            cold = ("/api/setup/status", "/sessions/example/goal", "/data/history/storage")
            denied = await asyncio.gather(*(client.get(path) for path in cold * 2))
            assert all(response.status_code == 401 for response in denied)
            for path in ("/api/setup/status", "/sessions/{session_id}/goal", "/data/history/storage"):
                assert sum(getattr(r, "path", None) == path and "GET" in r.methods for r in app.routes) == 1
            assert (await client.get("/settings/llm", headers=auth)).status_code == 200
            assert "src.api.desk_routes" not in sys.modules
            assert "src.api.paper_trade_routes" not in sys.modules
            assert (await client.get("/sessions", headers=auth)).status_code == 200
            assert (await client.post("/_desktop/prepare-chat")).status_code == 401
            assert "src.agent.runtime" not in sys.modules
            for path in ("/live", "/system/exit-status"):
                assert (await client.get(path, headers=auth)).status_code == 200
            assert not {"numpy", "pandas", "exchange_calendars", "cli.main"}.intersection(sys.modules)
            assert any(getattr(route, "path", None) == "/data/bars" for route in app.routes)
            assert "src.api.desk_routes" not in sys.modules
            assert (await client.post("/_desktop/prepare-chat", headers=auth)).status_code == 200
            assert "src.agent.runtime" in sys.modules
            assert "src.api.desk_routes" not in sys.modules
            assert (await client.get("/api/desk/catalog")).status_code == 401
            assert (await client.get("/api/desk/catalog", headers=auth)).status_code == 200
            assert "src.api.paper_trade_routes" not in sys.modules
            assert (await client.get("/api/market/news")).status_code == 401
            assert "src.api.market_routes" in sys.modules
            assert "src.api.paper_trade_routes" not in sys.modules
            assert "src.api.research_lab_routes" not in sys.modules
            denied, allowed, schema, jobs_denied, jobs = await asyncio.gather(
                client.get("/api/paper-accounts"),
                client.get("/api/paper-accounts", headers=auth),
                client.get("/openapi.json", headers=auth),
                client.get("/scheduled-runs"),
                client.get("/scheduled-runs", headers=auth),
            )
            assert jobs_denied.status_code == 401 and jobs.status_code == 200
            assert denied.status_code == 401
            assert allowed.status_code == schema.status_code == 200
            paths = schema.json()["paths"]
            for path in ("/runs", "/upload", "/channels/config", "/scheduled-runs",
                         "/api/paper-accounts", "/api/research-lab/catalog", "/alpha/list",
                         "/options/payoff", "/api/market/news", "/sessions", "/data/bars", "/settings/custom-providers"):
                assert path in paths, path
            assert sum(getattr(route, "path", None) == "/options/payoff" for route in app.routes) == 1


asyncio.run(check())
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
             "VIBE_TRADING_HOME": str(tmp_path), "VIBE_TRADING_DESKTOP": "1"},
        check=True,
        timeout=90,
    )


def test_sidebar_preview_uses_public_metadata_only(tmp_path, monkeypatch):
    """A private startup pipe cannot leak session config or override disabled sessions."""
    import json

    from src.api.desktop_history import start_preview
    from src.config import dotenv as config_dotenv, paths

    folder = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_sessions_dir", lambda: folder)
    monkeypatch.delenv("ENABLE_SESSION_RUNTIME", raising=False)
    dotenv = tmp_path / ".env"
    monkeypatch.setattr(config_dotenv, "ENV_CANDIDATES", [dotenv])

    def read():
        reader, writer = os.pipe()
        start_preview(writer)
        with os.fdopen(reader, "rb") as pipe:
            return pipe.read()

    assert read() == b"[]"
    assert not folder.exists()
    for title, date in (("first", "2025-01-01"), ("second", "2025-01-02")):
        directory = folder / title
        directory.mkdir(parents=True)
        (directory / "session.json").write_text(json.dumps({
            "session_id": title, "title": title, "updated_at": date,
            "config": {"private": "excluded"},
        }))
    assert json.loads(read()) == [
        {"session_id": "second", "title": "second", "updated_at": "2025-01-02"},
        {"session_id": "first", "title": "first", "updated_at": "2025-01-01"},
    ]
    monkeypatch.setenv("ENABLE_SESSION_RUNTIME", "false")
    assert not read()
    monkeypatch.delenv("ENABLE_SESSION_RUNTIME")
    dotenv.write_text("ENABLE_SESSION_RUNTIME=0")
    assert not read()


def test_preview_stays_light_and_uses_provider_dotenv_order(tmp_path):
    """Detect native dependencies or configuration drift before the first desktop read."""
    script = """
import sys
from src.api.desktop_history import _read_preview
from src.config.dotenv import ENV_CANDIDATES
from src.config import dotenv
from src.config.paths import get_runtime_root

# Isolate the check from a real checkout's optional agent/.env.
dotenv.ENV_CANDIDATES = [get_runtime_root() / ".env"]
assert _read_preview() == []
assert "src.session.store" not in sys.modules
dotenv.ENV_CANDIDATES = ENV_CANDIDATES
assert not {"pydantic", "yaml", "fastapi", "src.providers.settings"}.intersection(sys.modules)
from src.providers.settings import _ENV_CANDIDATES
from src.config.env_schema import APIConfig
assert APIConfig.model_fields["enable_session_runtime"].default is True
assert ENV_CANDIDATES is _ENV_CANDIDATES
from src.config import AgentConfig, MCPServerConfig, load_agent_config
from src.config import loader, schema
assert (AgentConfig, MCPServerConfig, load_agent_config) == (
    schema.AgentConfig, schema.MCPServerConfig, loader.load_agent_config,
)
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
             "VIBE_TRADING_HOME": str(tmp_path), "ENABLE_SESSION_RUNTIME": "true"},
        check=True,
        timeout=45,
    )


def test_desktop_checks_both_preset_locations_and_existing_receipts(tmp_path, monkeypatch):
    """Keep migration and archive recovery active for existing installations."""
    import api_server
    from src.api import desk_run_routes
    from src.desk import entry, presets

    monkeypatch.setenv("VIBE_TRADING_DESKTOP", "1")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    legacy = tmp_path / "legacy"
    monkeypatch.setattr(presets, "USER_PRESETS_DIR", legacy)
    calls = []
    monkeypatch.setattr(entry, "migrate_presets_best_effort", lambda: calls.append("migrate"))
    api_server._migrate_startup_presets()
    assert not calls
    for path in (legacy, tmp_path / "swarm" / "presets"):
        path.mkdir(parents=True)
        api_server._migrate_startup_presets()
        path.rmdir()
    desk = tmp_path / "desk"
    desk.mkdir()
    (desk / "migration_report.md").touch()
    (desk / ".migration.lock").touch()
    api_server._migrate_startup_presets()
    assert calls == ["migrate"] * 2
    (desk / "migration_state.json").touch()
    api_server._migrate_startup_presets()
    assert calls == ["migrate"] * 3

    from unittest.mock import Mock
    store = Mock()
    monkeypatch.setattr(desk_run_routes, "_get_run_store", lambda: store)
    desk_run_routes._recover_lead_archives()
    store.recover_desk_runs.assert_not_called()
    (tmp_path / "swarm" / "runs").mkdir()
    desk_run_routes._recover_lead_archives()
    store.recover_desk_runs.assert_called_once_with()


def test_desktop_optional_import_scope(monkeypatch):
    """A failed or repeated bootstrap must leave existing imports intact."""
    from src.api import desktop_boot

    marker = object()
    monkeypatch.setitem(sys.modules, "_desktop_existing", marker)
    desktop_boot._import_without("json", "_desktop_existing")
    assert sys.modules["_desktop_existing"] is marker

    def fail(name):
        assert sys.modules["_desktop_optional"] is None
        raise ImportError(name)

    monkeypatch.setattr(desktop_boot, "import_module", fail)
    with pytest.raises(ImportError, match="_desktop_required"):
        desktop_boot._import_without("_desktop_required", "_desktop_optional")
    assert "_desktop_optional" not in sys.modules


def test_first_project_is_reviewed_without_restarting_desktop(tmp_path, monkeypatch):
    """A missing store skips one review only, never the next confirmed schedule."""
    from src.projects import cadence
    from src.projects.store import default_root
    from src.scheduling import automation

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(cadence, "tick", lambda: calls.append(threading.get_ident()))
    automation._review_projects()
    assert not calls and not default_root().exists()
    default_root().mkdir()
    automation._review_projects()
    assert len(calls) == 1


def test_preflight_plain_keeps_checks_and_reports_critical_failures(monkeypatch, capsys):
    from src import preflight

    monkeypatch.setattr(
        preflight, "_check_llm_provider",
        lambda: preflight.CheckResult(name="LLM", status="error", message="missing", impact="unavailable", critical=True),
    )
    plain = preflight.run_preflight(plain=True)
    output = capsys.readouterr().out
    assert "Critical check failed" in output
    assert all(row.name in output for row in plain)
    assert plain == preflight.run_preflight()
