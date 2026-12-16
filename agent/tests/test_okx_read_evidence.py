"""OKX must distinguish an empty list from a failed read."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.trading.connectors.okx import sdk
from src.trading.connectors.binance import sdk as binance


@pytest.mark.parametrize("response", [None, {}, {"code": "0"}, {"code": "0", "data": [None]},
                                      {"code": "50011", "data": []}, {"code": "0", "data": [{}]}])
def test_failed_or_unmapped_private_replies_do_not_prove_a_flat_account(monkeypatch, response):
    client = SimpleNamespace(get_account_balance=lambda: response, get_positions=lambda: response,
                             get_order_list=lambda: response)
    monkeypatch.setattr(sdk, "_account_client", lambda _: client)
    monkeypatch.setattr(sdk, "_trade_client", lambda _: client)
    for read in (sdk.get_account_snapshot, sdk.get_positions, sdk.get_open_orders):
        assert read(sdk.OKXConfig())["status"] == "error"


def test_empty_orders_and_failed_fills_are_distinct(monkeypatch):
    monkeypatch.setattr(sdk, "_account_client", lambda _: SimpleNamespace(
        get_account_config=lambda: {"code": "0", "data": [{"uid": "100001"}]}))
    client = SimpleNamespace(get_order_list=lambda: {"code": "0", "data": []},
                             get_fills=lambda: {"code": "50113", "data": []})
    monkeypatch.setattr(sdk, "_trade_client", lambda _: client)
    assert sdk.get_open_orders(sdk.OKXConfig())["status"] == "ok"
    assert sdk.get_open_orders(sdk.OKXConfig(), include_executions=True)["status"] == "error"


def test_health_requires_balance_and_configured_identity(monkeypatch):
    monkeypatch.setattr(sdk, "okx_available", lambda: True)
    cfg = sdk.OKXConfig(api_key="test", api_secret="test", passphrase="test", expected_uid="100001")
    client = SimpleNamespace(get_account_balance=lambda: {"code": "50113", "data": []})
    monkeypatch.setattr(sdk, "_account_client", lambda _: client)
    assert sdk.check_status(cfg)["status"] == "error"
    client.get_account_balance = lambda: {"code": "0", "data": [{"totalEq": "0", "details": []}]}
    assert sdk.check_status(cfg)["status"] == "error"
    for uid in ("200002", cfg.expected_uid):
        client.get_account_config = lambda: {"code": "0", "data": [{"uid": uid}]}
        result = sdk.check_status(cfg)
        assert (result["status"] == "ok") == (uid == cfg.expected_uid)
        assert uid not in str(result) and cfg.expected_uid not in str(result)


def test_market_data_filters_and_bar_order(monkeypatch):
    client = SimpleNamespace()
    monkeypatch.setattr(sdk, "_market_client", lambda _: client)
    calls = []

    def incompatible(**kwargs):
        calls.append(kwargs)
        raise TypeError

    client.get_ticker = incompatible
    cfg = sdk.OKXConfig()
    assert sdk.get_quote("BTC-USDT", config=cfg)["status"] == "error"
    assert calls == [{"instId": "BTC-USDT"}]
    client.get_ticker = lambda **_: {"code": "0", "data": [{"instId": "ETH-USDT", "last": "10"}]}
    assert sdk.get_quote("BTC-USDT", config=cfg)["status"] == "error"
    for module, config in [(sdk, cfg), (binance, binance.BinanceConfig())]:
        assert module.get_historical_bars("BTC-USDT", config=config, period="unsupported")["status"] == "error"
    rows = [[ts, "10", "11", "9", "10", "0", "1"] for ts in ("1728057600000", "1727884800000", "1727971200000")]
    client.get_candlesticks = lambda **_: {"code": "0", "data": rows}
    assert [r["time"] for r in sdk.get_historical_bars("BTC-USDT", config=cfg)["bars"]] == sorted(row[0] for row in rows)
    rows.append(rows[0])
    assert sdk.get_historical_bars("BTC-USDT", config=cfg)["status"] == "error"


@pytest.mark.parametrize("last", [None, 0, -1, True, "nan", "inf", "bad", 1])
def test_ticker_requires_matching_market_and_positive_last(monkeypatch, last):
    from src.trading.connectors.upbit import sdk as upbit

    stamp = upbit.time.time_ns() // 1_000_000
    client = SimpleNamespace(fetch_ticker=lambda symbol: {"symbol": "BTC/USDT", "last": last, "timestamp": stamp})
    monkeypatch.setattr(binance, "_public_exchange", lambda _, pair: client)
    monkeypatch.setattr(upbit, "_request", lambda *a, **kw: [
        {"market": "KRW-BTC", "trade_price": last, "trade_timestamp": stamp},
    ])
    for module, cfg, symbol, other in [
        (binance, binance.BinanceConfig(), "BTC-USDT", "ETH-USDT"),
        (upbit, upbit.UpbitConfig(), "KRW-BTC", "KRW-ETH"),
    ]:
        assert (module.get_quote(symbol, config=cfg)["status"] == "ok") == (last == 1 and not isinstance(last, bool))
        assert module.get_quote(other, config=cfg)["status"] == "error"


def test_search_cannot_change_the_selected_binance_environment(monkeypatch):
    from src.trading import service

    monkeypatch.setattr(binance, "_exchange", lambda _: pytest.fail("Unexpected network call"))
    for override in ({"profile": "live"}, {"environment": "live"}):
        with pytest.raises(ValueError, match="environment override"):
            service.search_instruments("BTC-USDT", "binance-paper-sdk", **override)


@pytest.mark.parametrize("period,unit,stamp,valid", [
    ("1m", 1, "2026-12-15T16:52:00", True),
    ("1m", True, "2026-12-15T16:52:00", False),
    ("1m", None, "2026-12-15T16:52:00", False),
    ("240m", 240, "2026-12-15T16:00:00", True),
    ("240m", 60, "2026-12-15T16:00:00", False),
    ("240m", 240, "2026-12-15T15:00:00", False),
    ("1D", None, "2026-12-15T00:00:00", True),
    ("1d", 1, "2026-12-15T00:00:00", False),
    ("1d", None, "2026-12-15T01:00:00", False),
    ("1w", None, "2026-12-14T00:00:00", True),
    ("1w", None, "2026-12-15T00:00:00", False),
    ("1M", None, "2026-12-01T00:00:00", True),
    ("1M", None, "2026-12-02T00:00:00", False),
])
def test_upbit_rejects_wrong_candle_period(monkeypatch, period, unit, stamp, valid):
    from src.trading.connectors.upbit import sdk as upbit

    row = dict(market="KRW-BTC", candle_date_time_utc=stamp, opening_price=11, low_price=10,
               high_price=13, trade_price=12, candle_acc_trade_volume=2)
    if unit is not None:
        row["unit"] = unit
    monkeypatch.setattr(upbit, "_request", lambda *a, **kw: [row])
    reply = upbit.get_historical_bars("KRW-BTC", config=upbit.UpbitConfig(), period=period)
    assert reply["status"] == ("ok" if valid else "error")
    assert bool(reply["bars"]) == valid


def test_upbit_public_candles_confirm_symbol_and_order(monkeypatch):
    from src.trading.connectors.upbit import sdk as upbit

    candles = [dict(market="KRW-BTC", candle_date_time_utc=f"2026-01-0{day}T00:00:00",
                    opening_price=11, low_price=10, high_price=13, trade_price=12,
                    candle_acc_trade_volume=0) for day in (2, 1)]
    monkeypatch.setattr(upbit, "_request", lambda *a, **kw: candles)

    def read():
        return upbit.get_historical_bars("KRW-BTC", config=upbit.UpbitConfig(), limit=2)

    assert read()["status"] == "ok"
    for field, value in [("market", "KRW-ETH"), ("high_price", 11), ("candle_acc_trade_volume", -1),
                         ("candle_date_time_utc", "bad"), ("candle_date_time_utc", candles[1]["candle_date_time_utc"])]:
        original = candles[0][field]
        candles[0][field] = value
        assert read()["status"] == "error"
        candles[0][field] = original


@pytest.mark.parametrize("profile,flag", [("paper", "1"), ("live-readonly", "0"), ("live", "0")])
def test_okx_sdk_headers_and_destination_before_transport(monkeypatch, profile, flag):
    import httpx

    pytest.importorskip("okx")
    cfg = sdk.OKXConfig(profile=profile, api_key="offline", api_secret="offline", passphrase="offline")
    received = []

    def respond(client, request):
        received.append(request)
        return httpx.Response(200, json={"code": "0", "data": []}, request=request)

    monkeypatch.setattr(httpx.Client, "_send_single_request", respond)
    with sdk._market_client(cfg) as market:
        market.get_ticker(instId="BTC-USDT")
        market.get_candlesticks(instId="BTC-USDT")
        assert len(received) == 2
        assert not any(k.startswith("ok-access-") for r in received for k in r.headers)
        with pytest.raises(sdk.OKXConfigError, match="unsigned"):
            market.get("/test", headers={"OK-ACCESS-KEY": "offline", "x-simulated-trading": flag})
    with sdk._account_client(cfg) as account:
        account.get_account_balance()
        assert received[-1].headers["ok-access-key"] == "offline"
        with pytest.raises(sdk.OKXConfigError, match="environment"):
            account.get("https://example.org/test", headers={"x-simulated-trading": flag})
    with sdk._trade_client(cfg) as trade:
        trade.get_order_list()
        assert received[-1].headers["ok-access-sign"]
        trade.flag = "0" if flag == "1" else "1"
        with pytest.raises(sdk.OKXConfigError, match="environment"):
            trade.get_order_list()
        with pytest.raises(sdk.OKXConfigError, match="environment"):
            trade.post("/test")
    assert len(received) == 4
    assert all(r.headers["x-simulated-trading"] == flag and r.url.host == "www.okx.com" for r in received)


def test_okx_per_call_host_cannot_redirect_saved_credentials(monkeypatch):
    monkeypatch.setattr(sdk, "load_config", lambda: sdk.OKXConfig(api_key="offline"))
    cfg = sdk.build_config({"profile": "paper"}, {"host": "https://example.org"})
    assert cfg.host == sdk.DEFAULT_HOST


@pytest.mark.parametrize("uid", [None, True, 12345, "", "0", " 12345", "１２３４５", "other"])
def test_private_identity_cannot_fall_back_to_parent(monkeypatch, uid):
    client = SimpleNamespace(
        get_account_config=lambda: {"code": "0", "data": [{"mainUid": "100001", "uid": uid}]},
        get_positions=lambda: {"code": "0", "data": []},
        get_account_balance=lambda: {"code": "0", "data": [{"totalEq": "0", "details": []}]},
    )
    monkeypatch.setattr(sdk, "_account_client", lambda _: client)
    for read in (sdk.get_account_snapshot, sdk.get_positions):
        assert read(sdk.OKXConfig())["status"] == "error"


def test_saved_uid_blocks_other_private_account(monkeypatch):
    cfg = sdk.OKXConfig(api_key="offline", api_secret="offline", passphrase="offline", expected_uid="100001")
    monkeypatch.setattr(sdk, "load_config", lambda: cfg)
    with pytest.raises(sdk.OKXConfigError):
        sdk.build_config({}, {"expected_uid": "200002"})
    client = SimpleNamespace(get_account_config=lambda: {"code": "0", "data": [{"uid": "200002"}]})
    monkeypatch.setattr(sdk, "_account_client", lambda _: client)
    monkeypatch.setattr(sdk, "_trade_client", lambda _: pytest.fail("wrong account"))
    assert sdk.get_open_orders(cfg)["status"] == "error"
    assert sdk.cancel_order(cfg, order_id="1", symbol="BTC-USDT")["status"] == "error"
    assert sdk.place_order(cfg, symbol="BTC-USDT", quantity=1, side="buy")["status"] == "error"


def test_sdk_demo_market_size_and_authority_on_wire(monkeypatch):
    import json
    import httpx

    pytest.importorskip("okx")
    cfg = sdk.OKXConfig(api_key="offline", api_secret="offline", passphrase="offline", expected_uid="100001")
    sent = []

    def respond(client, request):
        assert request.headers["x-simulated-trading"] == "1"
        assert request.headers["ok-access-sign"]
        if request.url.path == "/api/v5/account/config":
            rows = [{"uid": "100001", "mainUid": "222222", "acctLv": "1"}]
        else:
            assert request.url.path == "/api/v5/trade/order"
            sent.append(json.loads(request.content))
            rows = [{"sCode": "0", "ordId": str(len(sent))}]
        return httpx.Response(200, json={"code": "0", "data": rows}, request=request)

    monkeypatch.setattr(httpx.Client, "_send_single_request", respond)
    for side in ("buy", "sell"):
        for sizing, unit in [({"quantity": 0.002}, "base_ccy"), ({"notional": 25}, "quote_ccy")]:
            result = sdk.place_order(cfg, symbol="BTC-USDT", side=side, **sizing)
            assert result["status"] == "ok", result
            assert sent[-1]["tgtCcy"] == unit
            assert sent[-1]["sz"] == str(next(iter(sizing.values())))
    limit = dict(symbol="BTC-USDT", side="buy", quantity=1, order_type="limit", limit_price=10)
    assert "time_in_force" in sdk.place_order(cfg, **limit)["error"]
    assert len(sent) == 4
    for tif, kind in (("gtc", "limit"), ("ioc", "ioc"), ("fok", "fok")):
        assert sdk.place_order(cfg, time_in_force=tif, **limit)["status"] == "ok"
        assert sent[-1]["ordType"] == kind
        assert sent[-1]["px"] == "10" and sent[-1]["sz"] == "1"
        assert not sent[-1].get("tgtCcy")
    assert len(sent) == 7


@pytest.mark.parametrize("rows", [
    [{"sCode": "0"}], [{"sCode": "0", "ordId": "different"}],
    [{"sCode": "0", "ordId": "1"}] * 2,
])
def test_cancel_requires_exact_single_receipt(rows):
    result = sdk._order_result(sdk.OKXConfig(), {"code": "0", "data": rows},
                               symbol="BTC-USDT", requested_order_id="1")
    assert result["status"] == "error"


@pytest.mark.parametrize("second", ["ok", "repeat", "failed"])
def test_okx_read_follows_order_cursor_without_partial_success(monkeypatch, second):
    monkeypatch.setattr(sdk, "_account_client", lambda _: SimpleNamespace(
        get_account_config=lambda: {"code": "0", "data": [{"uid": "100001"}]}))
    page = [{"instId": "BTC-USDT", "ordId": str(i)} for i in range(101, 1, -1)]
    calls = []

    def orders(**filters):
        calls.append(filters)
        if not filters:
            return {"code": "0", "data": page}
        if second == "failed":
            return {"code": "50011", "data": []}
        return {"code": "0", "data": [page[-1] if second == "repeat" else {"instId": "BTC-USDT", "ordId": "1"}]}

    monkeypatch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(get_order_list=orders))
    result = sdk.get_open_orders(sdk.OKXConfig())
    assert calls == [{}, {"after": "2"}]
    assert result["status"] == ("ok" if second == "ok" else "error")
    assert len(result["open_orders"]) == (101 if second == "ok" else 0)


def test_okx_cancel_receipt_is_not_final(monkeypatch):
    cfg = sdk.OKXConfig(api_key="offline", api_secret="offline", passphrase="offline", expected_uid="100001")
    monkeypatch.setattr(sdk, "_account_client", lambda _: SimpleNamespace(
        get_account_config=lambda: {"code": "0", "data": [{"uid": "100001"}]}))
    row = {"ordId": "1", "sCode": "0"}
    monkeypatch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(
        cancel_order=lambda **kwargs: {"code": "0", "data": [row]}))
    result = sdk.cancel_order(cfg, order_id="1", symbol="BTC-USDT")
    assert result["cancel_state"] == "requested" and result["cancellation_confirmed"] is False
    row["ordId"] = "2"
    assert sdk.cancel_order(cfg, order_id="1", symbol="BTC-USDT")["cancel_state"] == "unknown"


@pytest.mark.parametrize("venue", ["okx", "binance"])
@pytest.mark.parametrize("suffix,environment", [("paper-sdk", "paper"), ("live-sdk-readonly", "live")])
def test_public_spot_lookup_is_exact_keyless_and_venue_bound(monkeypatch, venue, suffix, environment):
    import json
    from contextlib import nullcontext
    from src.tools import symbol_search_tool as search
    from src.trading import profiles, service
    from src.trading.evidence import public_listing

    pid = f"{venue}-{suffix}"
    calls = []
    active = True

    def reject(*args, **kwargs):
        pytest.fail("Unexpected saved configuration, account access or fallback")

    def directory(cfg):
        assert cfg.environment == environment
        assert not cfg.api_key and not cfg.api_secret and not cfg.passphrase
        assert cfg.flag == ("1" if environment == "paper" else "0")
        calls.append(cfg.flag)

        def instruments(*, instType, instId):
            assert (instType, instId) == ("SPOT", "BTC-USDT")
            return dict(code="0", data=[dict(instType=instType, instId=instId, baseCcy="BTC", quoteCcy="USDT",
                                             state="live" if active else "suspend")])

        return nullcontext(SimpleNamespace(get_instruments=instruments))

    def markets(cfg):
        assert cfg.environment == environment and not cfg.api_key and not cfg.api_secret
        calls.append(cfg.profile)
        row = dict(symbol="BTC/USDT", id="BTCUSDT", spot=True, active=active)
        def load_markets(*, params):
            assert params == {"symbol": "BTCUSDT"}
            client.markets = {"BTC/USDT": row}

        client = SimpleNamespace(load_markets=load_markets, options={})
        return client

    monkeypatch.setattr(sdk, "load_config", reject)
    monkeypatch.setattr(binance, "load_config", reject)
    monkeypatch.setattr(service, "_sdk_config", reject)
    monkeypatch.setattr(sdk, "_directory_client", directory)
    monkeypatch.setattr(binance, "_exchange", markets)
    monkeypatch.setattr(search, "_search_public_exchanges", reject)
    monkeypatch.setattr(search, "_search_yahoo", reject)
    monkeypatch.setattr(search, "_search_eastmoney", reject)
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: pid)
    for bad in ["BTC", "BTC/USDT", "BTC-USDT-SWAP", "BTC-USDT?"]:
        with pytest.raises(ValueError):
            public_listing(pid, bad)
    with pytest.raises(ValueError):
        public_listing(f"{venue}-live-trade", "BTC-USDT")
    with pytest.raises(ValueError):
        service.search_instruments("BTC-USDT", pid, public_only=True, host="unused")
    assert not calls
    row, = public_listing(pid, "btc-usdt")["instruments"]
    assert row["active"] and row["exchange"] == venue.upper()
    tool = search.SymbolSearchTool()
    candidate, = json.loads(tool.execute(query="BTC/USDT"))["data"]["candidates"]
    assert candidate == {**row, "source": venue, "profile_id": pid}
    active = False
    assert json.loads(tool.execute(query="BTC-USDT"))["data"]["candidates"] == []
    assert len(calls) == 3


@pytest.mark.parametrize("change", [
    {"instId": "ETH-USDT"}, {"instType": "SWAP"}, {"quoteCcy": "USD"}, {"baseCcy": "ETH"},
    {"state": None}, {"state": "unknown"}, {"duplicate": True},
])
def test_okx_refuses_inconsistent_public_listing(monkeypatch, change):
    from contextlib import nullcontext
    from src.trading.evidence import public_listing

    row = {**dict(instType="SPOT", instId="BTC-USDT", baseCcy="BTC", quoteCcy="USDT", state="live"), **change}
    client = SimpleNamespace(get_instruments=lambda **kw: {"code": "0", "data": [row] * (2 if "duplicate" in row else 1)})
    monkeypatch.setattr(sdk, "_directory_client", lambda cfg: nullcontext(client))
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing("okx-paper-sdk", "BTC-USDT")


def _fill(bill):
    return dict(instId="BTC-USDT", instType="SPOT", ordId="10001", tradeId=str(bill + 900),
                billId=str(bill), fillPx="99000", fillSz="0.001", fee="-0.000001", feeCcy="BTC",
                side="buy", ts="1740000000999", fillTime=str(1740000000500 - bill))


def test_okx_paged_sdk_read_through_agent_and_cli(monkeypatch, capsys, tmp_path):
    import json
    import httpx
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    pytest.importorskip("okx")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sdk, "load_config", lambda: sdk.OKXConfig(
        api_key="offline", api_secret="offline", passphrase="offline", expected_uid="100001"))
    cursors = []

    def respond(client, request):
        assert request.method == "GET" and request.headers["x-simulated-trading"] == "1"
        assert request.headers["ok-access-key"] == "offline"
        if request.url.path == "/api/v5/account/config":
            rows = [{"uid": "100001"}]
        elif request.url.path == "/api/v5/trade/orders-pending":
            rows = []
        else:
            assert request.url.path == "/api/v5/trade/fills"
            cursor = request.url.params.get("after")
            cursors.append(cursor)
            rows = [_fill(1)] if cursor else [_fill(i) for i in range(101, 1, -1)]
        return httpx.Response(200, json={"code": "0", "data": rows}, request=request)

    monkeypatch.setattr(httpx.Client, "_send_single_request", respond)
    profile = "okx-paper-sdk"
    data = json.loads(TradingOrdersTool().execute(connection=profile, include_executions=True))
    assert data["status"] == "ok", data.get("error")
    assert data["execution_scope"] == "okx_recent_fills" and data["execution_window_days"] == 3
    # Both broker pages belong to one observation. Agent pages must never
    # refetch a changing three-day window or skip a fill at a page boundary.
    fills = []
    observed = data["page"]["observed_at"]
    while True:
        page = data["page"]
        assert page["observed_at"] == observed and page["totals"]["executions"] == 101
        assert page["offsets"]["executions"] == len(fills)
        fills.extend(data["executions"])
        if not page["more"]:
            assert "next_page_cursor" not in data
            break
        assert data["executions"] and len(fills) < 101
        data = json.loads(TradingOrdersTool().execute(
            connection=profile, include_executions=True, page_cursor=data["next_page_cursor"],
        ))
        assert data["status"] == "ok"
    assert [fill["bill_id"] for fill in fills] == [str(i) for i in range(1, 102)]
    assert len(fills) == 101 and cursors == [None, "2"]
    assert fills[0]["bill_id"] == "1" and fills[0]["time"] == _fill(1)["fillTime"]
    assert fills[0]["fee_currency"] == "BTC" and fills[0]["fee"] == "-0.000001"
    assert fills[0]["record_time"] == _fill(1)["ts"]
    assert cmd_connector_orders(profile, include_executions=True) == 0
    out = capsys.readouterr().out
    assert "last three days" in out and "fee_currency=BTC" in out
    assert cursors == [None, "2"] * 2


@pytest.mark.parametrize("issue", ["duplicate", "timeout", "error", "fee", "time", "qty", "side", "price", "oversize"])
def test_no_partial_okx_history_on_bad_second_page(monkeypatch, issue):
    def page(**params):
        if not params:
            return {"code": "0", "data": [_fill(i) for i in range(101, 1, -1)]}
        if issue == "timeout":
            raise TimeoutError("private detail")
        if issue == "error":
            return {"code": "50011", "data": []}
        if issue == "oversize":
            return {"code": "0", "data": [_fill(i) for i in range(102, 203)]}
        changes = {"duplicate": {"billId": "55"}, "fee": {"feeCcy": ""}, "time": {"fillTime": None},
                   "qty": {"fillSz": "0"}, "side": {"side": "unknown"}, "price": {"fillPx": "NaN"}}
        return {"code": "0", "data": [{**_fill(1), **changes[issue]}]}

    monkeypatch.setattr(sdk, "_account_client", lambda _: SimpleNamespace(
        get_account_config=lambda: {"code": "0", "data": [{"uid": "100001"}]}))
    monkeypatch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(
        get_order_list=lambda: {"code": "0", "data": []}, get_fills=page))
    data = sdk.get_open_orders(sdk.OKXConfig(), include_executions=True)
    assert data["status"] == "error" and data["executions"] == []
    assert "private detail" not in data["error"]


@pytest.mark.parametrize("venue", ["binance", "okx"])
@pytest.mark.parametrize("token,local_open,shift", [
    ("1m", "2026-12-01T00:01", 1),
    ("5m", "2026-12-01T00:05", 60000),
    ("15m", "2026-12-01T00:15", 300000),
    ("30m", "2026-12-01T00:30", 900000),
    ("1H", "2026-12-01T01:00", 1800000),
    ("4h", "2026-12-01T04:00", 3600000),
    ("1D", "2026-12-01T00:00", 28800000),
    ("1W", "2026-12-07T00:00", 86400000),
    ("1M", "2026-12-01T00:00", 86400000),
])
def test_spot_history_checks_every_open_in_venue_time(monkeypatch, venue, token, local_open, shift):
    zone = timezone(timedelta(hours=8 if venue == "okx" else 0))
    stamp = int(datetime.fromisoformat(local_open).replace(tzinfo=zone).timestamp()) * 1000
    rows = [[stamp, 10, 11, 9, 10, 2]]
    if venue == "okx":
        module, cfg = sdk, sdk.OKXConfig()
        client = SimpleNamespace(get_candlesticks=lambda **_: {"code": "0", "data": rows})
        monkeypatch.setattr(module, "_market_client", lambda _: client)
    else:
        module, cfg = binance, binance.BinanceConfig()
        client = SimpleNamespace(fetch_ohlcv=lambda *a, **kw: rows)
        monkeypatch.setattr(module, "_public_exchange", lambda _, pair: client)

    def read():
        return module.get_historical_bars("BTC-USDT", config=cfg, period=token)

    assert read()["status"] == "ok"
    rows.append([stamp + shift, 10, 11, 9, 10, 2])
    rejected = read()
    assert rejected["status"] == "error" and rejected["bars"] == []


@pytest.mark.parametrize("stamp", [None, True, "bad", 1800000000000.5, 1800000000001,
                                   1799913600000, 1799913599999, 1800000000, "１８０００００００００００"])
def test_spot_ticker_clock_rejects_invalid_observations(monkeypatch, stamp):
    import time
    monkeypatch.setattr(time, "time_ns", lambda: 1800000000000000000)
    item = {"instId": "BTC-USDT", "symbol": "BTC/USDT", "last": "100"}
    okx = SimpleNamespace(get_ticker=lambda **_: {"code": "0", "data": [item]})
    monkeypatch.setattr(sdk, "_market_client", lambda _: okx)
    monkeypatch.setattr(binance, "_public_exchange", lambda _, pair: SimpleNamespace(fetch_ticker=lambda _: item))
    for module, cfg, field in ((binance, binance.BinanceConfig(), "timestamp"), (sdk, sdk.OKXConfig(), "ts")):
        item[field] = stamp
        result = module.get_quote("BTC-USDT", config=cfg)
        assert result["status"] == "error" and not result["quote"]
        for valid in (1800000000000, "1799913600001"):
            item[field] = valid
            assert module.get_quote("BTC-USDT", config=cfg)["quote"]["time"] == str(valid)


@pytest.mark.parametrize("age_ms", [0, 300000, 300001, 86399999])
def test_spot_ticker_clock_live_window_is_independent(monkeypatch, age_ms):
    import time
    from src.live import sdk_order_gate as gate

    now = 1800000000000
    monkeypatch.setattr(time, "time_ns", lambda: now * 1_000_000)
    monkeypatch.setattr(gate, "_quote_now", lambda: datetime.fromtimestamp(now / 1000, timezone.utc))
    item = {"instId": "BTC-USDT", "symbol": "BTC/USDT", "last": "100",
            "timestamp": now - age_ms, "ts": str(now - age_ms)}
    okx = SimpleNamespace(get_ticker=lambda **_: {"code": "0", "data": [item]})
    monkeypatch.setattr(sdk, "_market_client", lambda _: okx)
    monkeypatch.setattr(binance, "_public_exchange", lambda _, pair: SimpleNamespace(fetch_ticker=lambda _: item))
    for module, cfg, symbol in ((binance, binance.BinanceConfig(profile="live"), "BTC/USDT"),
                                (sdk, sdk.OKXConfig(profile="live"), "BTC-USDT")):
        assert module.get_quote(symbol, config=cfg)["status"] == "ok"
        times = []
        value = gate._connector_quote_price(module, cfg, symbol, buy=True, quote_times=times)
        assert value == (100 if age_ms <= 300000 else None)
        assert len(times) == int(age_ms <= 300000)


def test_spot_quote_rejects_contradictions_without_requiring_optional_fields(monkeypatch):
    import time
    from src.trading.connectors.upbit import sdk as upbit

    stamp = time.time_ns() // 1_000_000
    ticker = dict(instId="BTC-USDT", symbol="BTC/USDT", market="KRW-BTC", last="10",
                  trade_price=10, ts=str(stamp), timestamp=stamp, trade_timestamp=stamp)
    client = SimpleNamespace(get_ticker=lambda **_: {"code": "0", "data": [ticker]},
                             fetch_ticker=lambda _: ticker)
    monkeypatch.setattr(sdk, "_market_client", lambda _: client)
    monkeypatch.setattr(binance, "_public_exchange", lambda *_: client)
    monkeypatch.setattr(upbit, "_request", lambda *a, **kw: [ticker])
    for module, config, symbol, damage in (
        (sdk, sdk.OKXConfig(), "BTC-USDT", dict(bidPx="10.00000000000000001", askPx="10")),
        (binance, binance.BinanceConfig(), "BTC-USDT", dict(baseVolume="-1e-400")),
        (upbit, upbit.UpbitConfig(), "KRW-BTC", dict(low_price="10.00000000000000001")),
    ):
        assert module.get_quote(symbol, config=config)["status"] == "ok"
        ticker.update(damage)
        result = module.get_quote(symbol, config=config)
        assert result["status"] == "error" and not result["quote"]
        for key in damage:
            del ticker[key]


@pytest.mark.parametrize("tail", [[], ["1"], ["123", "1"], ["123", "123", "0"], ["123", "123", "1"]])
def test_okx_history_does_not_infer_confirmation_from_volume(monkeypatch, tail):
    row = ["1728057600000", "10", "11", "9", "10", "1", *tail]
    client = SimpleNamespace(get_candlesticks=lambda **_: {"code": "0", "data": [row]})
    monkeypatch.setattr(sdk, "_market_client", lambda _: client)
    bar, = sdk.get_historical_bars("BTC-USDT", config=sdk.OKXConfig())["bars"]
    assert bar["confirm"] == (tail[2] if len(tail) == 3 else None)
    assert bar["volume_ccy"] == ("123" if len(tail) == 3 else None)
    assert bar["volume"] == "1"


@pytest.mark.parametrize("tail", [["2", "3", True], ["2", "3", "2"], ["2", "3", "0", "1"],
                                  ["-1e-400", "3", "1"], ["2", "nan", "1"]])
def test_okx_history_rejects_invalid_full_candles(monkeypatch, tail):
    row = ["1728057600000", "10", "11", "9", "10", "1", *tail]
    client = SimpleNamespace(get_candlesticks=lambda **_: {"code": "0", "data": [row]})
    monkeypatch.setattr(sdk, "_market_client", lambda _: client)
    result = sdk.get_historical_bars("BTC-USDT", config=sdk.OKXConfig())
    assert result["status"] == "error" and result["bars"] == []
