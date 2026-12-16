"""trading_orders reads a JSON-string include_executions flag by its value."""

from __future__ import annotations

import json
from typing import Any

import pytest

import src.tools.trading_connector_tool as tool_mod


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []

    def fake_get_open_orders(_conn: Any, *, include_executions: bool, **_kw: Any) -> dict:
        calls.append(include_executions)
        return {"status": "ok", "orders": []}

    monkeypatch.setattr(tool_mod, "_connection", lambda name: name)
    monkeypatch.setattr(tool_mod, "get_open_orders", fake_get_open_orders)
    return calls


@pytest.mark.parametrize("flag", ["false", "False", "0", "no", ""])
def test_string_false_does_not_request_executions(seen: list[bool], flag: str) -> None:
    out = json.loads(tool_mod.TradingOrdersTool().execute(include_executions=flag))
    if flag == "":
        assert out["status"] == "error"
        assert seen == []
        return
    assert out["status"] == "ok"
    assert seen == [False]


@pytest.mark.parametrize("flag", ["true", True])
def test_true_requests_executions(seen: list[bool], flag: Any) -> None:
    tool_mod.TradingOrdersTool().execute(include_executions=flag)
    assert seen == [True]


def test_mcp_book_pages_do_not_cross_clients_or_return_changed_results(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import mcp_server
    from src.agent.tools import ToolRegistry
    from src.providers.session_context import current_llm_session_id
    from src.tools import trading_read_pages

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool_mod.TradingOrdersTool())
    registry.register(tool_mod.TradingPositionsTool())
    monkeypatch.setattr(mcp_server, "_get_registry", lambda: registry)
    calls = []
    orders = [dict(id=i, payload="a" * 210, api_key="private-key") for i in range(120)]
    fills = [dict(id=i, symbol="ABC", price=100) for i in range(3)]

    def read(profile, **kwargs):
        calls.append(profile)
        return dict(status="ok", profile_id=profile, open_orders=orders, executions=fills, environment="paper")

    monkeypatch.setattr(tool_mod, "get_open_orders", read)
    options = dict(connection="alpaca-paper-sdk", include_executions=True)
    client = SimpleNamespace(session_id="client-a")
    original = current_llm_session_id()
    first = json.loads(mcp_server.trading_orders(ctx=client, **options))
    assert current_llm_session_id() == original
    assert first["page"]["totals"] == {"open_orders": 120, "executions": 3}
    cursor = first["next_page_cursor"]
    assert json.loads(mcp_server.trading_orders(ctx=SimpleNamespace(session_id="client-b"),
                                              page_cursor=cursor, **options))["status"] == "error"
    assert json.loads(mcp_server.trading_positions(ctx=client, connection=options["connection"],
                                                  page_cursor=cursor))["status"] == "error"
    orders.clear()
    page = first
    ids, trades = [], []
    while True:
        assert "private-key" not in str(page)
        assert page["page"]["observed_at"] == first["page"]["observed_at"]
        ids.extend(r["id"] for r in page["open_orders"])
        trades.extend(page["executions"])
        if "next_page_cursor" not in page:
            break
        page = json.loads(mcp_server.trading_orders(ctx=client, page_cursor=page["next_page_cursor"], **options))
    assert ids == list(range(120)) and trades == fills
    monkeypatch.setattr(trading_read_pages, "time", SimpleNamespace(monotonic=lambda: float("inf")))
    assert json.loads(mcp_server.trading_orders(ctx=client, page_cursor=cursor, **options))["status"] == "error"
    assert calls == ["alpaca-paper-sdk"]


def test_oversize_single_position_returns_actionable_error(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(tool_mod, "get_positions", lambda profile, **kw: dict(
        status="ok", profile_id=profile, positions=[{"description": "x" * 12000}]))
    result = json.loads(tool_mod.TradingPositionsTool().execute(connection="alpaca-paper-sdk"))
    assert result["status"] == "error" and "CLI" in result["error"]
