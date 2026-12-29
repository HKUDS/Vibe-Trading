from __future__ import annotations

import socket
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.portfolio import service as portfolio_service
from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.normalization import auth_metadata
from src.portfolio.service import PortfolioService
from src.portfolio.store import PortfolioStore
from src.trading.types import TradingProfile


_BINANCE = dict(profile="live-readonly", is_testnet=False, account_scope="a" * 64, balance_digest="b" * 64)


@pytest.fixture
def usdt_quote(monkeypatch):
    from src.trading.connectors.binance import spot
    monkeypatch.setattr(spot, "usdt_reference", lambda: (Decimal("1"), "2026-12-01T00:00:00Z"))


def _settings_store(tmp_path):
    store = PortfolioSettingsStore(tmp_path / "portfolio.json")
    store.connection_store.ensure("ibkr", "ibkr-live-local-readonly", "IBKR")
    store.connection_store.ensure("longbridge", "longbridge-live-sdk-readonly", "Longbridge")
    store.connection_store.ensure("binance", "binance-live-sdk-readonly", "Binance")
    store.save(
        {
            "display_currency": "USD",
            "sources": [
                {"connection_id": "ibkr", "label": "IBKR", "order": 0},
                {"connection_id": "longbridge", "label": "Longbridge", "order": 1},
                {"connection_id": "binance", "label": "Binance", "order": 2},
            ],
        }
    )
    return store


def test_refresh_uses_each_ibkr_connections_endpoint_for_account_positions_and_quotes(tmp_path, monkeypatch):
    from dataclasses import replace
    from src.trading import connections
    from src.trading.connectors.ibkr import local

    registry = connections.ConnectionStore(tmp_path / "connections.json")
    for name, port in (("first", 4002), ("second", 7497)):
        connection = registry.create(name, "ibkr-paper-local", name)
        registry.save(replace(connection, endpoint={"host": f"{name}.local", "port": port}))
    monkeypatch.setattr(connections, "ConnectionStore", lambda: registry)
    monkeypatch.setattr(local, "config_path", lambda: tmp_path / "ibkr-local.json")
    calls = []

    def account(cfg):
        calls.append(("account", cfg.host, cfg.port))
        return {"account": f"DU{cfg.port}", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}]}

    def positions(cfg):
        calls.append(("positions", cfg.host, cfg.port))
        return {"account": f"DU{cfg.port}", "positions": [{"symbol": "AAPL", "sec_type": "STK", "exchange": "SMART", "currency": "USD", "position": 1, "avg_cost": 100}]}

    def quote(symbol, *, config, **kwargs):
        calls.append(("quote", config.host, config.port))
        return {"quote": {"last": 150}}

    monkeypatch.setattr(local, "get_account_snapshot", account)
    monkeypatch.setattr(local, "get_positions", positions)
    monkeypatch.setattr(local, "get_quote", quote)
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json", connection_store=registry)
    settings.save({"display_currency": "USD", "sources": [{"connection_id": name, "label": name} for name in ("first", "second")]})
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-08-09T00:00:00+00:00"),
    )
    snapshot = service.refresh()
    assert snapshot["complete"] is True
    assert calls == [
        (operation, f"{name}.local", port)
        for name, port in (("first", 4002), ("second", 7497))
        for operation in ("account", "positions", "quote")
    ]


def test_refresh_aggregates_three_readonly_connectors(tmp_path, usdt_quote):
    accounts = {
        "ibkr-live-local-readonly": {"account": "U123", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}]},
        "longbridge-live-sdk-readonly": {"balances": [{"net_assets": "7800", "currency": "HKD"}]},
        "binance-live-sdk-readonly": {**_BINANCE, "balances": []},
    }
    positions = {
        "ibkr-live-local-readonly": {
            "account": "U123", "positions": [
                {
                    "symbol": "AAPL",
                    "sec_type": "STK",
                    "exchange": "SMART",
                    "currency": "USD",
                    "position": 2,
                    "avg_cost": 100,
                }
            ]
        },
        "longbridge-live-sdk-readonly": {
            "positions": [
                {
                    "symbol": "700.HK",
                    "symbol_name": "Tencent",
                    "quantity": 10,
                    "cost_price": 300,
                    "currency": "HKD",
                    "market": "HK",
                }
            ]
        },
        "binance-live-sdk-readonly": {**_BINANCE,
            "positions": [
                {"symbol": "BTC", "quantity": 0.1, "free": 0.1, "used": 0},
                {"symbol": "USDT", "quantity": 50, "free": 50, "used": 0},
            ]
        },
    }

    def get_account(profile_id):
        return accounts[profile_id]

    def get_positions(profile_id):
        return positions[profile_id]

    def get_quote(symbol, profile_id, **kwargs):
        prices = {"AAPL": 150, "700.HK": 390, "BTC/USDT": 60000}
        return {"status": "ok", "symbol": symbol, "quote": {"last": prices[symbol]}}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=get_account,
        get_positions=get_positions,
        get_quote=get_quote,
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )
    snapshot = service.refresh()

    assert snapshot["complete"] is True
    assert snapshot["totals"]["usd"] == 8050.0
    assert len(snapshot["positions"]) == 4
    assert snapshot["positions"][0]["symbol"] == "BTC"
    assert len(snapshot["combined_holdings"]) == 4
    assert service.latest()["snapshot_id"] == snapshot["snapshot_id"]
    assert len(service.history()) == 1
    assert "broker,symbol" in service.export_csv()
    context = service.analysis_context()
    assert context["privacy"].startswith("No account numbers")
    assert "quantity" not in context["holdings"][0]

    settings = service.settings_store.load().to_dict()
    settings["sources"][0]["include_cash"] = False
    service.settings_store.save(settings)
    assert service.latest() is None
    assert service.history() == []
    next_snapshot = service.refresh()
    assert [row["id"] for row in service.history()] == [next_snapshot["snapshot_id"]]
    settings["sources"].pop()
    service.settings_store.save(settings)
    assert service.history() == []
    assert service.latest() is None


def test_unpriced_binance_btc_marks_snapshot_incomplete(tmp_path, usdt_quote):
    settings = _settings_store(tmp_path)
    settings.save(
        {
            "display_currency": "USD",
            "sources": [{"connection_id": "binance", "label": "Binance", "order": 0}],
        }
    )

    def failed_quote(*_args, **_kwargs):
        raise RuntimeError('binance {"code":-1021,"msg":"Timestamp was ahead of the server"}')

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=lambda _profile_id: {**_BINANCE, "balances": []},
        get_positions=lambda _profile_id: {**_BINANCE,
            "positions": [
                {"symbol": "BTC", "quantity": 0.08601717, "source": "simple_earn_flexible"}
            ]
        },
        get_quote=failed_quote,
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-09-17T00:00:00+08:00",
        ),
    )

    snapshot = service.refresh()

    assert snapshot["complete"] is False
    assert snapshot["accounts"][0]["status"] == "ok"
    assert snapshot["positions"][0]["symbol"] == "BTC"
    assert snapshot["positions"][0]["priced"] is False
    assert snapshot["totals"]["usd"] == 0.0
    assert any("holdings are excluded" in warning and "binance:BTC" in warning for warning in snapshot["warnings"])
    assert service.history() == []

    # Older versions stored this exact shape with complete=true. Do not use
    # such a row as a valid history point after upgrading.
    service.store.save_snapshot(
        {**snapshot, "snapshot_id": "old-mislabeled-row", "complete": True}
    )
    assert service.history() == []
    assert service.store.latest(complete_only=True) is None


def test_unpriced_ibkr_position_keeps_reported_account_total_complete(tmp_path):
    settings = _settings_store(tmp_path)
    settings.save(
        {
            "display_currency": "USD",
            "sources": [{"connection_id": "ibkr", "label": "IBKR", "order": 0}],
        }
    )

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=lambda _profile_id: {
            "account": "U123", "summary": [
                {"tag": "NetLiquidation", "value": "1000", "currency": "USD"}
            ]
        },
        get_positions=lambda _profile_id: {
            "account": "U123", "positions": [
                {
                    "symbol": "AAPL",
                    "sec_type": "STK",
                    "exchange": "SMART",
                    "currency": "USD",
                    "position": 2,
                    "avg_cost": 100,
                }
            ]
        },
        get_quote=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("quote unavailable")
        ),
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-09-17T00:00:00+08:00",
        ),
    )

    snapshot = service.refresh()

    assert snapshot["complete"] is True
    assert snapshot["totals"]["usd"] == 1000.0
    assert snapshot["positions"][0]["priced"] is False
    assert len(service.history()) == 1
    assert service.store.latest(complete_only=True) is not None


def test_latest_enriches_legacy_snapshot_with_current_compatibility(tmp_path):
    store = PortfolioStore(tmp_path / "portfolio.sqlite3")
    settings = _settings_store(tmp_path)
    store.save_snapshot(
        {
            "snapshot_id": "legacy-snapshot",
            "valuation_version": portfolio_service.PORTFOLIO_VALUATION_VERSION,
            "created_at": "2026-08-09T00:00:00+00:00",
            "complete": True,
            "totals": {"usd": 0, "cny": 0},
            "accounts": [
                {"source_id": source, "broker": source, "status": "ok"} for source in ("ibkr", "longbridge", "binance")
            ],
            "positions": [],
            "warnings": [],
        }
    )

    service = PortfolioService(store, settings_store=settings)
    assert service.latest() is None  # Previous Binance totals used a fixed USDT peg.
    settings.save({"sources": settings.load().to_dict()["sources"][:2]})
    store.save_snapshot({
        "snapshot_id": "legacy-compatible",
        "valuation_version": portfolio_service.PORTFOLIO_VALUATION_VERSION,
        "created_at": "2026-08-10T00:00:00+00:00",
        "complete": True, "totals": {"usd": 0, "cny": 0},
        "accounts": [{"source_id": b, "broker": b, "status": "ok"} for b in ("ibkr", "longbridge")],
        "positions": [], "warnings": [],
    })
    # A pre-environment Longbridge capture cannot identify its credential route.
    assert service.latest() is None
    legacy = store.get("legacy-compatible")
    assert legacy and service.snapshot_by_id("legacy-compatible") is None
    assert service.latest() is None
    legacy["accounts"][0]["binding_key"] = settings.connection_store.get("ibkr").binding_key
    legacy["accounts"][1]["binding_key"] = settings.connection_store.get("longbridge").binding_key
    store.save_snapshot(dict(legacy, snapshot_id="bound"))
    latest = service.latest()
    assert latest is not None
    assert {row["portfolio_compatibility"]["level"] for row in latest["accounts"]} == {"native"}


def test_partial_refresh_is_saved_and_marked_incomplete(tmp_path):
    def get_account(profile_id):
        if profile_id.startswith("longbridge"):
            raise ConnectionError("offline")
        return {"account": "U123", "summary": []}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=get_account,
        get_positions=lambda profile_id: {"account": "U123", "positions": []},
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()
    assert snapshot["complete"] is False
    assert any("longbridge" in warning.lower() for warning in snapshot["warnings"])


def test_a_positions_read_without_a_positions_list_is_an_error_not_an_empty_source(tmp_path):
    def get_positions(profile_id):
        if profile_id.startswith("ibkr"):
            return {"account": "U123", "status": "ok", "structured_content": "positions table rendered as text"}
        return {**(_BINANCE if profile_id.startswith("binance") else {}), "positions": []}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=lambda profile_id: _BINANCE if profile_id.startswith("binance") else {"account": "U123", "summary": []},
        get_positions=get_positions,
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()

    assert snapshot["complete"] is False
    statuses = {row["broker"]: row["status"] for row in snapshot["accounts"]}
    assert statuses["ibkr"] == "error"
    assert {broker: status for broker, status in statuses.items() if broker != "ibkr"} == {
        "longbridge": "ok",
        "binance": "ok",
    }
    ibkr = next(row for row in snapshot["accounts"] if row["broker"] == "ibkr")
    assert "must contain a list" in ibkr["error"]


def test_unrated_balance_currency_fails_only_that_source(tmp_path):
    """A missing FX rate must not discard healthy sources in the same refresh."""

    def get_account(profile_id):
        if profile_id.startswith("ibkr"):
            return {
                "account": "U123", "summary": [
                    {
                        "tag": "NetLiquidation",
                        "value": "1000",
                        "currency": "USD",
                    }
                ]
            }
        if profile_id.startswith("longbridge"):
            return {
                "balances": [
                    {
                        "net_assets": "5000",
                        "total_cash": "1000",
                        "currency": "SGD",
                    }
                ]
            }
        return {"balances": []}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=get_account,
        get_positions=lambda profile_id: {"account": "U123", "positions": []},
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()

    assert snapshot["complete"] is False
    ibkr = next(row for row in snapshot["accounts"] if row["broker"] == "ibkr")
    longbridge = next(
        row for row in snapshot["accounts"] if row["broker"] == "longbridge"
    )
    assert ibkr["status"] == "ok"
    assert ibkr["total_usd"] == 1000.0
    assert longbridge["status"] == "error"
    assert longbridge["total_usd"] is None
    assert "SGD" in longbridge["error"]
    assert snapshot["totals"]["usd"] == 1000.0


def test_display_currency_without_production_rate_is_rejected_on_save(tmp_path):
    store = PortfolioSettingsStore(tmp_path / "portfolio.json")
    with pytest.raises(ValueError, match="AED.*no production FX rate"):
        store.save({"display_currency": "AED", "sources": []})


def test_failed_source_is_excluded_from_totals_and_reports_its_last_success(tmp_path):
    """A source that fails contributes nothing; only its last-healthy time survives."""
    offline = False

    def get_account(profile_id):
        if profile_id.startswith("binance"):
            return _BINANCE
        if offline and profile_id.startswith("ibkr"):
            raise ConnectionError("offline")
        if profile_id.startswith("ibkr"):
            return {"account": "U123", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}]}
        return {"account": "U123", "summary": []}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=get_account,
        get_positions=lambda profile_id: {
            **(_BINANCE if profile_id.startswith("binance") else {}),
            "account": "U123", "positions": (
                [
                    {
                        "symbol": "AAPL",
                        "sec_type": "STK",
                        "exchange": "SMART",
                        "currency": "USD",
                        "position": 2,
                        "avg_cost": 100,
                    }
                ]
                if profile_id.startswith("ibkr")
                else []
            ),
        },
        get_quote=lambda *args, **kwargs: {"quote": {"last": 150}},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )
    complete = service.refresh()
    offline = True
    partial = service.refresh()

    ibkr = next(item for item in partial["accounts"] if item["broker"] == "ibkr")
    assert complete["complete"] is True
    assert complete["totals"]["usd"] == 1000.0

    # The failed source is an error, not a quietly shorter portfolio: its cached
    # value is never added back into any aggregate.
    assert partial["complete"] is False
    assert partial["totals"]["usd"] == 0.0
    assert partial["totals"]["cny"] == 0.0
    assert ibkr["status"] == "error"
    assert ibkr["error_code"] == "ConnectionError"
    assert ibkr["failure_kind"] == "transient"
    assert ibkr["reconnect_required"] is False
    assert ibkr["total_usd"] is None
    assert ibkr["total_cny"] is None
    assert ibkr["position_count"] == 0
    assert [item["broker"] for item in partial["positions"] if item["broker"] == "ibkr"] == []
    assert [item for item in partial["combined_holdings"] if "ibkr" in item["brokers"]] == []
    assert partial["valuation"]["priced_usd"] == 0.0

    # ...but the dashboard can still say when that source was last healthy.
    assert ibkr["last_success_at"] == complete["created_at"]

    # No account carries the removed cached/stale state.
    assert {item["status"] for item in partial["accounts"]} == {"ok", "error"}
    assert all("data_state" not in item for item in partial["accounts"])
    assert all("stale" not in item for item in partial["positions"])

    excluded = [warning for warning in partial["warnings"] if "excluded" in warning.lower()]
    assert len(excluded) == 1
    assert "IBKR" in excluded[0]

    # A failed gateway cannot confirm the current login. Preserve the stored
    # point but only show it again after that same account is confirmed.
    assert service.history() == []
    assert len(service.store.history(complete_only=False)) == 2
    offline = False
    recovered = service.refresh()
    assert [item["id"] for item in service.history()] == [complete["snapshot_id"], recovered["snapshot_id"]]


def test_a_source_that_never_succeeded_reports_no_last_success_time(tmp_path):
    """last_success_at is None rather than invented when no healthy snapshot exists."""

    def get_account(profile_id):
        if profile_id.startswith("ibkr"):
            raise ConnectionError("offline")
        return {"account": "U123", "summary": []}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=get_account,
        get_positions=lambda profile_id: {"positions": []},
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()
    ibkr = next(item for item in snapshot["accounts"] if item["broker"] == "ibkr")
    assert ibkr["status"] == "error"
    assert ibkr["last_success_at"] is None


def test_remote_mcp_sources_are_read_without_an_interactive_oauth_prompt(tmp_path, monkeypatch):
    """A dashboard refresh must never be able to pop a browser, for any connector."""
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("remote", "alpaca-live-sdk-readonly", "Remote")
    settings.save(
        {
            "display_currency": "USD",
            "sources": [{"connection_id": "remote", "label": "Remote", "order": 0}],
        }
    )
    # A read-only remote_mcp profile whose connector is deliberately not IBKR:
    # the non-interactive read is a property of the transport, not of a broker.
    remote = TradingProfile(
        id="alpaca-live-sdk-readonly",
        connector="examplebroker",
        label="Example remote MCP",
        environment="live",
        transport="remote_mcp",
        capabilities=("account.read", "positions.read"),
        readonly=True,
    )
    monkeypatch.setattr(portfolio_service, "profile_by_id", lambda _: remote)

    seen: list[tuple[str, dict]] = []

    def get_account(profile_id, **options):
        seen.append(("account", options))
        return {"account": {"portfolio_value": "500", "currency": "USD"}}

    def get_positions(profile_id, **options):
        seen.append(("positions", options))
        return {"positions": [{"symbol": "AAPL", "quantity": "2", "market_price": "250"}]}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=get_account,
        get_positions=get_positions,
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )
    snapshot = service.refresh()

    assert snapshot["complete"] is True
    assert [call for call, _ in seen] == ["account", "positions"]
    assert [options for _, options in seen] == [
        {"interactive_oauth": False},
        {"interactive_oauth": False},
    ]


def test_remote_mcp_authorization_failure_is_the_only_reconnectable_failure(
    tmp_path, monkeypatch
):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("remote", "alpaca-live-sdk-readonly", "Remote")
    settings.save(
        {
            "display_currency": "USD",
            "sources": [
                {"connection_id": "remote", "label": "Remote", "order": 0}
            ],
        }
    )
    remote = TradingProfile(
        id="alpaca-live-sdk-readonly",
        connector="examplebroker",
        label="Example remote MCP",
        environment="live",
        transport="remote_mcp",
        capabilities=("account.read", "positions.read"),
        readonly=True,
    )
    monkeypatch.setattr(portfolio_service, "profile_by_id", lambda _: remote)

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=lambda *args, **kwargs: {
            "status": "not_authorized",
            "error": "OAuth authorization required",
        },
        get_positions=lambda *args, **kwargs: {"positions": []},
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()
    account = snapshot["accounts"][0]

    assert account["status"] == "error"
    assert account["failure_kind"] == "authorization"
    assert account["reconnect_required"] is True


def test_analysis_context_supplies_risk_xray_arguments(tmp_path, usdt_quote):
    """The portfolio feeds the existing risk x-ray; it does not reimplement it."""
    accounts = {
        "ibkr-live-local-readonly": {"account": "U123", "summary": [{"tag": "NetLiquidation", "value": "300", "currency": "USD"}]},
        "longbridge-live-sdk-readonly": {"balances": [{"net_assets": "3900", "currency": "HKD"}]},
        "binance-live-sdk-readonly": {**_BINANCE, "balances": []},
    }
    positions = {
        "ibkr-live-local-readonly": {
            "account": "U123", "positions": [
                {
                    "symbol": "AAPL",
                    "sec_type": "STK",
                    "exchange": "SMART",
                    "currency": "USD",
                    "position": 2,
                    "avg_cost": 100,
                }
            ]
        },
        "longbridge-live-sdk-readonly": {
            "positions": [
                {
                    "symbol": "700.HK",
                    "symbol_name": "Tencent",
                    "quantity": 10,
                    "cost_price": 300,
                    "currency": "HKD",
                    "market": "HK",
                }
            ]
        },
        "binance-live-sdk-readonly": {**_BINANCE,
            "positions": [
                {"symbol": "BTC", "quantity": 0.1, "free": 0.1, "used": 0},
                {"symbol": "USDT", "quantity": 50, "free": 50, "used": 0},
            ]
        },
    }

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=lambda profile_id: accounts[profile_id],
        get_positions=lambda profile_id: positions[profile_id],
        get_quote=lambda symbol, profile_id, **kwargs: {
            "status": "ok", "symbol": symbol, "quote": {"last": {"AAPL": 150, "700.HK": 390, "BTC/USDT": 60000}[symbol]}
        },
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )
    snapshot = service.refresh()
    args = service.analysis_context()["risk_xray_args"]
    review = service.review({"snapshot_id": snapshot["snapshot_id"]})
    assert len(review["accounts"]) == len(snapshot["accounts"])
    assert not any(r["write_verified"] for r in review["accounts"])
    assert {r["symbol"] for r in review["book"]["rows"] if r["symbol"]} >= set(args["symbols"])

    # Symbols carry the market suffix the risk x-ray's loaders route on: a bare
    # "AAPL" is read as an A-share code by src.market_data.detect_source.
    assert args["symbols"] == ["700.HK", "AAPL.US"]
    assert set(args["weights"]) == set(args["symbols"])
    assert args["weights"]["700.HK"] == pytest.approx(0.625)
    assert args["weights"]["AAPL.US"] == pytest.approx(0.375)
    assert sum(args["weights"].values()) == pytest.approx(1.0)
    # Crypto and stablecoins are not priced by the daily-bar loaders.
    assert not any("BTC" in symbol for symbol in args["symbols"])
    assert not any("USDT" in symbol for symbol in args["symbols"])


def test_risk_xray_arguments_are_empty_when_nothing_priced_can_be_routed(tmp_path):
    """An unroutable or unpriced book yields no arguments instead of a guess."""
    assert PortfolioService._risk_xray_args(
        [
            {"symbol": "AAPL", "asset_type": "stock", "priced": False, "market_value_usd": 0},
            {
                "symbol": "BTC",
                "asset_type": "crypto",
                "priced": True,
                "market_value_usd": 6000,
                "currency": "USD",
            },
            {
                "symbol": "0700",
                "asset_type": "stock",
                "priced": True,
                "market_value_usd": 500,
                "currency": "JPY",
                "market": "TSE",
            },
        ]
    ) == {"symbols": [], "weights": {}}


def test_generic_readonly_profile_uses_common_account_and_position_fields(tmp_path):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure(
        "main-stocks",
        "alpaca-live-sdk-readonly",
        "Main stocks",
    )
    settings.save(
        {
            "display_currency": "CNY",
            "sources": [
                {
                    "connection_id": "main-stocks",
                    "label": "Main stocks",
                    "enabled": True,
                    "order": 0,
                    "include_cash": False,
                }
            ],
        }
    )
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=lambda profile_id: {"account": {"account_number": "TEST", "portfolio_value": "1000", "cash": "200", "currency": "USD"}},
        get_positions=lambda profile_id: {
            "positions": [
                {
                    "symbol": "AAPL",
                    "quantity": "4",
                    "average_cost": "150",
                    "current_price": "200",
                    "market_value": "800",
                }
            ]
        },
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-09T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()
    account = snapshot["accounts"][0]
    position = snapshot["positions"][0]
    assert snapshot["display_currency"] == "CNY"
    assert snapshot["totals"]["usd"] == 800.0
    assert account["source_id"] == "main-stocks"
    assert account["cash_usd"] == 0.0
    row = service.accounts()["accounts"][0]
    assert row["nav"] is row["cash"] is row["risk"] is row["exposure"] is None
    assert row["valuation_basis"] == account["valuation_basis"] == "cash_excluded"
    assert row["included_value"] == row["history"][-1]["included_value"] == 800
    assert row["history"][-1]["nav"] is None
    assert service.analysis_context()["account_allocation"][0]["valuation_basis"] == "cash_excluded"
    assert position["source_label"] == "Main stocks"
    assert position["market_value_usd"] == 800.0


def test_okx_spot_balances_flow_through_the_generic_portfolio_contract(tmp_path):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure(
        "okx-spot",
        "okx-live-sdk-readonly",
        "OKX Spot",
    )
    settings.save(
        {
            "display_currency": "USD",
            "sources": [
                {
                    "connection_id": "okx-spot",
                    "label": "OKX Spot",
                    "enabled": True,
                    "order": 0,
                    "include_cash": True,
                }
            ],
        }
    )
    header = dict(account_scope="b" * 64, is_demo=False, profile="live-readonly", spot_mode=True)
    quoted = []

    def get_quote(symbol, profile_id, **kwargs):
        quoted.append((symbol, profile_id))
        return {"quote": {"last": "40000"}}

    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=settings,
        get_account=lambda profile_id: {
            **header,
            "account": {
                "total_equity": "60250",
                "details": [
                    {"currency": "BTC", "equity": "1.5", "equity_usd": "60001", "available": "1.5"},
                    {"currency": "USDT", "equity": "250", "equity_usd": "249", "available": "250"},
                ],
            }
        },
        get_positions=lambda profile_id: {**header, "positions": []},
        get_quote=get_quote,
        fx_fetcher=lambda: (
            Decimal("7.2"),
            Decimal("7.8"),
            "2026-08-25T00:00:00+00:00",
        ),
    )

    snapshot = service.refresh()

    assert snapshot["complete"] is True
    assert snapshot["totals"]["usd"] == 60250.0
    assert [row["symbol"] for row in snapshot["positions"]] == ["BTC", "USDT"]
    assert not quoted
    assert [r["market_value_usd"] for r in snapshot["positions"]] == [60001, 249]
    assert snapshot["accounts"][0]["observed_account_key"]
    assert snapshot["accounts"][0]["portfolio_compatibility"]["level"] == ("contract_tested")
    assert not any("USDT" in warning for warning in snapshot["warnings"])


def test_auth_metadata_describes_the_profile_without_claiming_key_permissions():
    profile = TradingProfile(
        id="example-live-readonly",
        connector="example",
        label="Example",
        environment="live",
        transport="broker_sdk",
        capabilities=("account.read", "positions.read"),
        readonly=True,
        notes="Use credentials configured by the local operator.",
    )

    assert auth_metadata(profile) == {
        "method": "API credentials",
        "renewal": "provider_managed",
        "readonly": True,
        "detail": "Use credentials configured by the local operator.",
    }


def _reconnect_service(tmp_path):
    return PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=lambda *_args, **_kwargs: {},
        get_positions=lambda *_args, **_kwargs: {},
        get_quote=lambda *_args, **_kwargs: {},
    )


def _oauth_profile():
    return TradingProfile(
        id="ibkr-live-official-mcp-readonly",
        connector="ibkr",
        label="IBKR OAuth",
        environment="live",
        transport="remote_mcp",
        capabilities=("account.read", "positions.read"),
        readonly=True,
    )


def test_reconnect_rejects_an_occupied_oauth_callback_port(monkeypatch, tmp_path):
    monkeypatch.setattr(portfolio_service, "profile_by_id", lambda *_: _oauth_profile())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        callback_port = listener.getsockname()[1]
        from src.config.schema import MCPServerConfig

        server = MCPServerConfig(type="sse", url="https://example.invalid",
                                 auth={"type": "oauth", "callback_port": callback_port})
        monkeypatch.setattr(
            "src.config.loader.load_agent_config",
            lambda: SimpleNamespace(mcp_servers={"ibkr": server}),
        )

        with pytest.raises(RuntimeError, match=str(callback_port)):
            _reconnect_service(tmp_path).reconnect_source("ibkr")


def test_reconnect_contains_callback_server_system_exit(monkeypatch, tmp_path):
    monkeypatch.setattr(portfolio_service, "profile_by_id", lambda *_: _oauth_profile())
    from src.config.schema import MCPServerConfig

    server = MCPServerConfig(type="sse", url="https://example.invalid", auth={"type": "oauth"})
    monkeypatch.setattr(
        "src.config.loader.load_agent_config",
        lambda: SimpleNamespace(mcp_servers={"ibkr": server}),
    )

    class FailingAdapter:
        def __init__(self, *_args, **_kwargs):
            pass

        def discover_tools(self):
            raise BaseExceptionGroup("callback startup", [SystemExit(3)])

    monkeypatch.setattr("src.tools.mcp.MCPServerAdapter", FailingAdapter)

    with pytest.raises(RuntimeError, match="stopped safely"):
        _reconnect_service(tmp_path).reconnect_source("ibkr")


def _pinned_service(tmp_path, nav):
    accounts = {
        "ibkr-live-local-readonly": {"account": "U123", "summary": [{"tag": "NetLiquidation", "value": nav, "currency": "USD"}]},
        "longbridge-live-sdk-readonly": {"balances": []},
        "binance-live-sdk-readonly": {**_BINANCE, "balances": []},
    }
    positions = {
        "ibkr-live-local-readonly": {
            "account": "U123", "positions": [
                {"symbol": "AAPL", "sec_type": "STK", "exchange": "SMART", "currency": "USD", "position": 2, "avg_cost": 100}
            ]
        },
        "longbridge-live-sdk-readonly": {"positions": []},
        "binance-live-sdk-readonly": {**_BINANCE, "positions": []},
    }
    return PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=lambda profile_id: accounts[profile_id],
        get_positions=lambda profile_id: positions[profile_id],
        get_quote=lambda symbol, profile_id, **kwargs: {"quote": {"last": 150}},
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-08-09T00:00:00+00:00"),
    ), accounts


def test_analysis_context_can_be_pinned_to_a_stored_snapshot(tmp_path):
    """A later refresh must not move a read that names its snapshot."""
    service, accounts = _pinned_service(tmp_path, "300")
    first = service.refresh()
    accounts["ibkr-live-local-readonly"]["summary"][0]["value"] = "450"
    second = service.refresh()
    assert second["snapshot_id"] != first["snapshot_id"]

    latest = service.analysis_context()
    pinned = service.analysis_context(snapshot_id=first["snapshot_id"])

    assert latest["snapshot_id"] == second["snapshot_id"]
    assert latest["read_identity"]["mode"] == "latest"
    assert pinned["snapshot_id"] == first["snapshot_id"]
    assert pinned["read_identity"] == {
        "mode": "pinned",
        "snapshot_id": first["snapshot_id"],
        "as_of": first["created_at"],
        "valuation_version": first["valuation_version"],
    }
    assert pinned["totals"] == first["totals"]
    assert pinned["totals"] != latest["totals"]
    assert service.analysis_context(snapshot_id="missing") is None
    assert service.analysis_context(snapshot_id="") is None


def test_a_pinned_read_hides_a_snapshot_that_includes_a_disabled_source(tmp_path):
    service, _ = _pinned_service(tmp_path, "300")
    snapshot = service.refresh()
    assert service.analysis_context(snapshot_id=snapshot["snapshot_id"]) is not None

    settings = service.settings_store.load()
    service.settings_store.save(
        {
            "display_currency": "USD",
            "sources": [
                {
                    "connection_id": source.connection_id,
                    "label": source.label,
                    "order": index,
                    "enabled": source.id != "ibkr",
                }
                for index, source in enumerate(settings.sources)
            ],
        }
    )

    assert service.analysis_context(snapshot_id=snapshot["snapshot_id"]) is None


@pytest.mark.parametrize("old_version", [1, 3])
def test_a_pinned_read_refuses_a_snapshot_valued_under_another_contract(tmp_path, old_version):
    service, _ = _pinned_service(tmp_path, "300")
    snapshot = service.refresh()
    service.store.save_snapshot({**snapshot, "snapshot_id": "old-contract", "valuation_version": old_version})

    assert service.analysis_context(snapshot_id="old-contract") is None


@pytest.mark.parametrize("rate,expected", [("8", "800"), ("7.5", "750.0"), (None, None), ("NaN", None), (0, None)])
def test_history_uses_the_saved_hkd_rate(tmp_path, rate, expected):
    store = PortfolioStore(tmp_path / "history.sqlite3")
    store.save_snapshot({
        "snapshot_id": "snapshot", "created_at": "2026-10-13T00:00:00Z",
        "complete": True, "totals": {"usd": 100, "cny": 700},
        "fx": {"usd_hkd": rate},
    })
    point = store.history()[0]
    assert point["total_hkd"] == expected
    assert point["total_usd"] == "100"
    assert point["total_cny"] == "700"


@pytest.mark.parametrize("broker", ["tiger", "alpaca"])
def test_repeated_or_switched_sdk_accounts_do_not_merge(tmp_path, broker):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    for key in ("primary", "duplicate"):
        settings.connection_store.ensure(key, f"{broker}-live-sdk-readonly", key)
    sources = [{"connection_id": key, "label": key} for key in ("primary", "duplicate")]
    settings.save({"sources": sources[:1]})
    account = "PRIVATE123"
    positions_account = account

    def snapshot(profile):
        if broker == "tiger":
            return {"account": account, "assets": [{"currency": "USD", "net_liquidation": 500}]}
        return {"account": {"account_number": account, "currency": "USD", "equity": 500}}

    service = PortfolioService(
        PortfolioStore(tmp_path / "accounts.sqlite3"), settings_store=settings,
        get_account=snapshot, get_positions=lambda profile: {"account": positions_account, "positions": []},
        fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00"),
    )
    first = service.refresh()
    assert first["complete"] and account not in str(first)
    if broker == "tiger":
        legacy = dict(first["accounts"][0])
        legacy["portfolio_compatibility"] = dict(legacy["portfolio_compatibility"], contract_version=1)
        service.store.save_snapshot({**first, "accounts": [legacy], "snapshot_id": "legacy-tiger"})
        assert service.snapshot_by_id("legacy-tiger") is None
        assert [item["id"] for item in service.history()] == [first["snapshot_id"]]
    settings.save({"sources": sources})
    duplicate = service.refresh()
    assert not duplicate["complete"] and duplicate["totals"]["usd"] == 500
    settings.save({"sources": sources[:1]})
    account = "PRIVATE456"
    if broker == "tiger":
        assert not service.refresh()["complete"]
    positions_account = account
    second = service.refresh()
    assert second["complete"] and account not in str(second)
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert [entry["id"] for entry in service.history()] == [second["snapshot_id"]]


@pytest.mark.parametrize("include_cash", [True, False])
def test_alpaca_reported_equity_never_becomes_holdings_value(tmp_path, include_cash):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("stocks", "alpaca-live-sdk-readonly", "Stocks")
    settings.save({"sources": [{"connection_id": "stocks", "label": "Stocks", "include_cash": include_cash}]})
    account = {"account_number": "TEST", "currency": "USD", "cash": "-100"}
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
        get_account=lambda profile: {"account": account},
        get_positions=lambda profile: {"positions": [{"symbol": "AAPL", "quantity": 1, "current_price": 100}]},
        fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00"),
    )
    for invalid in (None, "", "NaN", "Infinity", "bad"):
        account["equity"] = invalid
        assert not service.refresh()["complete"]
    assert service.history() == []
    account["portfolio_value"] = "0"
    account["equity"] = None
    zero = service.refresh()
    assert zero["complete"] and zero["totals"]["usd"] == 0
    assert zero["accounts"][0]["priced_value_usd"] == 100
    zero["accounts"][0]["portfolio_compatibility"]["contract_version"] = 1
    service.store.save_snapshot({**zero, "snapshot_id": "legacy-equity"})
    assert service.snapshot_by_id("legacy-equity") is None
    account["equity"] = "-12.50"
    account["cash"] = "-112.50"
    debt = service.refresh()
    assert debt["complete"] and debt["totals"]["usd"] == -12.5
    assert {point["id"] for point in service.history()} == {zero["snapshot_id"], debt["snapshot_id"]}


def _mt5_snapshot(tmp_path, *, equity=7800, book=None, notional=5400):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("terminal", "mt5-live-sdk-readonly", "Terminal")
    settings.save({"sources": [{"connection_id": "terminal", "label": "Terminal"}]})
    header = dict(profile="live-readonly", is_demo=False, account_scope="a" * 64)
    positions = [
        dict(ticket=i, symbol="EURUSDm", side=side, volume=0.05,
             price_open=1.05, price_current=1.08, market_value=notional)
        for i, side in enumerate(("buy", "sell"), 1)
    ]
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
        get_account=lambda _: {**header, "account": {"currency": "HKD", "equity": equity}},
        get_positions=lambda _: {**header, "positions": positions, **(book or {})},
        get_quote=lambda *args, **kwargs: pytest.fail("Do not use spot quotes to price lots"),
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-12-15T00:00:00+00:00"),
    )
    return service.refresh()


def test_mt5_equity_and_gross_ticket_risk_are_separate(tmp_path):
    from src.portfolio.accounts import account_overview

    snapshot = _mt5_snapshot(tmp_path)
    account = snapshot["accounts"][0]
    assert account["total_usd"] == 1000
    assert account["observed_account_key"]
    assert account["priced_value_usd"] == 0
    assert sorted(p["contract_exposure_usd"] for p in snapshot["positions"]) == [-5400, 5400]
    assert all(not p["priced"] for p in snapshot["positions"])
    row = account_overview(snapshot)["accounts"][0]
    assert row["cash"] is None and row["invested"] is None
    assert row["risk"]["gross"] == 10.8
    assert row["risk"]["short"] == row["risk"]["long"] == 5.4
    assert row["risk"]["currency_net"] == {}


@pytest.mark.parametrize("equity", [0, -780])
def test_mt5_never_replaces_margin_equity_with_holdings(tmp_path, equity):
    snapshot = _mt5_snapshot(tmp_path, equity=equity)
    assert snapshot["accounts"][0]["total_usd"] == equity / 7.8


@pytest.mark.parametrize("book", [{"account_scope": "b" * 64}, {"is_demo": True}, {"profile": "live"}])
def test_mt5_rejects_other_terminal_book(tmp_path, book):
    snapshot = _mt5_snapshot(tmp_path, book=book)
    assert not snapshot["complete"] and not snapshot["positions"]


def test_mt5_unpriced_contract_suppresses_risk(tmp_path):
    from src.portfolio.accounts import account_overview

    snapshot = _mt5_snapshot(tmp_path, notional=None)
    assert snapshot["accounts"][0]["total_usd"] == 1000
    assert account_overview(snapshot)["accounts"][0]["risk"] is None


@pytest.mark.parametrize("mismatch", [None, "account_scope", "is_testnet", "balance_digest", "profile"])
def test_binance_usd_reference_keeps_asset_exposures(tmp_path, monkeypatch, mismatch):
    from src.portfolio.accounts import account_overview
    from src.trading.connectors.binance import spot

    settings = _settings_store(tmp_path)
    settings.save({"sources": [{"connection_id": "binance", "label": "Spot"}]})
    book = {**_BINANCE, "positions": [
        {"symbol": "BTC", "quantity": 1}, {"symbol": "USDT", "quantity": 25},
        {"symbol": "USDC", "quantity": 50},
    ]}
    if mismatch:
        book[mismatch] = True if mismatch == "is_testnet" else "changed"
    monkeypatch.setattr(spot, "usdt_reference", lambda: (Decimal("0.98"), "2026-12-01T00:00:00Z"))
    service = PortfolioService(
        PortfolioStore(tmp_path / "snapshot.sqlite3"), settings_store=settings,
        get_account=lambda _: {**_BINANCE, "balances": []}, get_positions=lambda _: book,
        get_quote=lambda symbol, profile_id, **kw: {"symbol": symbol, "status": "ok",
                                        "quote": {"last": {"BTC/USDT": 50, "USDC/USDT": .5}[symbol]}},
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-12-01T00:00:00Z"),
    )
    snapshot = service.refresh()
    if mismatch:
        assert not snapshot["complete"] and not snapshot["positions"]
        return
    assert snapshot["totals"]["usd"] == 98
    assert snapshot["warning_details"][0]["rate"] == "0.98"
    assert account_overview(snapshot)["accounts"][0]["risk"]["currency_net"] == {
        "BTC": .5, "USDT": .25, "USDC": .25,
    }


def test_competing_refresh_cannot_publish_or_fetch_fx(tmp_path):
    settings = _settings_store(tmp_path)
    settings.save({"sources": [{"connection_id": "longbridge", "label": "Longbridge"}]})
    path = tmp_path / "portfolio.sqlite3"
    calls = []
    rates = (Decimal("7.2"), Decimal("7.8"), "2026-08-09T00:00:00+00:00")

    def reader(name, fetch):
        return PortfolioService(
            PortfolioStore(path),
            settings_store=settings,
            fx_fetcher=fetch,
            get_account=lambda _: calls.append(name) or {"balances": [{"net_assets": "7800", "currency": "HKD"}]},
            get_positions=lambda _: {"positions": []},
        )

    other = reader("second", lambda: calls.append("FX") or rates)
    failures = []

    def slow_fx():
        try:
            other.refresh()
        except RuntimeError as exc:
            failures.append(str(exc))
        return rates

    first = reader("first", slow_fx)
    snapshot = first.refresh()
    assert calls == ["first"]
    assert failures and "already running" in failures[0]
    assert snapshot["complete"] and other.latest() == snapshot
    assert other.refresh()["complete"]
    assert calls == ["first", "FX", "second"]


@pytest.mark.parametrize("broker", ["ibkr", "longbridge", "binance"])
def test_legacy_config_replacement_retires_portfolio_reads(tmp_path, monkeypatch, broker):
    from src.trading.connectors.ibkr import local
    from src.trading.service import _sdk_module

    module = local if broker == "ibkr" else _sdk_module(broker)
    path = tmp_path / "local-read.json"
    monkeypatch.setattr(module, "config_path", lambda: path)
    path.write_text('{"account":"U123"}')
    service, _ = _pinned_service(tmp_path, "300")
    first = service.refresh()
    sid = first["snapshot_id"]
    assert service.latest() and service.snapshot_by_id(sid) and service.history()
    replacement = tmp_path / "replacement"
    replacement.write_text('{"account":"U124"}')
    replacement.replace(path)
    assert service.latest() is None
    assert service.snapshot_by_id(sid) is None
    assert service.analysis_context(snapshot_id=sid) is None
    assert service.history() == []
    assert service.store.get(sid) is not None
    second = service.refresh()
    assert [item["id"] for item in service.history()] == [second["snapshot_id"]]
    path.unlink()
    assert service.latest() is None and service.history() == []


def test_gateway_configuration_change_between_reads_cannot_commit(tmp_path, monkeypatch):
    from src.trading.connectors.ibkr import local

    path = tmp_path / "ibkr.json"
    monkeypatch.setattr(local, "config_path", lambda: path)
    service, accounts = _pinned_service(tmp_path, "300")

    def read(profile):
        if profile == "ibkr-live-local-readonly":
            path.write_text('{"account":"U124"}')
        return accounts[profile]

    service._get_account = read
    with pytest.raises(RuntimeError, match="settings changed"):
        service.refresh()
    assert service.store.latest() is None


def test_incomplete_multi_account_listing_has_no_combined_weight_or_risk_input(monkeypatch):
    rows = [
        dict(broker="longbridge", symbol="700.HK", market="HK", currency="HKD", asset_type="stock",
             priced=False, market_value_usd=0),
        dict(broker="longbridge", symbol="0700.HK", market="HK", currency="HKD", asset_type="stock",
             quantity=5, market_price=80, priced=True, market_value_usd=50),
        dict(broker="longbridge", symbol="MSFT.US", market="US", currency="USD", asset_type="stock",
             quantity=1, market_price=20, priced=True, market_value_usd=20),
    ]
    service = PortfolioService()
    snapshot = dict(snapshot_id="mixed", positions=rows, totals={"usd": 100, "display": 100}, accounts=[], created_at="2026-12-01",
                    fx={"rates": {"USD": 1, "HKD": 8}},
                    combined_holdings=service._combine_holdings(rows), warnings=[], complete=True)
    monkeypatch.setattr(service, "latest", lambda: snapshot)
    context = service.analysis_context()
    holdings = {row["canonical_id"]: row for row in context["holdings"]}
    assert holdings["HK:700"]["weight"] is holdings["HK:700"]["market_value_usd"] is None
    assert holdings["US:MSFT"]["weight"] == 0.2
    assert context["risk_xray_args"] == {"symbols": ["MSFT.US"], "weights": {"MSFT.US": 1.0}}


@pytest.mark.parametrize("missing_first", [True, False])
def test_partial_cost_does_not_reduce_weight_or_fabricate_combined_gain(tmp_path, monkeypatch, missing_first):
    import json
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    profiles = ("ibkr-live-local-readonly", "longbridge-live-sdk-readonly")
    books = {
        profiles[0]: {"account": "U123", "summary": [{"tag": "NetLiquidation", "currency": "USD", "value": 200}]},
        profiles[1]: {"balances": [{"currency": "USD", "net_assets": 200, "total_cash": 0}]},
    }
    service = PortfolioService(
        get_account=books.get,
        get_positions=lambda profile: (
            {"account": "U123", "positions": [{"symbol": "AAPL", "position": 2, "market_price": 100,
             "sec_type": "STK", "exchange": "NYSE", "currency": "USD", "avg_cost": None if missing_first else 90}]}
            if profile == profiles[0] else {"positions": [{"symbol": "AAPL.US", "market": "US", "quantity": 2,
             "currency": "USD", "cost_price": 90 if missing_first else None}]}
        ),
        get_longbridge_quotes=lambda symbols: {"quotes": [{"symbol": "AAPL.US", "last": 100}]},
        fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-15T00:00:00Z"),
    )
    for name, profile in zip(("a", "b"), profiles, strict=True):
        service.settings_store.connection_store.create(name, profile, name)
    service.settings_store.save({"sources": [{"connection_id": name} for name in ("a", "b")]})
    snap = service.refresh()
    assert snap["complete"] and snap["totals"]["usd"] == 400, snap["warnings"]
    combined, = snap["combined_holdings"]
    assert combined["unrealized_pnl_usd"] is None
    assert combined["market_value_usd"] == 400
    legacy = dict(snap, snapshot_id="old", combined_holdings=[dict(combined, unrealized_pnl_usd=20)])
    service.store.save_snapshot(legacy)
    assert service.snapshot_by_id("old")["combined_holdings"][0]["unrealized_pnl_usd"] == 20
    for params in ({}, {"snapshot_id": "old"}):
        context = json.loads(PortfolioSummaryTool().execute(**params))["context"]
        row, = context["holdings"]
        assert row["weight"] == 1 and row["unrealized_pnl_usd"] is None
        assert context["risk_xray_args"]["weights"] == {"AAPL.US": 1.0}
    assert service.rebalance("old", {"US:AAPL": 1})["rows"]
    altered = dict(snap, snapshot_id="altered", combined_holdings=[dict(combined, unrealized_pnl_usd=21)])
    service.store.save_snapshot(altered)
    with pytest.raises(ValueError, match="Refresh"):
        service.rebalance("altered", {"US:AAPL": 1})


def test_binance_ticker_clock_prevents_stale_portfolio_mark(tmp_path, usdt_quote, monkeypatch):
    import json
    import time
    from datetime import datetime, timezone
    from src.tools import portfolio_tool
    from src.trading.connectors.binance import sdk

    settings = _settings_store(tmp_path)
    settings.save({"display_currency": "USD", "sources": [{"connection_id": "binance", "label": "Binance"}]})

    stamp = time.time_ns() // 1_000_000
    ticker = dict(symbol="BTC/USDT", last=60000, timestamp=stamp - 86_400_000)
    monkeypatch.setattr(sdk, "_public_exchange", lambda _, pair: SimpleNamespace(fetch_ticker=lambda _: ticker))
    portfolio = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
        get_account=lambda _: {**_BINANCE, "balances": []},
        get_positions=lambda _: {**_BINANCE, "positions": [{"symbol": "BTC", "quantity": 1}]},
        get_quote=lambda symbol, *args, **kwargs: sdk.get_quote(symbol, config=sdk.BinanceConfig()),
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-09-17T00:00:00+08:00"),
    )
    failed = portfolio.refresh()
    assert not failed["complete"] and not failed["positions"][0]["priced"]
    assert not portfolio.history()
    ticker["timestamp"] = stamp
    valid = portfolio.refresh()
    assert valid["complete"] and valid["positions"][0]["priced"]
    observed = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(timespec="milliseconds")
    assert valid["positions"][0]["price_as_of"] == observed
    assert observed in portfolio.export_csv()
    monkeypatch.setattr(portfolio_tool, "PortfolioService", lambda: portfolio)
    for request in ({}, {"snapshot_id": valid["snapshot_id"]}):
        context = json.loads(portfolio_tool.PortfolioSummaryTool().execute(**request))["context"]
        assert context["holdings"][0]["spot_times"] == [
            {"broker": "binance", "field": "price_as_of", "at": datetime.fromisoformat(observed).isoformat()},
            {"broker": "binance", "field": "usdt_usd_at", "at": "2026-12-01T00:00:00+00:00"},
        ]


@pytest.mark.parametrize("profile", ["alpaca-live-sdk-readonly", "alpaca-paper-sdk"])
@pytest.mark.parametrize("conflict", ["different", "mixed", "environment"])
def test_alpaca_book_must_match_summary_even_when_tap_returns_to_first_login(tmp_path, monkeypatch, profile, conflict):
    from io import BytesIO

    from src.scheduling import inbox
    from src.trading import tap_forward
    from src.trading.credentials import CredentialStore
    from src.trading.evidence import capability_evidence
    from src.trading.verification import alpaca_account_digest

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("TAP_PROXY_URL", "https://example.invalid")
    monkeypatch.setenv("TAP_AGENT_KEY", "fixture-agent")
    monkeypatch.setattr(CredentialStore, "load", lambda *args: {})
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("stocks", profile, "Stocks")
    settings.save({"sources": [{"connection_id": "stocks", "label": "Stocks"}]})
    calls = []
    position = dict(symbol="AAPL", side="long", qty="1", market_value="100", current_price="100",
                    asset_class="us_equity", account_number="fixture-A")

    rows = [position]

    def forward(target, method, body, headers):
        assert method == "GET"
        calls.append(target.rsplit("/", 1)[1])
        summary = dict(account_number="fixture-A", status="ACTIVE", currency="USD", cash="0", equity=position["market_value"])
        return {"ok": True, "body": summary if calls[-1] == "account" else rows}

    monkeypatch.setattr(tap_forward, "forward", forward)
    def rates(request, **kwargs):
        assert request.full_url.startswith("https://api.frankfurter.dev/")
        return BytesIO(b'{"base":"USD","amount":1,"date":"2025-01-02","rates":{"EUR":0.9,"CNY":7,"HKD":8}}')

    clock = iter(f"2025-01-02T17:00:{second:02}Z" for second in range(60))
    monkeypatch.setattr(portfolio_service, "_now", lambda: next(clock))
    inbox.subscribe(inbox.Rule(source="local", topic="portfolio_units", symbol="AAPL.US",
                               threshold=1, kind="agent", objective="Review quantity changes"))
    monkeypatch.setattr("urllib.request.urlopen", rates)
    service = PortfolioService(settings_store=settings)
    first = service.refresh()
    assert first["complete"], first["accounts"]
    assert first["totals"]["usd"] == 100 and "fixture-A" not in str(first)
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "read"
    if conflict == "mixed":
        rows.append(dict(position, symbol="MSFT", account_number="fixture-B"))
    elif conflict == "environment":
        position["account_digest"] = alpaca_account_digest("fixture-A", paper="live" in profile)
    else:
        position["account_number"] = "fixture-B"
    broken = service.refresh()
    assert calls[:5] == ["account", "positions", "account", "account", "positions"]
    assert not broken["complete"] and not broken["positions"]
    assert broken["accounts"][0]["error_code"] == "AccountIdentityConflict"
    assert "fixture-B" not in str(broken) and not service.history()
    assert broken["accounts"][0]["last_success_at"] is None
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "refresh_failed"
    rows[:] = [position]
    position.pop("account_digest", None)
    del position["account_number"]
    position.update(qty="2", market_value="200")
    recovered = service.refresh()
    assert recovered["complete"]
    assert service.store.preceding(recovered) is None
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert [row["snapshot_id"] for row in service.store.report_candidates()] == [recovered["snapshot_id"]]
    assert [point["id"] for point in service.history()] == [recovered["snapshot_id"]]
    with inbox._db() as db:
        assert db.execute("SELECT count(*) FROM signals").fetchone()[0] == 0
    position.update(qty="3", market_value="300")
    assert service.refresh()["complete"]
    with inbox._db() as db:
        signals = db.execute("SELECT body FROM signals").fetchall()
    assert len(signals) == 1
    event = inbox.Event.model_validate_json(signals[0][0])
    assert event.topic == "portfolio_units" and service.weight_observation_matches(event, None)
    legacy = recovered["accounts"][0].copy()
    legacy["portfolio_compatibility"] = dict(legacy["portfolio_compatibility"], contract_version=3)
    service.store.save_snapshot({**recovered, "snapshot_id": "before-book-binding", "accounts": [legacy]})
    assert service.snapshot_by_id("before-book-binding") is None
    assert capability_evidence(profile)[0]["portfolio_reads"] == []


@pytest.mark.parametrize("fault", ["missing", "mark", "subtotal", "count", "nav", "cash"])
def test_binance_derived_history_rechecks_every_lot(tmp_path, usdt_quote, fault):
    from copy import deepcopy
    from src.portfolio.changes import explain_changes

    settings = _settings_store(tmp_path)
    settings.save({"sources": [{"connection_id": "binance", "label": "Spot"}]})
    store = PortfolioStore(tmp_path / "derived.sqlite3")
    service = PortfolioService(
        store, settings_store=settings,
        get_account=lambda _: {**_BINANCE, "balances": []},
        get_positions=lambda _: {**_BINANCE, "positions": [{"symbol": "USDT", "quantity": 25}]},
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-12-01T00:00:00Z"),
    )
    original = service.refresh()
    assert original["complete"] and original["totals"]["usd"] == 25
    bad = deepcopy(original)
    bad.update(snapshot_id="bad", created_at="2099-01-01T00:00:00+00:00")
    account = bad["accounts"][0]
    if fault == "missing":
        bad["positions"].clear()
    elif fault == "mark":
        bad["positions"][0]["market_price"] = 2
    elif fault == "subtotal":
        account["priced_value_usd"] = 60
    elif fault == "count":
        account["priced_position_count"] = 0
    elif fault == "nav":
        account["total_usd"] = bad["totals"]["usd"] = 60
    else:
        account["cash_usd"] = bad["valuation"]["cash_usd"] = 10
    store.save_snapshot(bad)
    assert service.latest() is None
    assert service.snapshot_by_id("bad") is None
    assert store.latest(complete_only=True) == original
    assert len(service.history()) == 1
    assert explain_changes(original, bad)["status"] == "unavailable"
    recovered = deepcopy(original)
    recovered.update(snapshot_id="recovered", created_at="2099-01-02T00:00:00+00:00")
    store.save_snapshot(recovered)
    assert [p["nav"] for p in store.account_history(recovered, 3)["binance"]] == [25, None, 25]
    assert service.changes()["status"] == "unavailable"
    assert explain_changes(original, recovered)["status"] == "ok"


def test_damaged_binance_observation_does_not_erase_other_account_history(tmp_path, usdt_quote, monkeypatch):
    from copy import deepcopy
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = _settings_store(tmp_path)
    settings.save({"sources": [{"connection_id": source, "label": source}
                               for source in ("binance", "longbridge")]})
    store = PortfolioStore(tmp_path / "mixed.sqlite3")
    service = PortfolioService(
        store, settings_store=settings,
        get_account=lambda p: _BINANCE if p.startswith("binance") else {
            "balances": [{"currency": "USD", "net_assets": 77, "total_cash": 77}]},
        get_positions=lambda p: {**_BINANCE, "positions": [{"symbol": "USDT", "quantity": 25}]}
        if p.startswith("binance") else {"positions": []},
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-12-01T00:00:00Z"),
    )
    original = service.refresh()
    assert original["complete"] and original["totals"]["usd"] == 102
    bad = deepcopy(original)
    bad.update(snapshot_id="broken", created_at="2099-01-01T00:00:00+00:00", positions=[])
    store.save_snapshot(bad)
    rows = {a["label"]: a for a in account_overview(bad)["accounts"]}
    assert rows["binance"]["nav"] is rows["binance"]["risk"] is None
    assert rows["longbridge"]["nav"] == 77
    for sid in (None, "broken"):
        overview = service.accounts(sid)
        assert overview["broker_risk"] == {"status": "unavailable"}
        balances = {row["label"]: row["nav"] for row in overview["accounts"]}
        assert balances == {"binance": None, "longbridge": 77}
    restored = dict(original, snapshot_id="restored", created_at="2099-01-02T00:00:00+00:00")
    store.save_snapshot(restored)
    history = store.account_history(restored, 3)
    assert [p["nav"] for p in history["binance"]] == [25, None, 25]
    assert [p["nav"] for p in history["longbridge"]] == [77, 77, 77]
    assert [p["id"] for p in service.history()] == [original["snapshot_id"], "restored"]


@pytest.mark.parametrize("damage", ["total", "excluded", "reassigned", "orphan", "duplicate", "missing", "flag"])
def test_partial_duplicate_account_cannot_reenter_totals_or_risk(tmp_path, monkeypatch, damage):
    from copy import deepcopy

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    for name in ("primary", "alias"):
        settings.connection_store.ensure(name, "alpaca-live-sdk-readonly", name)
    settings.save({"sources": [{"connection_id": key, "label": key} for key in ("primary", "alias")]})
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda _: {"account": {"account_number": "SAME", "currency": "USD", "equity": 500, "cash": 400}},
        get_positions=lambda _: {"positions": [{"symbol": "AAPL", "qty": 1, "current_price": 100}]},
        get_quote=lambda *a, **kw: {"quote": {"last": 100}},
        fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00Z"),
    )
    original = service.refresh()
    assert original["accounts"][1]["error_code"] == "DuplicateBrokerAccount"
    assert service.latest()["totals"]["usd"] == 500
    assert service.analysis_context()["risk_xray_args"]["symbols"] == ["AAPL.US"]
    bad = deepcopy(original)
    bad["snapshot_id"] = "inconsistent"
    if damage in ("total", "excluded"):
        bad["totals"].update(usd=1000, cny=7000, display=1000)
        if damage == "excluded":
            bad["accounts"][1]["total_usd"] = 500
    elif damage in ("reassigned", "orphan"):
        bad["positions"][0]["source_id"] = "alias" if damage == "reassigned" else "other"
    elif damage == "duplicate":
        bad["positions"] *= 2
    elif damage == "missing":
        bad["positions"] = []
    else:
        bad["complete"] = True
    service.store.save_snapshot(bad)
    assert service.latest() is None
    assert service.snapshot_by_id("inconsistent") is None
    assert service.analysis_context() is None
    assert service.history() == []
    overview = service.accounts()
    assert [row["nav"] for row in overview["accounts"]] == [500, None]
    assert overview["broker_risk"] == {"status": "unavailable"}


def test_failed_refresh_never_inherits_another_accounts_success_time(tmp_path):
    from dataclasses import replace

    service, accounts = _pinned_service(tmp_path, "300")
    original = service.refresh()
    service.store.save_snapshot(dict(original, snapshot_id="unverified", created_at="2099-01-01T00:00:00+00:00"))
    registry = service.settings_store.connection_store
    old = registry.get("ibkr")
    registry.save(replace(old, endpoint={"host": "replacement.example", "port": 4002}))
    healthy = accounts.pop(old.profile_id)

    def failed_row():
        row = next(a for a in service.refresh()["accounts"] if a["source_id"] == "ibkr")
        assert row["status"] == "error" and row["total_usd"] is None
        return row

    assert failed_row()["last_success_at"] is None
    accounts[old.profile_id] = healthy
    current = service.refresh()
    del accounts[old.profile_id]
    assert failed_row()["last_success_at"] == current["created_at"]
    assert service.store.get(original["snapshot_id"]) == original
