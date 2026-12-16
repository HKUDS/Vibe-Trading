"""Tests for the Upbit direct-SDK trading connector.

Mirrors ``test_sdk_connectors.py``: exercises profile registration, the
structural paper-only guard (Upbit has no runtime paper/live discriminator),
config resolution, read/write classification, secret redaction, and service
dispatch degrading cleanly when nothing is configured — no live credentials
or network access required.
"""

from __future__ import annotations

import pytest

from src.live.classification import ToolClass
from src.portfolio.normalization import normalize_position
from src.trading import profiles, service
from src.trading.connectors.upbit import sdk as up
from src.trading.connectors.upbit.classification import UPBIT_TOOL_CLASS

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------- #
# Profile registration
# --------------------------------------------------------------------------- #


def test_upbit_sdk_profiles_registered() -> None:
    ids = {p.id for p in profiles.list_profiles()}
    assert {"upbit-paper-sdk", "upbit-paper-trade", "upbit-live-sdk-readonly"} <= ids


def test_upbit_live_profile_is_readonly_broker_sdk() -> None:
    profile = profiles.profile_by_id("upbit-live-sdk-readonly")
    assert profile.connector == "upbit"
    assert profile.environment == "live"
    assert profile.transport == "broker_sdk"
    assert profile.readonly is True
    assert not any(".place" in cap or "requires_mandate" in cap for cap in profile.capabilities)


def test_upbit_exposes_no_live_trade_profile() -> None:
    """No runtime discriminator -> no *-live-trade profile, ever (Longbridge precedent)."""
    ids = {p.id for p in profiles.list_profiles()}
    assert "upbit-live-trade" not in ids
    for profile in profiles.list_profiles():
        if profile.connector == "upbit" and profile.environment == "live":
            assert not any(".place" in cap or "requires_mandate" in cap for cap in profile.capabilities)


# --------------------------------------------------------------------------- #
# Structural paper-only guard (no runtime discriminator)
# --------------------------------------------------------------------------- #


def _mock_quote(monkeypatch, last: float) -> None:
    monkeypatch.setattr(up, "get_quote", lambda *a, **k: {"status": "ok", "quote": {"last": last}})


def test_upbit_paper_market_order_fills_at_the_live_quote(monkeypatch) -> None:
    _mock_quote(monkeypatch, 50_000_000)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=0.01)
    assert result["status"] == "ok"
    assert result["is_paper"] is True
    assert result["order_status"] == "simulated_fill"
    assert result["paper_guard"] == "simulated_locally"
    assert result["fill_price"] == 50_000_000


def test_upbit_market_order_refused_when_upbit_does_not_recognize_the_ticker(monkeypatch) -> None:
    monkeypatch.setattr(up, "get_quote", lambda *a, **k: {"status": "error", "error": "not found"})
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-NOSUCHCOIN", side="buy", quantity=1)
    assert result["status"] == "error"


def test_upbit_marketable_buy_limit_fills_at_the_better_of_limit_and_last(monkeypatch) -> None:
    _mock_quote(monkeypatch, 100)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=1, order_type="limit", limit_price=120)
    assert result["status"] == "ok"
    assert result["fill_price"] == 100  # min(limit, last)


def test_upbit_non_marketable_buy_limit_is_refused(monkeypatch) -> None:
    _mock_quote(monkeypatch, 100)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=1, order_type="limit", limit_price=80)
    assert result["status"] == "error"


def test_upbit_marketable_sell_limit_fills_at_the_better_of_limit_and_last(monkeypatch) -> None:
    _mock_quote(monkeypatch, 100)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-BTC", side="sell", quantity=1, order_type="limit", limit_price=80)
    assert result["status"] == "ok"
    assert result["fill_price"] == 100  # max(limit, last)


def test_upbit_non_marketable_sell_limit_is_refused(monkeypatch) -> None:
    _mock_quote(monkeypatch, 100)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.place_order(cfg, symbol="KRW-BTC", side="sell", quantity=1, order_type="limit", limit_price=120)
    assert result["status"] == "error"


def test_upbit_paper_cannot_cancel_simulated_fill(monkeypatch) -> None:
    _mock_quote(monkeypatch, 150_000_000)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    placed = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=1)
    result = up.cancel_order(cfg, placed["order_id"])
    assert placed["order_status"] == "simulated_fill"
    assert result["status"] == "error"
    assert result["error_code"] == "no_pending_order" and "cancelled" not in result


def test_upbit_paper_cancel_refuses_an_id_the_simulator_never_issued() -> None:
    """get_open_orders reads the real account, so a real order's id could
    reach here; it must not be acknowledged as cancelled (no Upbit call was
    ever made)."""
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.cancel_order(cfg, "250911000123456")
    assert result["status"] == "error"
    assert "cancelled" not in result
    assert "not issued by this paper simulator" in result["error"]


def test_upbit_live_order_hard_refused() -> None:
    """The guard must be structurally impossible to bypass, not a checked flag:
    it runs as the first statement in place_order/cancel_order, before any
    network call — see test_paper_capped_connectors_refuse_live.py."""
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="live-readonly")
    result = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=1)
    assert result["status"] == "error"
    assert "paper-only" in result["error"]

    cancel_result = up.cancel_order(cfg, "ORD1")
    assert cancel_result["status"] == "error"
    assert "paper-only" in cancel_result["error"]


def test_upbit_notional_order_fails_closed_when_quote_unavailable(monkeypatch) -> None:
    """A failed live-quote lookup must not fabricate a null-priced 'ok' fill."""
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    monkeypatch.setattr(up, "get_quote", lambda *a, **k: {"status": "error", "error": "network"})
    result = up.place_order(cfg, symbol="KRW-BTC", side="buy", notional=100_000)
    assert result["status"] == "error"


def test_upbit_place_order_requires_exactly_one_of_quantity_or_notional() -> None:
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    both = up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=1, notional=1000)
    neither = up.place_order(cfg, symbol="KRW-BTC", side="buy")
    assert both["status"] == "error"
    assert neither["status"] == "error"


def test_upbit_normalizes_market_symbol() -> None:
    assert up._normalize_market("krw/btc") == "KRW-BTC"
    assert up._normalize_market(" KRW-eth ") == "KRW-ETH"


def test_upbit_invalid_profile_rejected() -> None:
    with pytest.raises(up.UpbitConfigError):
        up.UpbitConfig.from_mapping({"profile": "live"})  # only paper/live-readonly


# --------------------------------------------------------------------------- #
# Redaction / service dispatch / classification
# --------------------------------------------------------------------------- #


def test_upbit_redacts_secret_key() -> None:
    cfg = up.UpbitConfig(access_key="access-1234", secret_key="super-secret")
    pub = up._public_config(cfg)
    assert "super-secret" not in str(pub)
    assert pub["access_key"].endswith("***")
    assert pub["secret_key"] == "***redacted***"


def test_upbit_service_unconfigured(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(up, "get_runtime_root", lambda: tmp_path)
    result = service.check_connection("upbit-paper-sdk")
    assert result["status"] == "error"
    assert result["connector"] == "upbit"
    assert result["transport"] == "broker_sdk"


def test_upbit_positions_report_the_coin_as_symbol_and_krw_as_currency(monkeypatch) -> None:
    """currency must be the currency average_cost is quoted in (unit_currency),
    not the coin -- otherwise the portfolio layer prices a BTC position in BTC."""
    monkeypatch.setattr(
        up,
        "_accounts",
        lambda cfg: [
            {"currency": "BTC", "balance": "0.5", "locked": "0", "avg_buy_price": "140000000", "unit_currency": "KRW"}
        ],
    )
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    result = up.get_positions(cfg)

    assert result["positions"] == [
        {
            "symbol": "BTC",
            "asset_type": "crypto",
            "currency": "KRW",
            "quantity": 0.5,
            "available": 0.5,
            "locked": 0.0,
            "average_cost": 140_000_000.0,
        }
    ]


def test_upbit_position_row_normalizes_as_a_krw_priced_crypto_position(monkeypatch) -> None:
    """End-to-end through the portfolio contract: src/portfolio/normalization.py
    must see a crypto position priced in KRW, not a stock priced in BTC."""
    monkeypatch.setattr(
        up,
        "_accounts",
        lambda cfg: [
            {"currency": "BTC", "balance": "0.5", "locked": "0", "avg_buy_price": "140000000", "unit_currency": "KRW"}
        ],
    )
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="paper")
    row = up.get_positions(cfg)["positions"][0]

    normalized = normalize_position("upbit", row)
    assert normalized["symbol"] == "BTC"
    assert normalized["asset_type"] == "crypto"
    assert normalized["currency"] == "KRW"
    assert normalized["cost_price"] == 140_000_000.0


def test_upbit_order_ops_classified_write() -> None:
    for name in ("place_order", "cancel_order"):
        assert UPBIT_TOOL_CLASS[name] is ToolClass.WRITE
    for name in ("get_positions", "get_account_snapshot"):
        assert UPBIT_TOOL_CLASS[name] is ToolClass.READ


@pytest.mark.parametrize("rows", [
    None, {}, [], [None], [{"currency": "KRW", "balance": "10"}],
    [{"currency": "KRW", "balance": "1", "locked": "NaN"}],
    [{"currency": "KRW", "balance": "-1", "locked": "1"}],
    [{"currency": "BTC", "balance": "0.000000001", "locked": "0"}],
    [{"currency": "BTC", "balance": "1", "locked": "0"}] * 2,
])
def test_upbit_invalid_balances_never_mean_empty(monkeypatch, rows):
    monkeypatch.setattr(up, "_request", lambda *args: rows)
    cfg = up.UpbitConfig(access_key="ak", secret_key="sk", profile="live-readonly")
    for read in (up.get_positions, up.get_account_snapshot):
        with pytest.raises(up.UpbitAPIError):
            read(cfg)


def test_upbit_pocket_valuation(tmp_path, monkeypatch):
    from decimal import Decimal
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.fx import FxQuote
    from src.portfolio.service import PortfolioService
    from src.portfolio.store import PortfolioStore

    cfg = up.UpbitConfig(access_key="fixture", secret_key="unused", profile="live-readonly")
    cash = dict(currency="KRW", balance="10000", locked="3000")
    coin = dict(currency="BTC", balance="0.001", locked="0.0003", unit_currency="KRW", avg_buy_price="50000000")
    book = [cash, coin]
    positions = [coin, cash]
    ticker = dict(market="KRW-BTC", trade_price=100000000, trade_timestamp=up.time.time_ns() // 1_000_000)
    calls = []

    def request(config, method, path, **kwargs):
        assert method == "GET"
        calls.append(path)
        if path == "/accounts":
            return book if len(calls) == 1 else positions
        assert path == "/ticker" and kwargs == {"params": {"markets": "KRW-BTC"}, "authed": False}
        return [ticker]

    monkeypatch.setattr(up, "_request", request)
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("spot", "upbit-live-sdk-readonly", "Spot")
    source = {"connection_id": "spot", "label": "Spot", "include_cash": True}
    settings.save({"display_currency": "KRW", "sources": [source]})
    rates = {key: Decimal(v) for key, v in {"USD": 1, "CNY": 7, "HKD": 8, "KRW": 1300}.items()}
    portfolio = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
        get_account=lambda _: up.get_account_snapshot(cfg),
        get_positions=lambda _: up.get_positions(cfg),
        get_quote=lambda symbol, *args, **kwargs: up.get_quote(symbol, config=cfg),
        fx_fetcher=lambda: FxQuote(rates, "2026-12-10T00:00:00+00:00"),
    )
    snapshot = portfolio.refresh()
    account, = snapshot["accounts"]
    assert snapshot["complete"], account
    assert portfolio.accounts(anonymize=True)["accounts"][0]["read_origin"] == "injected"
    assert portfolio.analysis_context()["account_allocation"][0]["read_origin"] == "injected"
    from datetime import datetime
    observed = snapshot["positions"][0]["price_as_of"]
    assert observed in portfolio.export_csv()
    assert portfolio.analysis_context()["holdings"][0]["spot_times"] == [
        {"broker": "upbit", "field": "price_as_of", "at": datetime.fromisoformat(observed).isoformat()}
    ]
    assert account["total_display"] == 143000 and account["cash_usd"] == 10
    assert snapshot["positions"][0]["unrealized_pnl_usd"] == 50
    assert calls == ["/accounts", "/accounts", "/ticker"]
    source["include_cash"] = False
    settings.save({"display_currency": "KRW", "sources": [source]})
    assert portfolio.refresh()["totals"]["usd"] == 100
    ticker["trade_timestamp"] -= 86_400_000
    excluded = portfolio.refresh()
    assert not excluded["complete"] and excluded["accounts"][0]["total_usd"] is None
    assert not excluded["positions"]
    ticker["trade_timestamp"] = up.time.time_ns() // 1_000_000
    for market in ("BTC-KRW", "KRW-ETH"):
        ticker["market"] = market
        failure = portfolio.refresh()
        assert not failure["complete"] and failure["accounts"][0]["total_usd"] is None
    ticker["market"] = "KRW-BTC"
    calls.clear()
    positions[0] = dict(coin, locked="0")
    failure = portfolio.refresh()
    assert not failure["complete"] and calls == ["/accounts", "/accounts"]
    assert "matching balance" in failure["accounts"][0]["error"]


def _order(uid, state="wait", **fields):
    return {**dict(uuid=uid, state=state, market="KRW-BTC", ord_type="limit", side="bid",
                   volume="1", remaining_volume="1", price="100", executed_volume="0"), **fields}


def test_upbit_order_totals_via_agent_and_cli(tmp_path, monkeypatch, capsys):
    import json
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    calls = []

    def request(cfg, method, path, *, params):
        assert method == "GET"
        calls.append(path)
        if path == "/orders/open":
            if params["state"] == "watch":
                return [_order("scheduled", "watch")]
            if params["page"] == 1:
                return [_order(str(i)) for i in range(100)]
            return [_order("partial", executed_volume="0.3", remaining_volume="0.7")]
        assert path == "/orders/closed"
        assert params["end_time"] - params["start_time"] == 604800000
        return [_order("no_fill", "cancel"),
                _order("spent", "cancel", ord_type="price", volume=None, remaining_volume=None,
                       price="20000", executed_volume="0.0002", executed_funds="19999", paid_fee="9.9995"),
                _order("done", "done", side="ask", executed_volume="1", remaining_volume="0")]

    monkeypatch.setattr(up, "_request", request)
    tool = TradingOrdersTool()
    options = dict(connection="upbit-paper-sdk", include_executions=True)
    data = json.loads(tool.execute(**options))
    assert data["page"]["totals"] == {"open_orders": 102, "executions": 3}
    page = data
    while "next_page_cursor" in page:
        page = json.loads(tool.execute(page_cursor=page["next_page_cursor"], **options))
        assert page["paper_reads_unverified"] and "is_paper" not in page
        assert page["page"]["offsets"]["open_orders"] == len(data["open_orders"])
        data["open_orders"].extend(page["open_orders"])
        data["executions"].extend(page["executions"])
    assert len({row["order_id"] for row in data["open_orders"]}) == 102
    assert data["status"] == "ok", data
    assert data["paper_reads_unverified"] and "is_paper" not in data
    assert len(data["open_orders"]) == 102 and calls == ["/orders/open"] * 3 + ["/orders/closed"]
    assert data["execution_scope"] == "upbit_order_totals" and data["execution_unit"] == "cumulative_per_order"
    assert [row["order_id"] for row in data["executions"]] == ["partial", "spent", "done"]
    spent = data["executions"][1]
    assert spent["price"] is None and spent["requested_funds"] == 20000
    assert spent["executed_funds"] == 19999 and spent["fee"] == 9.9995
    assert cmd_connector_orders("upbit-live-sdk-readonly", include_executions=True) == 0
    output = capsys.readouterr().out
    assert "cumulative fills" in output and "no_fill" not in output


def test_upbit_closed_saturated_window_splits_without_gaps(monkeypatch):
    monkeypatch.setattr(up, "_CLOSED_LIMIT", 2)
    windows = []

    def request(cfg, method, path, *, params):
        if path == "/orders/open":
            return []
        windows.append((params["start_time"], params["end_time"]))
        if len(windows) == 1:
            return [_order("aa"), _order("bb")]
        return [_order(str(len(windows)), "done", executed_volume="1", remaining_volume="0")]

    monkeypatch.setattr(up, "_request", request)
    rows = up.get_open_orders(up.UpbitConfig(), include_executions=True)["executions"]
    assert len(rows) == 2 and len(windows) == 3
    (start, end), (right, last), (first, left) = windows
    assert first == start and last == end and left + 1 == right


@pytest.mark.parametrize("invalid", [
    None, {}, [None], [_order("a"), _order("a")], [_order("a", "cancel")],
    [_order("a", executed_volume="NaN")], [_order("a", executed_volume=None)],
    [_order("a", executed_volume="0.5")], [_order("a", side="unknown")],
])
def test_upbit_invalid_book_is_not_empty(monkeypatch, invalid):
    monkeypatch.setattr(up, "_request", lambda *a, **k: invalid)
    with pytest.raises(up.UpbitAPIError):
        up.get_open_orders(up.UpbitConfig())


def test_upbit_order_moves_to_closed_during_read(monkeypatch):
    replies = iter([[_order("a")], [], [_order("a", "cancel")]])
    monkeypatch.setattr(up, "_request", lambda *a, **k: next(replies))
    with pytest.raises(up.UpbitAPIError, match="changed"):
        up.get_open_orders(up.UpbitConfig(), include_executions=True)


def test_upbit_saturated_page_limit_fails_closed(monkeypatch):
    monkeypatch.setattr(up, "_MAX_ORDER_REQUESTS", 1)
    monkeypatch.setattr(up, "_OPEN_LIMIT", 1)
    monkeypatch.setattr(up, "_request", lambda *a, **k: [_order("only")])
    with pytest.raises(up.UpbitAPIError, match="pagination"):
        up.get_open_orders(up.UpbitConfig())


def test_upbit_private_read_wire_contract(monkeypatch):
    """Verify the actual signed query sent over loopback with synthetic keys."""
    import hashlib
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlsplit

    jwt = pytest.importorskip("jwt")
    cfg = up.UpbitConfig(access_key="test-pocket", secret_key="x" * 64, profile="live-readonly")
    reads = []

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path)
            token = self.headers["Authorization"].removeprefix("Bearer ")
            claims = jwt.decode(token, cfg.secret_key, algorithms=["HS512"])
            assert claims["access_key"] == cfg.access_key
            assert claims["query_hash_alg"] == "SHA512"
            assert claims["query_hash"] == hashlib.sha512(route.query.encode()).hexdigest()
            reads.append((route.path, parse_qs(route.query), claims["nonce"]))
            self.send_response(200)
            self.end_headers()
            rows = [_order("one", "cancel")] if route.path.endswith("closed") else []
            self.wfile.write(json.dumps(rows).encode())

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Fixture) as server:
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        monkeypatch.setattr(up, "UPBIT_API_URL", f"http://127.0.0.1:{server.server_port}/v1")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            result = up.get_open_orders(cfg, include_executions=True)
        finally:
            server.shutdown()
            thread.join()
    assert result["executions"] == []
    assert [path for path, _, _ in reads] == ["/v1/orders/open", "/v1/orders/open", "/v1/orders/closed"]
    assert len({nonce for _, _, nonce in reads}) == 3
    assert [query["state"] for _, query, _ in reads[:2]] == [["wait"], ["watch"]]
    assert reads[2][1]["end_time"] == [str(result["closed_created_to_ms"])]


def test_exact_pair_directory_never_uses_keys_or_web_substitutes(tmp_path, monkeypatch):
    import json
    from src.tools.symbol_search_tool import SymbolSearchTool
    from src.trading.evidence import public_listing

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: "upbit-live-sdk-readonly")
    monkeypatch.setattr(up, "load_config", lambda: pytest.fail("private config"))
    monkeypatch.setattr(service, "_sdk_config", lambda *_: pytest.fail("profile config"))
    monkeypatch.setattr("src.tools.symbol_search_tool._search_eastmoney", lambda *_: pytest.fail("web substitute"))
    calls = []
    listing = {"market": "KRW-BTC", "market_event": {"warning": False, "caution": {"PRICE_FLUCTUATIONS": True}}}

    def directory(cfg, method, path, *, params, authed):
        assert not authed and not cfg.access_key and not cfg.secret_key
        assert (method, path, params) == ("GET", "/market/all", {"is_details": "true"})
        calls.append(path)
        return [listing]

    monkeypatch.setattr(up, "_request", directory)
    for pid in ("upbit-paper-sdk", "upbit-live-sdk-readonly"):
        match, = public_listing(pid, "krw-btc")["instruments"]
        assert match["caution"] and not match["warning"] and "active" not in match
        assert (match["base_currency"], match["quote_currency"]) == ("BTC", "KRW")
    data = json.loads(SymbolSearchTool().execute(query="krw/btc"))["data"]
    assert data["sources"] == {"upbit": "ok"} and data["candidates"][0]["symbol"] == "KRW-BTC"
    assert not json.loads(SymbolSearchTool().execute(query="KRW-MISSING"))["data"]["candidates"]
    for pid in ("upbit-paper-trade", "binance-live-trade", "okx-paper-trade", "mt5-live-sdk-readonly", ""):
        with pytest.raises(ValueError):
            public_listing(pid, "KRW-BTC")
    for symbol in ("BTC-KRW", "BTC", "KRW-", "KRW-BTC/ETH"):
        with pytest.raises(ValueError):
            public_listing("upbit-live-sdk-readonly", symbol)
    assert service.search_instruments("KRW-BTC", "upbit-paper-sdk", access_key="unused")["status"] == "error"
    assert len(calls) == 4


@pytest.mark.parametrize("rows", [[], [None], [{}], [{"market": "KRW-BTC"}],
    [{"market": "KRW-BTC", "market_event": {"warning": 0, "caution": {"a": True}}}],
    [{"market": "KRW-BTC", "market_event": {"warning": False, "caution": {"a": "false"}}}],
    [{"market": "KRW-BTC", "market_event": {"warning": False, "caution": {"a": False}}}] * 2])
def test_malformed_public_directory_is_not_an_empty_success(monkeypatch, rows):
    monkeypatch.setattr(up, "_request", lambda *args, **kwargs: rows)
    assert up.search_instruments("KRW-BTC")["status"] == "error"


@pytest.mark.parametrize("stamp", [None, True, "bad", 1800000000000.5, 1800000000001,
                                   1799913600000, 1799913599999, 1800000000])
def test_upbit_trade_clock_required_before_price_or_simulation(monkeypatch, stamp):
    monkeypatch.setattr(up.time, "time_ns", lambda: 1800000000000000000)
    ticker = dict(market="KRW-BTC", trade_price=100000000, trade_timestamp=stamp)
    monkeypatch.setattr(up, "_request", lambda *a, **kw: [ticker])
    cfg = up.UpbitConfig(profile="paper")
    assert up.get_quote("KRW-BTC", config=cfg)["status"] == "error"
    assert up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=0.01)["status"] == "error"
    for valid in (1800000000000, "1799913600001"):
        ticker["trade_timestamp"] = valid
        assert up.get_quote("KRW-BTC", config=cfg)["quote"]["time"] == str(valid)
        assert up.place_order(cfg, symbol="KRW-BTC", side="buy", quantity=0.01)["order_status"] == "simulated_fill"
