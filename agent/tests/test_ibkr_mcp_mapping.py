"""Tests for the verified IBKR public MCP generic read mapping."""

from __future__ import annotations

import pytest

from src.trading.connectors.ibkr.mcp import (
    normalize_result,
    remote_arguments,
    remote_tool_name,
)

pytestmark = pytest.mark.unit


def test_ibkr_remote_tools_map_only_verified_reads() -> None:
    assert remote_tool_name("account") == "get_account_summary"
    assert remote_tool_name("positions") == "get_account_positions"
    assert remote_tool_name("orders") is None
    assert remote_arguments("account", {"account_number": "ignored"}) == {}


def test_ibkr_account_summary_normalizes_for_portfolio_totals() -> None:
    result = normalize_result(
        "account",
        {
            "status": "ok",
            "structured_content": {
                "currency": "USD",
                "net_liquidation": 123.45,
                "total_cash_value": 12.34,
            },
        },
    )

    assert result["summary"] == [
        {"tag": "NetLiquidation", "value": 123.45, "currency": "USD"},
        {"tag": "TotalCashValue", "value": 12.34, "currency": "USD"},
    ]


def test_ibkr_positions_normalize_for_shared_position_reader() -> None:
    result = normalize_result(
        "positions",
        {
            "status": "ok",
            "structured_content": {
                "positions": [
                    {
                        "contract_id": 1,
                        "contract_description": "EXAMPLE",
                        "position": 2.0,
                        "market_price": 10.0,
                        "market_value": 20.0,
                        "currency": "USD",
                        "average_price": 8.0,
                        "unrealized_pnl": 4.0,
                        "asset_class": "STK",
                    }
                ]
            },
        },
    )

    assert result["positions"] == [
        {
            "contract_id": 1,
            "symbol": "EXAMPLE",
            "position": 2.0,
            "market_price": 10.0,
            "market_value": 20.0,
            "currency": "USD",
            "avg_cost": 8.0,
            "unrealized_pnl": 4.0,
            "sec_type": "STK",
        }
    ]


@pytest.fixture
def remote_book(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService
    from src.portfolio.store import PortfolioStore

    cache = tmp_path / "oauth"
    entries = cache / "mcp-oauth-token"
    entries.mkdir(parents=True)
    token = entries / "first.json"
    token.write_text("opaque-test-marker")
    server = SimpleNamespace(
        url="https://api.ibkr.com/v1/api/mcp-public",
        enabled_tools=["get_account_summary", "get_account_positions"],
        auth=SimpleNamespace(cache_dir=str(cache)),
    )
    monkeypatch.setattr("src.config.loader.load_agent_config", lambda: SimpleNamespace(mcp_servers={"ibkr": server}))
    responses = {
        "get_account_summary": {"currency": "USD", "net_liquidation": 250, "total_cash_value": 200},
        "get_account_positions": {"positions": [
            {"contract_id": 1, "contract_description": "EXAMPLE", "position": 5,
             "market_price": 10, "market_value": 50, "currency": "USD", "asset_class": "STK"},
        ]},
    }
    calls = []

    class Adapter:
        def __init__(self, name, config, *, interactive_oauth):
            assert name == "ibkr" and config is server and interactive_oauth is False

        def call_tool(self, name, arguments):
            assert not arguments
            calls.append(name)
            return {"status": "ok", "structured_content": responses[name]}

    monkeypatch.setattr("src.tools.mcp.MCPServerAdapter", Adapter)
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    for key in ("desk", "alias"):
        settings.connection_store.create(key, "ibkr-live-official-mcp-readonly", key)
    settings.save({"sources": [{"connection_id": "desk"}]})
    service = PortfolioService(PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
                               fx_fetcher=lambda: (7, 8, "2025-01-02T00:00:00Z"))
    return service, responses, calls, token, server


def test_ibkr_remote_alias_cannot_count_one_grant_twice(remote_book):
    service, _, calls, _, _ = remote_book
    service.settings_store.save({"sources": [{"connection_id": k} for k in ("desk", "alias")]})
    snapshot = service.refresh()
    assert not snapshot["complete"]
    assert snapshot["totals"]["usd"] == 250
    assert snapshot["accounts"][1]["error_code"] == "DuplicateBrokerAccount"
    assert calls == ["get_account_summary", "get_account_positions"]


@pytest.mark.parametrize("change", ["replace", "overwrite", "remove", "server", "cache"])
def test_remote_binding_changes_hide_the_previous_book(remote_book, change):
    import json

    service, _, calls, token, server = remote_book
    snapshot = service.refresh()
    assert snapshot["complete"] and service.history()
    assert str(token.parent) not in json.dumps(snapshot) and "opaque-test-marker" not in json.dumps(snapshot)
    if change == "replace":
        new = token.with_suffix(".new")
        new.write_text("opaque-test-second")
        new.replace(token)
    elif change == "overwrite":
        token.write_text("different-test-grant")
    elif change == "remove":
        token.unlink()
    elif change == "cache":
        server.auth.cache_dir += "-new"
    else:
        server.url += "/new"
    assert service.latest() is None
    assert not service.history()
    assert service.analysis_context(snapshot_id=snapshot["snapshot_id"]) is None
    assert calls == ["get_account_summary", "get_account_positions"]


def test_invalid_remote_nav_is_not_zero_or_guessed_usd(remote_book):
    service, responses, *_ = remote_book
    account = responses["get_account_summary"]
    account.update(net_liquidation=-8, total_cash_value=0)
    result = service.refresh()
    assert result["complete"] and result["totals"]["usd"] == -8
    for invalid in ({"currency": "USD"}, {"net_liquidation": 120}, {"currency": "USD", "net_liquidation": True}):
        responses["get_account_summary"] = invalid
        assert service.refresh()["accounts"][0]["status"] == "error"


@pytest.mark.parametrize("bad", [
    None, {"asset_class": "OPT"}, {"currency": None}, {"position": "nan"},
    {"contract_id": None}, {"contract_id": "1"},
])
def test_malformed_ibkr_book_cannot_publish_a_partial_list(remote_book, bad):
    service, responses, *_ = remote_book
    rows = responses["get_account_positions"]["positions"]
    rows.append(None if bad is None else {**rows[0], "contract_id": 2, **bad})
    result = service.refresh()
    assert not result["complete"] and result["accounts"][0]["status"] == "error"
    assert not result["positions"]


def test_oauth_store_reads_are_stable_and_rotation_interrupts_refresh(remote_book):
    import asyncio
    from src.tools.mcp import _build_token_store

    service, _, calls, token, server = remote_book
    token.unlink()
    cache = server.auth.cache_dir
    key = dict(collection="mcp-oauth-token", key=f"{server.url}/tokens")
    first = {"value": "synthetic-entry"}
    asyncio.run(_build_token_store(cache).put(**key, value=first))
    sid = service.refresh()["snapshot_id"]
    assert asyncio.run(_build_token_store(cache).get(**key)) == first
    assert service.snapshot_by_id(sid)
    assert service.latest()["snapshot_id"] == sid
    read = service._get_account

    def rotate(*args, **kwargs):
        result = read(*args, **kwargs)
        asyncio.run(_build_token_store(cache).put(**key, value={"value": "replaced"}))
        return result

    service._get_account = rotate
    with pytest.raises(RuntimeError, match="settings changed"):
        service.refresh()
    assert calls == ["get_account_summary", "get_account_positions", "get_account_summary"]
    assert service.store.latest()["snapshot_id"] == sid
    assert not service.latest() and not service.history()


@pytest.mark.parametrize("local_first", [True, False])
def test_tws_and_remote_unknown_identity_are_not_summed(remote_book, monkeypatch, local_first):
    from src.trading import connections
    from src.trading.connectors.ibkr import local

    service, _, calls, _, _ = remote_book
    registry = service.settings_store.connection_store
    monkeypatch.setattr(connections, "ConnectionStore", lambda: registry)
    registry.create("gateway", "ibkr-live-local-readonly", "Gateway")
    monkeypatch.setattr(local, "get_account_snapshot", lambda cfg: {
        "account": "U246", "summary": [{"tag": "NetLiquidation", "value": "250", "currency": "USD"}],
    })
    monkeypatch.setattr(local, "get_positions", lambda cfg: {"account": "U246", "positions": []})

    keys = ["gateway", "desk"] if local_first else ["desk", "gateway"]
    service.settings_store.save({"sources": [{"connection_id": k, "order": i} for i, k in enumerate(keys)]})
    result = service.refresh()
    assert result["totals"]["usd"] == 250 and not result["complete"]
    assert not calls and not result["positions"]
    accounts = {a["source_id"]: a for a in result["accounts"]}
    assert accounts["gateway"]["status"] == "ok"
    assert accounts["desk"]["error_code"] == "IbkrAccountOverlap"
    assert not accounts["desk"]["reconnect_required"]
    overview = service.accounts(result["snapshot_id"], anonymize=True)
    assert sum(a.get("failure_kind") == "configuration" for a in overview["accounts"]) == 1
    assert "IBKR MCP" in " ".join(service.analysis_context()["warnings"])
    assert any(item["code"] == "IbkrAccountOverlap" for item in result["warning_details"])
    assert service.latest()["snapshot_id"] == result["snapshot_id"]
    assert not service.history()

    service.settings_store.save({"sources": [{"connection_id": "desk"}]})
    assert service.refresh()["complete"]
    assert calls == ["get_account_summary", "get_account_positions"]
    assert len(service.history()) == 1


def test_previous_unresolved_ibkr_aggregate_is_archive_only(remote_book):
    service, *_ = remote_book
    first = service.refresh()
    account = first["accounts"][0]
    other = dict(account, source_id="gateway", profile_id="ibkr-live-local-readonly", observed_account_key="login")
    combined = dict(first, snapshot_id="legacy", accounts=[account, other])
    service.store.save_snapshot(combined)
    assert service.store.get("legacy") is None
    assert not service.store.latest()
    assert any(item["id"] == "legacy" for item in service.store.history(complete_only=False))


def test_unavailable_tws_never_switches_to_an_unknown_remote_account(remote_book, monkeypatch):
    from src.trading import connections
    from src.trading.connectors.ibkr import local

    service, _, calls, _, _ = remote_book
    registry = service.settings_store.connection_store
    monkeypatch.setattr(connections, "ConnectionStore", lambda: registry)
    registry.create("gateway", "ibkr-live-local-readonly", "Gateway")
    service.settings_store.save({"sources": [{"connection_id": "gateway"}, {"connection_id": "desk"}]})

    def unavailable(cfg):
        raise RuntimeError("TWS unavailable")

    monkeypatch.setattr(local, "get_account_snapshot", unavailable)
    result = service.refresh()
    assert not result["complete"] and not calls
    assert all(a["status"] == "error" and a["total_usd"] is None for a in result["accounts"])
    assert not service.history()


@pytest.mark.parametrize("marker", [
    {"has_more": True}, {"nextCursor": "private-marker"}, {"partial": True},
    {"complete": False}, {"truncated": True}, {"status": "error"},
    {"error": "private-marker"}, {"total_positions": 1},
])
def test_incomplete_page_cannot_look_like_a_liquidation(remote_book, marker):
    service, responses, *_ = remote_book
    assert service.refresh()["positions"]
    responses["get_account_positions"] = {"positions": [], **marker}
    result = service.refresh()
    assert not result["complete"] and result["accounts"][0]["status"] == "error"
    assert "private-marker" not in str(result)


def test_final_empty_page_and_partial_summary(remote_book):
    service, responses, *_ = remote_book
    responses["get_account_positions"] = {
        "positions": [], "has_more": False, "nextCursor": None, "total_positions": 0,
    }
    assert service.refresh()["complete"]
    responses["get_account_summary"]["partial"] = True
    assert not service.refresh()["complete"]


def test_legacy_mcp_pages_are_archive_only_but_tws_stays_current(remote_book):
    from src.portfolio.compatibility import current_account_valuation

    service, *_ = remote_book
    legacy = service.refresh()
    account = legacy["accounts"][0]
    account["portfolio_compatibility"]["contract_version"] = 1
    gateway = dict(account, profile_id="ibkr-live-local-readonly")
    assert current_account_valuation(gateway)
    legacy["snapshot_id"] = "legacy-mcp"
    service.store.save_snapshot(legacy)
    assert service.latest() is None
    assert service.analysis_context(snapshot_id="legacy-mcp") is None
    assert all(key != "legacy-mcp" for key, *_ in service.report_history())
    assert any(row["id"] == "legacy-mcp" for row in service.store.history())
    current = service.refresh()
    assert current["complete"] and service.latest()
    assert all(row["id"] != "legacy-mcp" for row in service.history())
    assert service.changes(baseline_id="legacy-mcp")["status"] == "unavailable"
    assert service.store.account_history(current, 3)["desk"][-2]["nav"] is None
