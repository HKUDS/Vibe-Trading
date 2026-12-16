"""Longbridge native stock and fund books, with no external account access."""

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.service import PortfolioService
from src.portfolio.store import PortfolioStore
from src.trading.connectors.longbridge import sdk


def _portfolio(tmp_path, monkeypatch, payload):
    settings = PortfolioSettingsStore(tmp_path / "settings.json")
    settings.connection_store.ensure("lb", "longbridge-live-sdk-readonly", "Longbridge")
    settings.save({"display_currency": "USD", "sources": [{"connection_id": "lb"}]})
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite"),
        settings_store=settings,
        fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-10-23T00:00:00Z"),
    )
    monkeypatch.setattr(service, "_read_longbridge_isolated", lambda connection: payload)
    return service


def _context(monkeypatch):
    fund = dict(counter_id="FUND/LU1234567890", symbol_name="Test", currency="USD", holding_units=100.5,
                current_net_asset_value=Decimal("1.23"), cost_net_asset_value=1,
                net_asset_value_day=datetime(2022, 4, 13, 16, tzinfo=timezone.utc))
    trade = SimpleNamespace(
        account_balance=lambda: [dict(currency="USD", net_assets=200, total_cash=76.385)],
        stock_positions=lambda: dict(channels=[]),
        fund_positions=lambda: dict(channels=[dict(positions=[fund])]),
    )
    monkeypatch.setattr(sdk, "_trade_context", lambda config: trade)
    return trade, fund


@pytest.mark.parametrize("method,reply", [
    ("account_balance", []), ("account_balance", [{"currency": "USD", "net_assets": 0}]),
    ("stock_positions", None), ("stock_positions", {"channels": [{}]}),
    ("fund_positions", {"channels": None}), ("fund_positions", {"channels": [{"positions": [None]}]}),
])
def test_partial_book_fails_closed(monkeypatch, method, reply):
    trade, _ = _context(monkeypatch)
    setattr(trade, method, lambda: reply)
    with pytest.raises(sdk.LongbridgeConfigError):
        sdk.get_account_and_positions(sdk.LongbridgeConfig())


def test_zero_nav_keeps_fund_unpriced_without_stock_quote(tmp_path, monkeypatch):
    trade, fund = _context(monkeypatch)
    fund["current_net_asset_value"] = Decimal(0)
    payload = sdk.get_account_and_positions(sdk.LongbridgeConfig())
    assert sdk.get_positions(sdk.LongbridgeConfig()) == payload["positions"]
    payload["quotes"] = {"quotes": [{"symbol": fund["counter_id"], "last": 999}]}
    service = _portfolio(tmp_path, monkeypatch, payload)
    snapshot = service.refresh()
    holding, = service.analysis_context()["holdings"]
    assert holding["weight"] is None and holding["market_value_usd"] is None
    row, = snapshot["positions"]
    assert not row["priced"] and not row["market_price"] and row["price_error"]
    trade.fund_positions = lambda: dict(channels=[dict(positions=[])])
    assert sdk.get_positions(sdk.LongbridgeConfig())["positions"] == []


def test_cli_money_rounds_like_the_web_on_both_sides_of_zero():
    from cli.commands.portfolio import _money

    assert _money(123.615) == "123.62"
    assert _money(-23.115) == "-23.12"
    assert _money(1440.5, 0) == "1,441"


@pytest.fixture
def worker_connection(tmp_path, monkeypatch):
    from src.config.accessor import reset_env_config
    from src.trading.connections import ConnectionStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    env = dict(PATH=os.environ["PATH"], HOME=str(tmp_path), VIBE_TRADING_HOME=str(tmp_path),
               PYTHONPATH=os.pathsep.join(sys.path))
    for key in ("LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN"):
        monkeypatch.setenv(key, "fixture")
        env[key] = "fixture"
    reset_env_config()
    return ConnectionStore().create("lb", "longbridge-live-sdk-readonly", "Longbridge"), env


def test_native_worker_replays_balance_stock_and_fund_over_loopback(tmp_path, monkeypatch, worker_connection):
    pytest.importorskip("longbridge.openapi")
    connection, env = worker_connection
    balance = dict(total_cash="52.3", max_finance_amount="0", remaining_finance_amount="0", risk_level="0",
                   margin_call="0", currency="USD", net_assets="200", init_margin="0", maintenance_margin="0",
                   buy_power="50", frozen_transaction_fees=[], cash_infos=[
                       dict(withdraw_cash="0", available_cash="52.3", frozen_cash="0",
                            settling_cash="0", currency="USD", redemption_cash="0"),
                   ])
    stock = dict(symbol="AAPL.US", symbol_name="Apple", quantity="1", available_quantity="1",
                 currency="USD", cost_price="12", market="US", init_quantity="1")
    fund = dict(symbol="FUND/LU1234567890", symbol_name="Test", currency="USD", holding_units="100.5",
                current_net_asset_value="1.23", cost_net_asset_value="1.00", net_asset_value_day="1649865600")
    routes = {
        "/v1/asset/account": balance,
        "/v1/asset/stock": dict(account_channel="lb", stock_info=[stock]),
        "/v1/asset/fund": dict(account_channel="lb", fund_info=[fund]),
    }
    calls = []

    class Replay(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            calls.append(path)
            raw = json.dumps(dict(code=0, message="success", data={"list": [routes[path]]})).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    # Keep the native runtime in the same process boundary as production.
    child = """
import sys
from src.trading import service
from src.trading.connectors.longbridge import sdk
from src.portfolio.longbridge_worker import main
from longbridge.openapi import Config
base = sys.argv[2]
sdk.build_sdk_config = lambda api, key, secret, token: Config.from_apikey(
    key, secret, token, http_url="http://" + base, trade_ws_url="ws://" + base, quote_ws_url="ws://" + base)
service._sdk_config = lambda *args: sdk.LongbridgeConfig(
    app_key="example", app_secret="example", access_token="example", profile="live-readonly")
def quotes(symbols, **kwargs):
    return {"quotes": [{"symbol": s, "last": 24.085} for s in symbols]}
sdk.get_quotes = quotes
main()
"""
    with ThreadingHTTPServer(("127.0.0.1", 0), Replay) as server:
        base = f"127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        run = subprocess.run

        def local_worker(command, **kwargs):
            assert command[1:] == ["-m", "src.portfolio.longbridge_worker", connection.id]
            return run([sys.executable, "-c", child, connection.id, base],
                       cwd=Path(__file__).resolve().parents[1], env=env, **kwargs)

        try:
            with monkeypatch.context() as local:
                local.setattr(subprocess, "run", local_worker)
                payload = PortfolioService._read_longbridge_isolated(connection)
        finally:
            server.shutdown()
            worker.join()
    assert calls == list(routes)
    assert [q["symbol"] for q in payload["quotes"]["quotes"]] == ["AAPL.US"]
    service = _portfolio(tmp_path, monkeypatch, payload)
    snapshot = service.refresh()
    assert snapshot["complete"] and snapshot["totals"]["usd"] == 200
    row, = [r for r in service.snapshot_by_id(snapshot["snapshot_id"])["positions"] if r["asset_type"] == "fund"]
    assert row["market_value_usd"] == 123.615 and row["unrealized_pnl_usd"] == 23.115
    assert row["price_as_of"] == "2022-04-13T16:00:00+00:00"
    assert row["symbol"] == fund["symbol"] and row["pricing_basis"] == "Longbridge fund NAV"
    context = service.analysis_context()
    assert "FUND" not in str(context["risk_xray_args"])
    assert next(h for h in context["holdings"] if h["asset_type"] == "stock")["markets"] == ["US"]
    holding, = [h for h in context["holdings"] if h["asset_type"] == "fund"]
    assert holding["canonical_id"] == "LONGBRIDGE_FUND:FUND/LU1234567890"
    assert holding["nav_as_of"] == [row["price_as_of"]]
    assert row["price_as_of"] in service.export_csv()

    # Two aliases using the same token must never double the balance.
    settings = service.settings_store
    settings.connection_store.create("alias", "longbridge-live-sdk-readonly", "Second label")
    settings.save({"sources": [{"connection_id": key} for key in ("lb", "alias")]})
    duplicate = service.refresh()
    assert not duplicate["complete"] and duplicate["totals"]["usd"] == 200
    assert duplicate["accounts"][1]["error_code"] == "DuplicateBrokerAccount"
    assert not any(w["code"] == "LongbridgePossibleOverlap" for w in duplicate["warning_details"])
    assert payload["grant_digest"] not in json.dumps(duplicate)
    assert "example" not in json.dumps(duplicate)
    monkeypatch.setattr(service, "_read_longbridge_isolated", lambda connection: (
        payload if connection.id == "lb" else dict(payload, grant_digest="0" * 64)
    ))
    distinct = service.refresh()
    assert distinct["complete"] and distinct["totals"]["usd"] == 400
    assert distinct["warning_details"][0]["code"] == "LongbridgePossibleOverlap"


@pytest.mark.parametrize("stage,expected", [
    ("environment", []),
    ("config", ["config"]),
    ("positions", ["config", "positions"]),
    ("quotes", ["config", "positions", "quotes"]),
])
def test_isolated_worker_stops_on_credential_switch(worker_connection, tmp_path, monkeypatch, stage, expected):
    connection, env = worker_connection
    if stage == "environment":
        env["LONGBRIDGE_ACCESS_TOKEN"] = "other-fixture"
    env["CHANGE_AT"] = stage
    child = """
import os
from src.portfolio.longbridge_worker import main
from src.trading import service
from src.trading.connectors.longbridge import sdk

def record(stage):
    with (sdk.config_path().parent / "calls").open("a") as stream:
        print(stage, file=stream)
    if os.environ["CHANGE_AT"] == stage:
        sdk.config_path().write_text("{}")

service._sdk_config = lambda *args: record("config")
sdk.get_account_and_positions = lambda config: record("positions") or {
    "account": {"private": "never-return"}, "positions": {"positions": [{"symbol": "AAPL.US"}]}}
sdk.get_quotes = lambda *args, **kwargs: record("quotes") or {"quotes": []}
main()
"""
    run = subprocess.run

    def isolated(command, **kwargs):
        assert command[1:] == ["-m", "src.portfolio.longbridge_worker", connection.id]
        result = run([sys.executable, "-c", child, connection.id], env=env, **kwargs)
        assert result.returncode == 1
        assert json.loads(result.stdout.split("VIBE_PORTFOLIO_JSON=")[-1]) == {"error": "ConnectionChanged"}
        return result

    monkeypatch.setattr(subprocess, "run", isolated)
    with pytest.raises(RuntimeError, match="Longbridge connection changed"):
        PortfolioService._read_longbridge_isolated(connection)
    calls = tmp_path / "calls"
    assert (calls.read_text().splitlines() if calls.exists() else []) == expected


@pytest.mark.parametrize("batch,msft_price", [
    ({"status": "error", "error": "private-error", "quotes": [{"symbol": "AAPL.US", "last": 25}]}, None),
    ({"quotes": [{"symbol": "AAPL.US", "last": 25}, {"symbol": "aapl.us", "last": 24},
                 {"symbol": "MSFT.US", "last": 10}]}, 10),
    ({"quotes": [{"symbol": "AAPL.US", "last": 25}, {"symbol": "AAPL.US", "last": None},
                 {"symbol": "MSFT.US", "last": 10}]}, 10),
    ({"quotes": [None]}, None),
    ({"quotes": [{"symbol": "AAPL.HK", "last": 25}, {"symbol": "MSFT.US", "last": 10}]}, 10),
    ({"quotes": [{"symbol": "AAPL.US", "last": "1e-10"}, {"symbol": "MSFT.US", "last": 10}]}, 10),
])
def test_bad_stock_quotes_preserve_balance_and_other_marks(tmp_path, monkeypatch, batch, msft_price):
    payload = {
        "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 20}]},
        "positions": {"positions": [
            dict(symbol=symbol, currency="USD", market="US", quantity=1, cost_price=12)
            for symbol in ("AAPL.US", "MSFT.US")
        ]},
        "quotes": batch,
    }
    service = _portfolio(tmp_path, monkeypatch, payload)
    snapshot = service.refresh()
    assert snapshot["accounts"][0]["status"] == "ok"
    assert snapshot["totals"]["usd"] == 100
    rows = {row["symbol"]: row for row in snapshot["positions"]}
    assert not rows["AAPL.US"]["priced"] and rows["AAPL.US"]["market_price"] is None
    assert rows["AAPL.US"]["price_error"]
    assert rows["MSFT.US"]["market_price"] == msft_price
    assert "private-error" not in json.dumps(snapshot)
    holdings = {row["symbol"]: row for row in service.analysis_context()["holdings"]}
    assert holdings["AAPL"]["weight"] is holdings["AAPL"]["market_value_usd"] is None
    assert holdings["AAPL"]["unrealized_pnl_usd"] is None
    if msft_price:
        assert holdings["MSFT"]["weight"] == pytest.approx(msft_price / 100)


def test_incomplete_listing_in_saved_api_and_agent_context(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.portfolio_routes import register_portfolio_routes
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    settings = PortfolioSettingsStore()
    for key in ("a", "b"):
        settings.connection_store.create(key, "longbridge-live-sdk-readonly", key)
    settings.save({"sources": [{"connection_id": key} for key in ("a", "b")]})

    def batch(connection):
        quotes = [{"symbol": "AAPL.US", "last": 15}]
        if connection.id == "b":
            quotes.append({"symbol": "AAPL.US", "last": 20})
        return {
            "grant_digest": connection.id * 64,
            "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 20}]},
            "positions": {"positions": [
                dict(symbol="AAPL.US", currency="USD", market="US", quantity=1, cost_price=12)
            ]},
            "quotes": {"quotes": quotes},
        }

    service = PortfolioService(fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-10T00:00:00Z"))
    monkeypatch.setattr(service, "_read_longbridge_isolated", batch)
    snapshot = service.refresh()
    assert snapshot["totals"]["usd"] == 200 and snapshot["combined_holdings"][0]["valuation_incomplete"]
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app, client=("127.0.0.1", 50000))
    import csv
    from io import StringIO

    response = client.get("/api/portfolio/export.csv")
    assert response.status_code == 200
    rows = {r["source_id"]: r for r in csv.DictReader(StringIO(response.text.lstrip("\ufeff")))}
    assert rows["a"]["priced"] == "True" and float(rows["a"]["market_value_usd"]) == 15
    assert rows["b"]["priced"] == "False" and float(rows["b"]["quantity"]) == 1
    for field in ("market_price", "market_value_usd", "market_value_cny", "unrealized_pnl_usd"):
        assert rows["b"][field] == ""
    for params in ({}, {"snapshot_id": snapshot["snapshot_id"]}):
        response = client.get("/api/portfolio/analysis-context", params=params)
        assert response.status_code == 200
        api = response.json()["context"]
        tool = json.loads(PortfolioSummaryTool().execute(**params))["context"]
        for context in (api, tool):
            holding, = context["holdings"]
            assert holding["weight"] is holding["market_value_usd"] is holding["unrealized_pnl_usd"] is None
            assert context["risk_xray_args"] == {"symbols": [], "weights": {}}


@pytest.mark.parametrize("invalid_book", [False, True])
def test_longbridge_grant_switch_isolates_saved_reports(tmp_path, monkeypatch, invalid_book):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("lb", "longbridge-live-sdk-readonly", "Longbridge")
    settings.save({"sources": [{"connection_id": "lb"}]})
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-10T00:00:00Z")
    ))
    service = PortfolioService(settings_store=settings)
    payload = {
        "grant_digest": "a" * 64,
        "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 100}]},
        "positions": {"positions": []},
    }
    monkeypatch.setattr(service, "_read_longbridge_isolated", lambda connection: payload)
    first = service.refresh()
    assert first["complete"] and service.snapshot_by_id(first["snapshot_id"])
    assert payload["grant_digest"] not in json.dumps(first)
    payload["grant_digest"] = "b" * 64
    if invalid_book:
        payload["positions"] = {"status": "error"}
    second = service.refresh()
    assert second["complete"] is not invalid_book
    if invalid_book:
        assert second["accounts"][0]["last_success_at"] is None
    else:
        assert service.snapshot_by_id(second["snapshot_id"])
    assert not service.snapshot_by_id(first["snapshot_id"])
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.portfolio_routes import register_portfolio_routes
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app, client=("127.0.0.1", 50000))
    params = {"snapshot_id": first["snapshot_id"]}
    for route in ("analysis-context", "export.csv"):
        assert client.get(f"/api/portfolio/{route}", params=params).status_code == 404
    assert json.loads(PortfolioSummaryTool().execute(**params))["error_code"] == "snapshot_not_found"
    payload.update(grant_digest="a" * 64, positions={"positions": []})
    recovered = service.refresh()
    assert recovered["complete"] and service.snapshot_by_id(recovered["snapshot_id"])
    assert not service.snapshot_by_id(first["snapshot_id"])
    assert [s["snapshot_id"] for s in service.store.report_candidates()] == [recovered["snapshot_id"]]
    assert [s["id"] for s in service.history()] == [recovered["snapshot_id"]]

def test_worker_unavailable_book_keeps_grant_private(worker_connection, tmp_path, monkeypatch):
    from hashlib import sha256

    connection, env = worker_connection
    child = """
from types import SimpleNamespace
from src.portfolio.longbridge_worker import main
from src.trading import service
from src.trading.connectors.longbridge import sdk

def fail(config):
    raise RuntimeError("private account " + config.access_token)

service._sdk_config = lambda *args: SimpleNamespace(access_token="example-secret")
sdk.get_account_and_positions = fail
main()
"""
    run = subprocess.run

    def isolated(command, **kwargs):
        result = run([sys.executable, "-c", child, connection.id], env=env, **kwargs)
        assert result.returncode == 1
        assert "private account" not in result.stdout and "example-secret" not in result.stdout
        return result

    monkeypatch.setattr(subprocess, "run", isolated)
    reply = PortfolioService._read_longbridge_isolated(connection)
    assert reply == {"error": True, "grant_digest": sha256(b"example-secret").hexdigest()}
    payload = {"grant_digest": reply["grant_digest"], "positions": {"positions": []},
               "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 100}]}}
    service = _portfolio(tmp_path, monkeypatch, payload)
    first = service.refresh()
    assert first["complete"]
    payload.update(reply)
    outage = service.refresh()
    assert not outage["complete"] and outage["accounts"][0]["last_success_at"] == first["created_at"]
    assert reply["grant_digest"] not in json.dumps(outage)
    payload.pop("error")
    assert service.refresh()["complete"] and service.snapshot_by_id(first["snapshot_id"])

def test_existing_longbridge_valuation_warns_across_readers(tmp_path, monkeypatch, capsys):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from cli.commands.portfolio import _print_portfolio_snapshot
    from src.api.portfolio_routes import register_portfolio_routes
    from src.reports.catalog import export
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    settings = PortfolioSettingsStore()
    for key in ("west", "east"):
        settings.connection_store.create(key, "longbridge-live-sdk-readonly", key)
    settings.save({"sources": [{"connection_id": k, "label": "Private " + k} for k in ("west", "east")]})
    service = PortfolioService(fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-10T00:00:00Z"))
    monkeypatch.setattr(service, "_read_longbridge_isolated", lambda conn: {
        "grant_digest": conn.binding_key,
        "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 100}]},
        "positions": {"positions": []},
    })
    current = service.refresh()
    assert current["complete"] and current["totals"]["usd"] == 200
    notice = current["warning_details"][0]
    assert notice["code"] == "LongbridgePossibleOverlap"
    assert service.latest()["warnings"].count(notice["message"]) == 1
    key = "d" * 32
    from datetime import timedelta

    later = datetime.fromisoformat(current["created_at"]) + timedelta(seconds=1)
    service.store.save_snapshot(dict(current, snapshot_id=key, created_at=later.isoformat(),
                                     warnings=[], warning_details=[]))
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app, client=("127.0.0.1", 50000))
    snapshot = client.get("/api/portfolio").json()["snapshot"]
    assert snapshot["warning_details"][0] == notice
    _print_portfolio_snapshot(snapshot)
    assert "Different Longbridge tokens" in capsys.readouterr().out
    report, _, _ = export("portfolio", key, key, "analysis")
    for context in (json.loads(report), json.loads(PortfolioSummaryTool().execute(snapshot_id=key))["context"]):
        assert context["warnings"].count(notice["message"]) == 1
        assert "Private" not in json.dumps(context)
    overview = json.loads(PortfolioSummaryTool().execute(snapshot_id=key, account_overview=True))
    assert overview["warnings"] == [notice["message"]]
    assert service.changes(key, current["snapshot_id"])["warnings"] == [notice["message"]]
    assert service.store.get(key)["warnings"] == []


def test_shadow_checks_selected_hkd_wallet_and_rejects_cached_rates(tmp_path, monkeypatch):
    from datetime import date
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import portfolio_routes
    from src.personal.comparison import _check_portfolio
    from src.trading.evidence import capability_evidence

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    for key in ("a", "b"):
        settings.connection_store.create(key, "longbridge-live-sdk-readonly", key)
    settings.save({"sources": [{"connection_id": key} for key in ("a", "b")]})

    def batch(connection):
        # Identical security in two independent wallets. The second account
        # has no evidence for the availability of its reported cash.
        cash = {"currency": "HKD", "available_cash": 80, "frozen_cash": 0, "settling_cash": 0}
        return {
            "grant_digest": connection.id * 64,
            "account": {"balances": [{"net_assets": 800, "currency": "HKD", "total_cash": 80,
                                      "cash_infos": [cash] if connection.id == "a" else []}]},
            "positions": {"positions": [
                dict(symbol="700.HK", currency="HKD", market="HK", quantity=10, cost_price=60)
            ]},
            "quotes": {"quotes": [{"symbol": "700.HK", "last": 72}]},
        }

    def rates():
        if outage:
            raise RuntimeError("offline")
        return Decimal("7"), Decimal("8"), "2026-12-10T00:00:00Z"

    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(rates))
    monkeypatch.setattr(PortfolioService, "_read_longbridge_isolated", staticmethod(batch))
    app = FastAPI()
    portfolio_routes.register_portfolio_routes(app)
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    client = TestClient(app)
    service = PortfolioService()
    marks = {"cash": "80", "positions": {"00700.HK": {"qty": 10}}}
    for outage in (False, True, False):
        snapshot = service.refresh()
        assert snapshot["complete"] and snapshot["fx"]["stale"] is outage
        assert snapshot["totals"]["usd"] == 200
        rows = client.get("/api/portfolio").json()["snapshot"]["accounts"]
        assert {r["source_id"]: r["can_reconcile_shadow"] for r in rows} == {"a": not outage, "b": False}
        args = ("a", "hk", date(2025, 12, 31), marks, datetime.now(timezone.utc))
        if outage:
            with pytest.raises(ValueError, match="cash_not_verifiable"):
                _check_portfolio(snapshot, *args)
        else:
            _check_portfolio(snapshot, *args)
            wrong = {**snapshot["fx"], "rates": {**snapshot["fx"]["rates"], "HKD": 7.8}}
            with pytest.raises(ValueError, match="cash_not_verifiable"):
                _check_portfolio(dict(snapshot, fx=wrong), *args)

    # The entry point must not offer a book that the journal check will
    # always reject, even if every cash and price amount reconciles.
    for change in ({"profile_id": "other"}, {"asset_type": "fund"}, {"market": "US"}):
        altered = service.latest()
        next(p for p in altered["positions"] if p["source_id"] == "a").update(change)
        with monkeypatch.context() as local:
            local.setattr(PortfolioService, "latest", lambda self: altered)
            rows = client.get("/api/portfolio").json()["snapshot"]["accounts"]
            assert not any(row["can_reconcile_shadow"] for row in rows)
        with pytest.raises(ValueError, match="instrument_mismatch|unresolved_portfolio_assets"):
            _check_portfolio(altered, *args)

    assert "shadow_scope_proof" not in str(rows)

    def reads():
        profile, = capability_evidence("longbridge-live-sdk-readonly")
        return {r["connection_id"] for r in profile["portfolio_reads"]}

    assert reads() == {"a", "b"}
    with service.store._connect() as db:
        db.execute("UPDATE portfolio_snapshots SET payload=json_remove(payload, '$.accounts[0].shadow_scope_proof') "
                   "WHERE id=?", (snapshot["snapshot_id"],))
    assert reads() == {"b"}
    visible = client.get("/api/portfolio").json()["snapshot"]
    assert visible["totals"]["usd"] == 200
    assert not any(row["can_reconcile_shadow"] for row in visible["accounts"])
    snapshot = service.refresh()
    assert reads() == {"a", "b"}
    with service.store._connect() as db:
        db.execute("DELETE FROM portfolio_shadow_scopes WHERE snapshot_id=? AND source_id='a'",
                   (snapshot["snapshot_id"],))
    visible = client.get("/api/portfolio").json()["snapshot"]
    assert visible["totals"]["usd"] == 200
    assert not any(row["can_reconcile_shadow"] for row in visible["accounts"])
    assert service.refresh()["complete"]
    assert any(row["can_reconcile_shadow"] for row in client.get("/api/portfolio").json()["snapshot"]["accounts"])


def test_shadow_alias_scope_survives_separate_refreshes_without_exposing_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    for key in ("primary", "alias"):
        settings.connection_store.create(key, "longbridge-live-sdk-readonly", key)
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-10T00:00:00Z")
    ))
    service = PortfolioService(settings_store=settings)
    payload = {
        "grant_digest": "a" * 64,
        "account": {"balances": [{"net_assets": 100, "currency": "USD", "total_cash": 100}]},
        "positions": {"positions": []},
    }
    monkeypatch.setattr(service, "_read_longbridge_isolated", lambda connection: payload)

    def capture(key):
        settings.save({"sources": [{"connection_id": key}]})
        snapshot = service.refresh()
        saved = PortfolioStore()
        loaded = saved.get(snapshot["snapshot_id"])
        assert snapshot["complete"] and loaded == snapshot
        pin = saved.shadow_scope(loaded, key)
        assert len(pin) == 64 and pin not in json.dumps(snapshot)
        assert payload["grant_digest"] not in json.dumps(loaded)
        return pin, loaded

    original, first = capture("primary")
    alias, second = capture("alias")
    assert original == alias
    assert first["accounts"][0]["observed_account_key"] != second["accounts"][0]["observed_account_key"]
    payload["grant_digest"] = "b" * 64
    changed, _ = capture("alias")
    assert changed != alias
    second["accounts"][0]["observed_account_key"] = "replaced"
    with pytest.raises(ValueError, match="refresh_selected_portfolio_source"):
        service.store.shadow_scope(second, "alias")
    assert first["accounts"][0]["shadow_scope_proof"] != second["accounts"][0]["shadow_scope_proof"]
    for sql in ("UPDATE portfolio_shadow_scopes SET scope=?", "DELETE FROM portfolio_shadow_scopes"):
        with service.store._connect() as db:
            db.execute(sql, (changed,) if "?" in sql else ())
        with pytest.raises(ValueError, match="refresh_selected_portfolio_source"):
            service.store.shadow_scope(first, "primary")
