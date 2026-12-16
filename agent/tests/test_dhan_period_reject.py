"""Dhan history must reject unsupported periods instead of serving daily bars."""

from __future__ import annotations

from src.trading.connectors.dhan import sdk as dhan_sdk


def _candles():
    return {"status": "success", "data": {
        "timestamp": [1700000000], "open": [10], "high": [11], "low": [9], "close": [10], "volume": [5],
    }}


class _FakeDhanClient:
    def __init__(self) -> None:
        self.daily_calls = 0
        self.intraday_calls = 0

    def historical_daily_data(self, **kwargs):
        self.daily_calls += 1
        return _candles()

    def intraday_minute_data(self, **kwargs):
        assert kwargs["interval"] == 5
        self.intraday_calls += 1
        return _candles()


def test_dhan_rejects_hour_period_instead_of_daily(monkeypatch) -> None:
    fake = _FakeDhanClient()
    monkeypatch.setattr(dhan_sdk, "_dhan_client", lambda cfg: fake)
    cfg = dhan_sdk.DhanConfig(client_id="x", access_token="y", profile="paper")
    out = dhan_sdk.get_historical_bars("RELIANCE", config=cfg, period="1H", limit=24)
    assert out["status"] == "error"
    assert "unsupported period" in out["error"]
    assert fake.daily_calls == 0
    assert fake.intraday_calls == 0


def test_dhan_keeps_supported_daily_and_intraday(monkeypatch) -> None:
    fake = _FakeDhanClient()
    monkeypatch.setattr(dhan_sdk, "_dhan_client", lambda cfg: fake)
    cfg = dhan_sdk.DhanConfig(client_id="x", access_token="y", profile="paper")
    daily = dhan_sdk.get_historical_bars("2885", config=cfg, period="1D", limit=10)
    assert daily["status"] == "ok"
    assert fake.daily_calls == 1
    minute = dhan_sdk.get_historical_bars("2885", config=cfg, period="5m", limit=10)
    assert minute["status"] == "ok"
    assert fake.intraday_calls == 1


def test_reject_invalid_data_and_mismatched_accounts(monkeypatch):
    from types import SimpleNamespace

    reply = {"status": "failure", "remarks": "private", "data": []}
    fake = SimpleNamespace(
        get_positions=lambda: reply, get_order_list=lambda: reply, get_fund_limits=lambda: reply,
        quote_data=lambda _: reply, historical_daily_data=lambda **_: reply,
    )
    monkeypatch.setattr(dhan_sdk, "_dhan_client", lambda cfg: fake)
    cfg = dhan_sdk.DhanConfig(client_id="x", access_token="y")
    for read in (dhan_sdk.get_account_snapshot, dhan_sdk.get_positions, dhan_sdk.get_open_orders):
        result = read(cfg)
        assert result["status"] == "error" and "private" not in str(result)
    reply.update(status="success")
    assert dhan_sdk.get_positions(cfg)["positions"] == []
    reply["data"] = [{"dhanClientId": "wrong", "netQty": 1, "tradingSymbol": "X"}]
    assert dhan_sdk.get_positions(cfg)["status"] == "error"
    reply["data"] = [{"orderId": "1", "orderStatus": "UNKNOWN"}]
    assert dhan_sdk.get_open_orders(cfg)["status"] == "error"
    reply["data"] = {"NSE_EQ": {"999": {"last_price": 10}}}
    assert dhan_sdk.get_quote("2885", config=cfg)["status"] == "error"
    reply.update(_candles())
    reply["data"]["volume"] = []
    assert dhan_sdk.get_historical_bars("2885", config=cfg)["status"] == "error"
    assert dhan_sdk.get_quote("RELIANCE", config=cfg)["status"] == "error"


def test_dhan_sdk_http_read_contract(tmp_path, monkeypatch):
    """Exercise real SDK request construction and parsing with local HTTP replies."""
    import json
    import pytest
    import requests
    from src.trading import service

    pytest.importorskip("dhanhq")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    money = {"availabelBalance": 100, "dhanClientId": "x"}
    position = {"netQty": 1, "tradingSymbol": "X", "realizedProfit": 7, "unrealizedProfit": 8}
    quote = {"last_price": 10, "ohlc": {"open": 9, "high": 11, "low": 8, "close": 9}}
    replies = {
        "fundlimit": money, "positions": [position], "orders": [{"orderId": "1", "orderStatus": "PENDING"}],
        "marketfeed/quote": {"status": "success", "data": {"NSE_EQ": {"2885": quote}}},
        "charts/historical": _candles()["data"], "charts/intraday": _candles()["data"],
    }
    seen = []

    def replay(self, request, **kwargs):
        path = request.url.removeprefix("https://api.dhan.co/v2/")
        assert path in replies
        assert request.method == ("POST" if "/" in path else "GET")
        assert kwargs["timeout"] == 15
        if request.body:
            body = json.loads(request.body)
            if path == "marketfeed/quote":
                assert body["NSE_EQ"] == [2885]
            else:
                assert body["securityId"] == "2885" and body["exchangeSegment"] == "NSE_EQ"
                if path == "charts/intraday":
                    assert body["interval"] == 5
        seen.append(path)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(replies[path]).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", replay)
    for profile in ("dhan-paper-sdk", "dhan-paper-trade", "dhan-live-sdk-readonly"):
        args = dict(profile_id=profile, client_id="x", access_token="fixture")
        assert service.get_account(**args)["account"]["available_margin"] == 100
        row = service.get_positions(**args)["positions"][0]
        assert row["realized_pnl"] == 7 and row["unrealized_pnl"] == 8
        if profile == "dhan-paper-trade":
            before = seen.copy()
            assert service.get_open_orders(**args)["paper_guard"] == "simulated_locally"
            assert seen == before
        else:
            assert service.get_open_orders(**args)["open_orders"][0]["order_id"] == "1"
        assert service.get_quote("2885", **args)["quote"]["last"] == 10
        for period in ("1d", "5m"):
            assert service.get_history("2885", period=period, **args)["bars"][0]["volume"] == 5
    assert seen == list(replies) + [path for path in replies if path != "orders"] + list(replies)

    def unauthorized(self, request, **kwargs):
        response = requests.Response()
        response.status_code = 401
        response._content = b'{"errorMessage": "sensitive"}'
        return response

    monkeypatch.setattr(requests.Session, "send", unauthorized)
    for read in (service.get_account, service.get_positions, service.get_open_orders):
        result = read(**args)
        assert result["status"] == "error"
        assert "sensitive" not in str(result) and "fixture" not in str(result)
    assert service.get_quote("2885", **args)["status"] == "error"
    assert service.get_history("2885", **args)["status"] == "error"


def test_dhan_day_fills_http(monkeypatch, tmp_path, capsys):
    """Exercise the pinned SDK, including partial fills after cancellation."""
    import json
    import pytest
    import requests
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool
    from src.trading import service

    pytest.importorskip("dhanhq")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(dhan_sdk, "config_path", lambda: tmp_path / "dhan.json")
    dhan_sdk.save_config(dhan_sdk.DhanConfig(client_id="123", access_token="fixture"))
    common = dict(dhanClientId="123", exchangeSegment="NSE_EQ", securityId="2885",
                  transactionType="BUY", tradingSymbol="RELIANCE", orderId="1")
    orders = [dict(common, orderStatus="CANCELLED", quantity=10, filledQty=3),
              dict(common, orderId="2", orderStatus="PART_TRADED", quantity=8, filledQty=1)]
    fill = dict(common, exchangeTradeId="51", tradedQuantity=1, tradedPrice=100.5,
                exchangeTime="2026-12-15 10:15:00", private="hidden")
    trades = [fill, dict(fill, exchangeTradeId="52", tradedQuantity=2),
              dict(fill, orderId="2", exchangeTradeId="53")]
    seen = []

    def replay(self, request, **kwargs):
        path = request.url.removeprefix("https://api.dhan.co/v2/").rstrip("/")
        seen.append((request.method, path))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"orders": orders, "trades": trades}[path]).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", replay)
    local = service.get_open_orders("dhan-paper-trade", include_executions=True)
    assert local["paper_guard"] == "simulated_locally" and seen == []
    for profile in ("dhan-paper-sdk", "dhan-live-sdk-readonly"):
        seen.clear()
        assert service.get_open_orders(profile)["open_orders"][0]["order_id"] == "2"
        assert seen == [("GET", "orders")]
        output = TradingOrdersTool().execute(connection=profile, include_executions=True)
        assert "hidden" not in output and "fixture" not in output
        result = json.loads(output)
        assert [row["trade_id"] for row in result["executions"]] == ["51", "52", "53"]
        assert result["execution_scope"] == "dhan_today"
        assert seen[-2:] == [("GET", "orders"), ("GET", "trades")]
        assert cmd_connector_orders(profile, include_executions=True) == 0
        rendered = capsys.readouterr().out
        assert "100.5" in rendered and "today" in rendered and "hidden" not in rendered

    for bad in ({"dhanClientId": "999"}, {"exchangeTradeId": "51"}, {"tradedPrice": "nan"},
                {"tradedQuantity": True}, {"tradedQuantity": 1.5}, {"transactionType": "?"}):
        trades[1] = dict(fill, exchangeTradeId="52") | bad
        result = service.get_open_orders(profile, include_executions=True)
        assert result["status"] == "error" and "executions" not in result
    trades.clear()
    assert service.get_open_orders(profile, include_executions=True)["status"] == "error"
    orders.clear()
    assert service.get_open_orders(profile, include_executions=True)["executions"] == []
