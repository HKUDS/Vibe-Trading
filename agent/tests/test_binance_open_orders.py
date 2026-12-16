"""Exercise the real CCXT all-symbol guard without calling a broker (#2090)."""

import ccxt
import pytest

from src.trading.connectors.binance import sdk


@pytest.fixture
def exchange(monkeypatch):
    monkeypatch.setattr(sdk, "getproxies", lambda: {})
    client = sdk._exchange(sdk.BinanceConfig())
    client.set_markets([{
        "id": "BTCUSDT", "symbol": "BTC/USDT", "base": "BTC", "quote": "USDT",
        "type": "spot", "spot": True, "swap": False, "future": False,
        "option": False, "contract": False, "linear": None, "inverse": None,
    }])
    monkeypatch.setattr(sdk, "_exchange", lambda _config: client)
    return client


def test_all_symbol_read_reaches_the_endpoint_and_returns_the_resting_order(exchange, monkeypatch):
    calls = []

    def read(params):
        calls.append(params)
        return [{"symbol": "BTCUSDT", "orderId": 17, "price": "100.0", "origQty": "1.0",
                 "executedQty": "0.0", "status": "NEW", "side": "BUY", "type": "LIMIT",
                 "time": 1700000000000}]

    monkeypatch.setattr(exchange, "privateGetOpenOrders", read)
    result = sdk.get_open_orders(sdk.BinanceConfig())
    assert calls == [{}]
    assert len(result["open_orders"]) == 1
    assert result["open_orders"][0]["order_id"] == "17"
    assert result["open_orders"][0]["symbol"] == "BTC/USDT"
    assert exchange.enableRateLimit is True


@pytest.mark.parametrize("error", [ccxt.AuthenticationError, ccxt.NetworkError, ccxt.RateLimitExceeded, ccxt.ExchangeError])
def test_real_read_failures_are_not_reported_as_an_empty_order_book(exchange, monkeypatch, error):
    def read(_params):
        raise error("synthetic broker failure")

    monkeypatch.setattr(exchange, "privateGetOpenOrders", read)
    with pytest.raises(error, match="synthetic broker failure"):
        sdk.get_open_orders(sdk.BinanceConfig())


@pytest.mark.parametrize("raw", [None, {}, [None], [{}], [{"symbol": "BTCUSDT"}]])
def test_unreadable_orders_never_become_empty(exchange, monkeypatch, raw):
    monkeypatch.setattr(exchange, "privateGetOpenOrders", lambda params: raw)
    with pytest.raises(sdk.BinanceConfigError):
        sdk.get_open_orders(sdk.BinanceConfig())


@pytest.mark.parametrize("raw", [{}, {"balances": None}, {"balances": [{}]},
    {"balances": [{"asset": "BTC", "free": "1"}]},
    {"balances": [{"asset": "BTC", "free": "1", "locked": "0"}] * 2},
])
def test_unreadable_spot_balances_are_not_flat(exchange, monkeypatch, raw):
    monkeypatch.setattr(exchange, "privateGetAccount", lambda params: raw)
    for read in (sdk.get_account_snapshot, sdk.get_positions):
        with pytest.raises(sdk.BinanceConfigError):
            read(sdk.BinanceConfig())


def test_explicit_empty_spot_book_and_fractional_totals(exchange, monkeypatch):
    balances = []
    monkeypatch.setattr(exchange, "privateGetAccount", lambda params: {"uid": 123456, "accountType": "SPOT", "balances": balances})
    assert sdk.get_account_snapshot(sdk.BinanceConfig())["balances"] == []
    balances.append({"asset": "BTC", "free": "0.1", "locked": "0.2"})
    assert sdk.get_positions(sdk.BinanceConfig())["positions"][0]["quantity"] == 0.3


def test_pair_scoped_fills_without_resting_orders(exchange, monkeypatch, capsys, tmp_path):
    import json
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    requests = []
    fill = {"symbol": "BTCUSDT", "id": 1, "orderId": 2, "price": "100", "qty": "0.125",
            "time": 1700000000000, "isBuyer": True, "isMaker": False, "quoteQty": "12.5"}

    def orders(params):
        requests.append(params)
        return []

    def trades(params):
        requests.append(params)
        return [fill]

    monkeypatch.setattr(exchange, "privateGetOpenOrders", orders)
    monkeypatch.setattr(exchange, "privateGetMyTrades", trades)
    with pytest.raises(sdk.BinanceConfigError, match="symbol"):
        sdk.get_open_orders(sdk.BinanceConfig(), include_executions=True)
    assert not requests
    kwargs = dict(symbol="BTC-USDT", include_executions=True)
    result = json.loads(TradingOrdersTool().execute(connection="binance-paper-sdk", **kwargs))
    assert result["status"] == "ok", result
    assert result["open_orders"] == [] and result["executions"][0]["quantity"] == 0.125
    assert cmd_connector_orders("binance-paper-sdk", **kwargs) == 0
    output = capsys.readouterr().out
    assert "No open orders" in output and "BTC/USDT" in output and "0.125" in output
    assert requests == [{"symbol": "BTCUSDT"}] * 4
    fill["symbol"] = "ETHUSDT"
    with pytest.raises(sdk.BinanceConfigError, match="mismatched"):
        sdk.get_open_orders(sdk.BinanceConfig(), **kwargs)


@pytest.mark.parametrize("response", [
    None, {}, {"id": None}, {"id": "17", "symbol": "ETH/USDT"},
    {"id": "17", "symbol": "BTC/USDT", "status": "rejected"},
])
def test_binance_bad_write_acknowledgement(exchange, monkeypatch, response):
    monkeypatch.setattr(exchange, "create_order", lambda *args: response)
    monkeypatch.setattr(exchange, "cancel_order", lambda *args: response)
    cfg = sdk.BinanceConfig(api_key="offline", api_secret="offline")
    result = sdk.place_order(cfg, symbol="BTC-USDT", side="buy", quantity=0.1)
    assert result["status"] == "error"
    assert sdk.cancel_order(cfg, "17", symbol="BTC-USDT")["status"] == "error"


def test_binance_spot_uid_and_testnet_do_not_alias(exchange, monkeypatch):
    payload = {"uid": 9007199254740993, "accountType": "SPOT", "canTrade": True, "balances": []}
    monkeypatch.setattr(exchange, "privateGetAccount", lambda params: payload)
    paper = sdk.get_account_snapshot(sdk.BinanceConfig(profile="paper"))
    live = sdk.get_account_snapshot(sdk.BinanceConfig(profile="live-readonly"))
    assert paper["account_scope"] != live["account_scope"]
    assert "9007199254740993" not in str(live)
    assert live["uid_hint"] == "0993"
    payload["uid"] += 1
    assert sdk.get_account_snapshot(sdk.BinanceConfig(profile="live-readonly"))["account_scope"] != live["account_scope"]


@pytest.mark.parametrize("stamp,price", [
    ("2026-12-01T00:00:00Z", "1"), ("2026-12-01T00:05:02Z", "1"),
    ("2026-12-01T00:05:01", "1"), ("2026-12-01T00:05:01Z", "NaN"),
    ("2026-12-01T00:05:01Z", "0"),
])
def test_binance_rejects_stale_or_invalid_usdt_conversion(stamp, price):
    from datetime import datetime
    from src.trading.connectors.binance.spot import _reference

    with pytest.raises(ValueError):
        _reference({"time": stamp, "price": price}, datetime.fromisoformat("2026-12-01T00:05:01Z"))


def test_binance_ccxt_order_sizes_and_cancellation_receipts(exchange, monkeypatch):
    from decimal import Decimal

    exchange.markets["BTC/USDT"].update(
        info={"orderTypes": ["LIMIT", "MARKET"]}, precision={"amount": 1e-6, "price": .01},
    )
    sent = []
    monkeypatch.setattr(exchange, "fetch", lambda *a, **kw: pytest.fail("Unexpected outbound request"))

    def receive(params, canceled=False):
        sent.append(params)
        return {"symbol": "BTCUSDT", "orderId": 17, "status": "CANCELED" if canceled else "NEW",
                "side": params.get("side", "BUY"), "type": params.get("type", "LIMIT"),
                "price": "50000", "origQty": "0.001", "executedQty": "0"}

    monkeypatch.setattr(exchange, "privatePostOrder", receive)
    monkeypatch.setattr(exchange, "privateDeleteOrder", lambda params: receive(params, True))
    cfg = sdk.BinanceConfig(api_key="offline", api_secret="offline")
    for side in ("buy", "sell"):
        for size, unit in [({"quantity": .001}, "quantity"), ({"notional": 50}, "quoteOrderQty")]:
            result = sdk.place_order(cfg, side=side, symbol="BTC-USDT", **size)
            assert result["status"] == "ok", result
            assert set(sent[-1]).intersection({"quantity", "quoteOrderQty"}) == {unit}
            assert Decimal(str(sent[-1][unit])) == Decimal(str(next(iter(size.values()))))
    assert sdk.cancel_order(cfg, "17", symbol="BTC-USDT")["status"] == "ok"
    assert str(sent[-1]["orderId"]) == "17" and len(sent) == 5

    limit = dict(symbol="BTC-USDT", side="buy", quantity=.001, order_type="limit", limit_price=50000)
    for token in ("day", "", "unknown"):
        assert "time_in_force" in sdk.place_order(cfg, time_in_force=token, **limit)["error"]
    assert len(sent) == 5
    for tif in ("gtc", "ioc", "fok"):
        assert sdk.place_order(cfg, time_in_force=tif, **limit)["status"] == "ok"
        assert sent[-1]["type"] == "LIMIT" and sent[-1]["timeInForce"] == tif.upper()
        assert Decimal(sent[-1]["price"]) == 50000 and Decimal(sent[-1]["quantity"]) == Decimal(".001")
    assert len(sent) == 8


@pytest.mark.parametrize("asset,free", [("BTC", "999"), ("ETH", "1"), ("BTC", True)])
def test_binance_raw_wallet_must_match_ccxt_asset_and_balance(exchange, monkeypatch, asset, free):
    raw = {"asset": asset, "free": free, "locked": "0"}
    wallet = {"info": {"uid": 123456, "accountType": "SPOT", "balances": [raw]},
              "BTC": {"free": 1, "used": 0, "total": 1}}
    monkeypatch.setattr(exchange, "fetch_balance", lambda: wallet)
    with pytest.raises(sdk.BinanceConfigError):
        sdk.get_account_snapshot(sdk.BinanceConfig())


@pytest.mark.parametrize("reply", [17, 18, None])
def test_live_cancellation_receipt_through_service(exchange, monkeypatch, tmp_path, reply):
    from src.live import sdk_order_gate as gate
    from src.trading import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(exchange, "fetch", lambda *a, **kw: pytest.fail("Unexpected outbound request"))
    monkeypatch.setattr(service, "_sdk_config", lambda *a: sdk.BinanceConfig(
        profile="live", api_key="offline", api_secret="offline"))
    sent = []

    def receive(params):
        sent.append(params)
        if reply is None:
            raise TimeoutError("private-data")
        return {"symbol": "BTCUSDT", "orderId": reply, "status": "CANCELED", "side": "BUY",
                "type": "LIMIT", "price": "50000", "origQty": "0.001", "executedQty": "0"}

    monkeypatch.setattr(exchange, "privateDeleteOrder", receive)
    result = service.cancel_order("17", "binance-live-trade", symbol="BTC-USDT")
    assert len(sent) == 1 and str(sent[0]["orderId"]) == "17"
    assert "private-data" not in str(result)
    expected = "order_cancelled" if reply == 17 else "order_cancel_unconfirmed"
    assert result[gate.LIVE_ACTION_RESULT_KEY]["kind"] == expected
    assert result["cancel_state"] == ("confirmed" if reply == 17 else "unknown")


def test_spot_fill_joins_raw_fees_by_trade_not_order(exchange, monkeypatch):
    first = dict(symbol="BTCUSDT", id=1, orderId=5, price="100", qty="0.125", time=1700000000000,
                 isBuyer=True, isMaker=False, quoteQty="12.5", commission="0.00001050", commissionAsset="BNB")
    second = dict(first, id=2, time=first["time"]+1, commission="0", commissionAsset="BTC")
    rows = [second, first]
    monkeypatch.setattr(exchange, "privateGetOpenOrders", lambda params: [])
    monkeypatch.setattr(exchange, "privateGetMyTrades", lambda params: rows)

    def read():
        return sdk.get_open_orders(sdk.BinanceConfig(), symbol="BTC-USDT", include_executions=True)["executions"]

    assert {x["trade_id"]: (x["fee"], x["fee_currency"]) for x in read()} == {
        "1": ("0.00001050", "BNB"), "2": ("0", "BTC"),
    }
    for bad in (dict(id=1), dict(orderId=None), dict(commissionAsset=""), dict(commission="NaN"),
                dict(commission="-1"), dict(isBuyer=None), dict(time=None),
                dict(quoteQty=None), dict(quoteQty="NaN"), dict(quoteQty="-1"), dict(quoteQty="12.49999999")):
        rows[0] = dict(second, **bad)
        with pytest.raises(sdk.BinanceConfigError):
            read()
    rows[0] = second
    parse = exchange.parse_trades
    for bad in (dict(order="91"), dict(id="1"), dict(side="sell"), dict(amount=12), dict(cost=0)):
        monkeypatch.setattr(exchange, "parse_trades",
                            lambda *args, patch=bad: [dict(row, **patch) for row in parse(*args)])
        with pytest.raises(sdk.BinanceConfigError, match="Mismatched"):
            read()


def test_spot_cost_uses_declared_precision_and_truncates_only():
    row = dict(qty="0.01000001", price="1.25", quoteQty="0.01250001")
    market = {"info": {"quoteAssetPrecision": 8}}
    sdk._check_spot_cost(row, market)
    sdk._check_spot_cost(dict(row, quoteQty="0.0125000125"), {})
    with pytest.raises(sdk.BinanceConfigError):
        sdk._check_spot_cost(row, {})
    for wrong in ("0.01250002", "0.0125", "0.01250001249999999999", True):
        with pytest.raises(sdk.BinanceConfigError):
            sdk._check_spot_cost(dict(row, quoteQty=wrong), market)
