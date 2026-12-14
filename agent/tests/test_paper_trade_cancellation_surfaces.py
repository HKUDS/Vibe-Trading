"""Agent and real registered MCP schema for the paper-only cancellation input."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from cli.commands import paper_trade as cli
from src.api import paper_trade_routes as routes

from src.paper.matching import simulation as tool_module
from tests.test_paper_trade_5m_partial_fills import (
    _DAY,
    _SYM,
    _FakeCalendarClient,
    _FakeChClient,
    _FakeLoader,
    _intraday,
)
from tests.test_paper_trade_cancellation import _cancel, _payload
from src.tools.paper_account_tool import PaperTradeTool


def test_simulation_surfaces():
    import mcp_server
    names = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert "paper_trade" in names
    assert not {"paper_trade_step", "paper_trade_reconcile"} & names
    assert "cancel_schedule" in PaperTradeTool.parameters["properties"]["simulation"]["description"]


def _offline_step(monkeypatch):
    original = tool_module.simulate
    five = _intraday(_DAY, ((10.2, 10.3, 9.8, 10.2, 1000.0),) * 3)
    loader = _FakeLoader({_SYM: five})

    def injected(payload):
        return original(
            payload,
            loader=loader,
            ch_client=_FakeChClient(),
            calendar_client=_FakeCalendarClient(frozenset({_DAY})),
            limits_client=None,
        )

    monkeypatch.setattr(tool_module, "simulate", injected)
    return injected


def test_mcp_callback_runs_the_same_offline_matcher(monkeypatch):
    import mcp_server
    injected = _offline_step(monkeypatch)
    payload = _payload(cancel_schedule=[_cancel()])
    decoded = json.loads(mcp_server.paper_trade("simulate", {"simulation": payload}))
    assert decoded == dict(json.loads(injected(payload)), tool="paper_trade")
    assert [row["qty"] for row in decoded["fills"]] == [100]
    assert decoded["cancel_results"][0]["order_id"] == "alpha"


def test_stateless_step_has_no_saved_account_mode():
    assert "_orders_at_end" not in inspect.signature(tool_module.simulate).parameters


def test_cli_parser_and_dispatch_preserve_the_caller_payload(
    monkeypatch, tmp_path, capsys
):
    injected = _offline_step(monkeypatch)
    payload = _payload(cancel_schedule=[_cancel()])
    path = tmp_path / "step.json"
    path.write_text(json.dumps(payload))
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["paper", "simulate", str(path)])
    assert cli.dispatch(args) == 0
    document = json.loads(capsys.readouterr().out)
    assert document == dict(json.loads(injected(payload)), tool="paper_trade")
    assert document["cancel_results"][0]["remaining"] == 200


def test_http_step_preserves_the_payload_through_the_registered_route(monkeypatch):
    injected = _offline_step(monkeypatch)
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    payload = _payload(cancel_schedule=[_cancel()])
    try:
        with TestClient(app) as client:
            assert client.post("/api/paper-trade/step", json=payload).status_code == 404
            response = client.post("/api/paper-accounts", json={"action":"simulate","simulation":payload})
        assert response.status_code == 200
        assert response.json() == dict(json.loads(injected(payload)), tool="paper_trade")
        assert response.json()["cancel_results"][0]["remaining"] == 200
    finally:
        app.dependency_overrides.clear()


def test_http_step_still_obeys_the_write_dependency(monkeypatch):
    def must_not_match(*args, **kwargs):
        pytest.fail("write denial must run before matching")

    def refuse():
        raise HTTPException(403, "synthetic write denial")

    monkeypatch.setattr(tool_module, "simulate", must_not_match)
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None
    app.dependency_overrides[routes.require_settings_write_auth] = refuse
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/paper-accounts", json={"action":"simulate","simulation":_payload(cancel_schedule=[_cancel()])}
            )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_http_rejects_an_escaped_unpaired_id_as_an_input_error(monkeypatch):
    _offline_step(monkeypatch)
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    payload = _payload()
    payload["orders"][0]["order_id"] = chr(0xD800)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/paper-accounts",
                content=json.dumps({"action":"simulate","simulation":payload}),
                headers={"Content-Type": "application/json"},
            )
        assert response.status_code == 200
        assert response.json()["code"] == "INVALID_REQUEST"
    finally:
        app.dependency_overrides.clear()
