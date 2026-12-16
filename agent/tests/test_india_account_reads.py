"""Exercise the private read adapters without making external requests."""

import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

from src.trading import service
from src.trading.connectors.shoonya import sdk as sh
from src.trading.connectors.zerodha import sdk as kite


@pytest.mark.parametrize("bad", [None, {}, {"stat": "Not_Ok"}, [None], [{}]])
def test_invalid_books_never_mean_flat(monkeypatch, bad):
    for sdk, cfg, client in (
        (sh, sh.ShoonyaConfig(), SimpleNamespace(get_limits=lambda: bad, get_positions=lambda: bad,
                                                get_order_book=lambda: bad)),
        (kite, kite.ZerodhaConfig(), SimpleNamespace(margins=lambda: bad, positions=lambda: bad,
                                                    orders=lambda: bad)),
    ):
        monkeypatch.setattr(sdk, "_login", lambda _, api=client: api)
        for read in (sdk.get_account_snapshot, sdk.get_positions, sdk.get_open_orders):
            assert read(cfg)["status"] == "error"


@pytest.mark.parametrize("qty", ["nan", "inf", "1.5", True, None])
def test_reject_unreadable_quantities(monkeypatch, qty):
    monkeypatch.setattr(kite, "_login", lambda _: SimpleNamespace(
        positions=lambda: {"net": [{"tradingsymbol": "X", "quantity": qty}]}))
    monkeypatch.setattr(sh, "_login", lambda _: SimpleNamespace(
        get_positions=lambda: [{"tsym": "X", "netqty": qty}]))
    assert kite.get_positions(kite.ZerodhaConfig())["status"] == "error"
    assert sh.get_positions(sh.ShoonyaConfig())["status"] == "error"


def _json_response(data, status=200):
    response = requests.Response()
    response.status_code = status
    response.headers["Content-Type"] = "application/json"
    response._content = json.dumps(data).encode()
    return response


def test_noren_account_and_credential_boundaries(tmp_path, monkeypatch):
    pytest.importorskip("NorenRestApiPy.NorenApi")
    pytest.importorskip("pyotp")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sh, "_api_cache", {})
    replies = {
        "QuickAuth": {"stat": "Ok", "uid": "demo", "susertoken": "example"},
        "Limits": {"stat": "Ok", "cash": "150"},
        "PositionBook": [{"tsym": "XYZ", "netqty": "2", "actid": "demo"}],
        "OrderBook": [{"norenordno": "1", "tsym": "XYZ", "qty": "2", "trantype": "B", "status": "TRIGGER PENDING"}],
        "GetQuotes": {"stat": "Ok", "exch": "NSE", "token": "123", "lp": "12.5"},
        "EODChartData": [{"time": "2026-11-23", "o": "10", "c": "11", "l": "9", "h": "12", "v": "1"}],
    }
    calls = []

    def replay(self, request, **kwargs):
        assert request.method == "POST" and request.url.startswith(sh.SHOONYA_API_URL + "/")
        route = request.url.split("/")[-1]
        calls.append(route)
        return _json_response(replies[route])

    monkeypatch.setattr(requests.Session, "send", replay)
    args = dict(user_id="demo", password="fixture", vendor_code="demo", api_secret="fixture",
                totp_secret="A" * 32)
    for profile in ("shoonya-paper-sdk", "shoonya-paper-trade", "shoonya-live-sdk-readonly"):
        assert service.get_account(profile, **args)["account"]["cash"] == "150"
        assert service.get_positions(profile, **args)["positions"][0]["quantity"] == 2
        before = calls.copy()
        result = service.get_open_orders(profile, **args)
        if profile.endswith("-paper-trade"):
            assert calls == before and result["paper_guard"] == "simulated_locally"
        else:
            assert result["open_orders"][0]["side"] == "buy"
        assert service.get_quote("123", profile, **args)["quote"]["ltp"] == 12.5
        assert service.get_history("XYZ", profile, **args)["bars"][0]["close"] == 11
    assert calls.count("QuickAuth") == 2
    args["password"] = "changed"
    replies["PositionBook"] = []
    assert service.get_positions(profile, **args)["positions"] == []
    assert calls.count("QuickAuth") == 3
    replies["PositionBook"] = {"stat": "Not_Ok", "emsg": "sensitive"}
    result = service.get_positions(profile, **args)
    assert result["status"] == "error" and "sensitive" not in str(result)
    replies["PositionBook"] = [{"tsym": "XYZ", "actid": "other", "netqty": "1"}]
    assert service.get_positions(profile, **args)["status"] == "error"
    assert calls.count("QuickAuth") == 4
    replies["QuickAuth"]["uid"] = "other"
    with pytest.raises(sh.ShoonyaConfigError, match="login failed"):
        service.get_positions(profile, **args)


def test_kite_sdk_read_paths(tmp_path, monkeypatch):
    pytest.importorskip("kiteconnect")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(kite, "_INSTRUMENT_CACHE", {})
    replies = {
        "/user/margins": {"equity": {"net": 40, "available": {"cash": 35}}},
        "/portfolio/positions": {"net": [{"tradingsymbol": "XYZ", "quantity": -2}]},
        "/orders": [{"tradingsymbol": "XYZ", "order_id": "2", "transaction_type": "SELL",
                     "quantity": 2, "status": "TRIGGER PENDING"}],
        "/quote": {"NSE:XYZ": {"last_price": 11, "ohlc": {"open": 10, "close": 10, "high": 12, "low": 9},
                               "volume": 45}},
        "/instruments/historical/123/day": {"candles": [["2026-11-23T00:00:00+0530", 10, 12, 9, 11, 1]]},
    }

    paths = []

    def replay(self, request, **kwargs):
        paths.append(request.url)
        assert request.method == "GET" and request.url.startswith("https://api.kite.trade/")
        path = urlsplit(request.url).path
        if path == "/instruments/NSE":
            response = _json_response(None)
            response.headers["Content-Type"] = "text/csv"
            response._content = b"instrument_token,tradingsymbol,last_price,tick_size,lot_size,strike,expiry\n123,XYZ,10,1,1,0,\n"
            return response
        return _json_response({"status": "success", "data": replies[path]})

    monkeypatch.setattr(requests.Session, "send", replay)
    args = dict(api_key="demo", access_token="fixture")
    for profile in ("zerodha-paper-sdk", "zerodha-paper-trade", "zerodha-live-sdk-readonly"):
        assert service.get_account(profile, **args)["account"]["cash"] == 35
        assert service.get_positions(profile, **args)["positions"][0]["quantity"] == -2
        before = paths.copy()
        result = service.get_open_orders(profile, **args)
        if profile.endswith("-paper-trade"):
            assert paths == before and result["paper_guard"] == "simulated_locally"
        else:
            assert result["open_orders"][0]["side"] == "sell"
        assert service.get_quote("XYZ", profile, **args)["quote"]["ltp"] == 11
        assert service.get_history("XYZ", profile, **args)["bars"][0]["close"] == 11
    replies["/portfolio/positions"] = {"net": []}
    assert service.get_positions(profile, **args)["positions"] == []
    replies["/portfolio/positions"] = {"day": []}
    assert service.get_positions(profile, **args)["status"] == "error"
    replies["/quote"] = {}
    assert service.get_quote("XYZ", profile, **args)["status"] == "error"


@pytest.mark.parametrize("broker", ["zerodha", "shoonya"])
def test_individual_day_trades_across_readers(broker, tmp_path, monkeypatch, capsys):
    """Both SDKs must keep individual fills, even after a cancellation."""
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    noren = broker == "shoonya"
    if noren:
        pytest.importorskip("NorenRestApiPy.NorenApi")
        pytest.importorskip("pyotp")
        monkeypatch.setattr(sh, "_api_cache", {})
        monkeypatch.setattr(sh, "config_path", lambda: tmp_path / "shoonya.json")
        sh.save_config(sh.ShoonyaConfig(user_id="demo", password="fixture", vendor_code="demo",
                                       api_secret="fixture", totp_secret="A" * 32))
        common = dict(stat="Ok", actid="demo", tsym="XYZ", exch="NSE", trantype="B", norenordno="1")
        order = dict(common, qty="8", fillshares="3", status="CANCELED")
        fill = dict(common, flid="11", flqty="1", flprc="22.5", fltm="10:00:00", remarks="private")
        second = dict(fill, flid="12", flqty="2", flprc="23.5")
        order_path, trade_path = "OrderBook", "TradeBook"
    else:
        pytest.importorskip("kiteconnect")
        monkeypatch.setattr(kite, "config_path", lambda: tmp_path / "zerodha.json")
        kite.save_config(kite.ZerodhaConfig(api_key="demo", access_token="fixture"))
        common = dict(order_id="1", exchange="NSE", tradingsymbol="XYZ", transaction_type="BUY")
        order = dict(common, quantity=8, filled_quantity=3, status="CANCELLED")
        fill = dict(common, trade_id="11", quantity=1, average_price=22.5,
                    fill_timestamp="2026-12-15 10:00:00", tag="private")
        second = dict(fill, trade_id="12", quantity=2, average_price=23.5)
        order_path, trade_path = "orders", "trades"
    trades = [fill, second]
    replies = {"QuickAuth": {"stat": "Ok", "uid": "demo", "susertoken": "example"},
               order_path: [order], trade_path: trades}
    seen = []

    def replay(self, request, **kwargs):
        route = urlsplit(request.url).path.split("/")[-1]
        seen.append(route)
        assert request.method == ("POST" if noren else "GET")
        data = replies[route]
        return _json_response(data if noren else {"status": "success", "data": data})

    monkeypatch.setattr(requests.Session, "send", replay)
    local = service.get_open_orders(broker + "-paper-trade", include_executions=True)
    assert local["paper_guard"] == "simulated_locally" and not seen
    for suffix in ("-paper-sdk", "-live-sdk-readonly"):
        profile = broker + suffix
        seen.clear()
        assert len(service.get_open_orders(profile)["open_orders"]) == int(order["status"] == "OPEN")
        assert trade_path not in seen
        raw = TradingOrdersTool().execute(connection=profile, include_executions=True)
        data = json.loads(raw)
        assert [row["trade_id"] for row in data["executions"]] == ["11", "12"]
        assert [row["quantity"] for row in data["executions"]] == [1, 2]
        assert data["execution_scope"] == broker + "_today"
        assert "private" not in raw and "fixture" not in raw
        assert seen[-2:] == [order_path, trade_path]
        assert cmd_connector_orders(profile, include_executions=True) == 0
        output = capsys.readouterr().out
        assert "22.5" in output and "23.5" in output and "today" in output
        order["status"] = "OPEN"

    for broken in ([fill], [second, second], [None], [], [dict(second, **(
        {"actid": "other"} if noren else {"transaction_type": "SELL"})), fill]):
        replies[trade_path] = broken
        failed = service.get_open_orders(profile, include_executions=True)
        assert failed["status"] == "error" and "executions" not in failed
    replies[order_path] = replies[trade_path] = []
    assert service.get_open_orders(profile, include_executions=True)["executions"] == []


@pytest.mark.parametrize("code, flags", [
    (503, {}), (206, {}), (302, {}), (200, {"status": "partial"}),
    (200, {"success": False}), (200, {"error": "private"}),
    (200, {"has_more": True}), (200, {"next_cursor": "private"}),
    (200, {"complete": False}), (200, {"truncated": True}),
])
def test_kite_read_rejects_failed_envelope_before_sdk_unwrap(monkeypatch, code, flags):
    pytest.importorskip("kiteconnect")
    replies = {
        "/user/margins": {"equity": {"net": 40, "available": {"cash": 35}}},
        "/portfolio/positions": {"net": []}, "/orders": [], "/trades": [],
    }
    seen = []

    def replay(self, request, **kwargs):
        path = urlsplit(request.url).path
        seen.append(path)
        bad = path != "/orders"
        payload = {"status": "success", "data": replies[path]}
        return _json_response(payload | (flags if bad else {}), code if bad else 200)

    monkeypatch.setattr(requests.Session, "send", replay)
    profile = "zerodha-live-sdk-readonly"
    args = dict(api_key="demo", access_token="fixture")
    for result in (service.get_account(profile, **args), service.get_positions(profile, **args),
                   service.get_open_orders(profile, include_executions=True, **args)):
        assert result["status"] == "error"
        assert not {"account", "positions", "executions"}.intersection(result)
        assert "private" not in str(result)
    assert seen == list(replies)


@pytest.fixture
def noren_replay(monkeypatch):
    pytest.importorskip("NorenRestApiPy.NorenApi")
    pytest.importorskip("pyotp")
    monkeypatch.setattr(sh, "_api_cache", {})
    cfg = sh.ShoonyaConfig(user_id="demo", password="fixture", vendor_code="demo",
                           api_secret="fixture", totp_secret="A" * 32, profile="live-readonly")
    replies = {
        "QuickAuth": (200, {"stat": "Ok", "uid": "demo", "susertoken": "example"}),
        "Limits": (200, {"stat": "Ok", "cash": "0"}),
        "PositionBook": (200, []), "OrderBook": (200, []), "TradeBook": (200, []),
    }
    seen = []

    def replay(self, request, **kwargs):
        route = request.url.split("/")[-1]
        seen.append((route, kwargs))
        code, data = replies[route]
        return _json_response(data, code)

    monkeypatch.setattr(requests.Session, "send", replay)
    return cfg, replies, seen


@pytest.mark.parametrize("code", [206, 302, 403, 503])
@pytest.mark.parametrize("route", ["QuickAuth", "Limits", "PositionBook", "OrderBook", "TradeBook"])
def test_noren_refuses_http_failure_with_valid_body(noren_replay, route, code):
    cfg, replies, seen = noren_replay
    replies[route] = code, replies[route][1]
    if route == "QuickAuth":
        with pytest.raises(sh.ShoonyaConfigError, match="login failed"):
            sh.get_positions(cfg)
    else:
        if route == "Limits":
            result = sh.get_account_snapshot(cfg)
        elif route == "PositionBook":
            result = sh.get_positions(cfg)
        else:
            result = sh.get_open_orders(cfg, include_executions=True)
        assert result["status"] == "error" and "example" not in str(result)
        assert not {"account", "positions", "open_orders", "executions"}.intersection(result)
    assert seen[-1][0] == route
    assert not sh._api_cache
    replies[route] = 200, replies[route][1]
    assert sh.get_positions(cfg)["positions"] == []
    assert [r for r, _ in seen].count("QuickAuth") == 2


@pytest.mark.parametrize("flags", [{"uid": None}, {"uid": ""}, {"susertoken": " "},
                                   {"susertoken": 1}, {"partial": True}, {"error": "private"}])
def test_noren_authentication_must_confirm_identity(noren_replay, flags):
    cfg, replies, seen = noren_replay
    replies["QuickAuth"][1].update(flags)
    with pytest.raises(sh.ShoonyaConfigError, match="login failed"):
        sh.get_positions(cfg)
    assert not sh._api_cache and len(seen) == 1


@pytest.mark.parametrize("flags", [{"partial": True}, {"complete": False}, {"has_more": True},
                                   {"emsg": "private"}, {"status": "FAILED"}, {"netqty": ""},
                                   {"netavgprc": "nan"}, {"daybuyqty": "1.5"}, {"lp": "inf"}])
def test_noren_bad_second_position_never_drops_to_zero(noren_replay, flags):
    cfg, replies, _ = noren_replay
    replies["PositionBook"] = 200, [{"tsym": "XYZ", "netqty": "1"}, {"tsym": "ABC", "netqty": "-2", **flags}]
    result = sh.get_positions(cfg)
    assert result["status"] == "error" and "positions" not in result and "private" not in str(result)
    assert not sh._api_cache


def test_noren_sessions_keep_host_credentials_and_timeouts_separate(monkeypatch, noren_replay):
    from dataclasses import replace
    import NorenRestApiPy.NorenApi as sdk

    cfg, _, _ = noren_replay
    other = replace(cfg, user_id="second", timeout=4)
    original = sdk.requests
    calls = []

    def replay(self, request, **kwargs):
        assert request.url.startswith(sh.SHOONYA_API_URL + "/")
        body, _, token = request.body.partition("&jKey=")
        user = json.loads(body.removeprefix("jData="))["uid"]
        calls.append((user, kwargs["timeout"], kwargs["allow_redirects"]))
        if request.url.endswith("QuickAuth"):
            return _json_response({"stat": "Ok", "uid": user, "susertoken": "session-" + user})
        assert token == "session-" + user
        return _json_response([{"actid": user, "tsym": user, "netqty": "0"}])

    monkeypatch.setattr(requests.Session, "send", replay)
    for account in (cfg, other, cfg):
        assert sh.get_positions(account)["positions"][0]["symbol"] == account.user_id
    assert sdk.requests is original
    assert calls == [("demo", 15, False)] * 2 + [("second", 4, False)] * 2 + [("demo", 15, False)]


@pytest.mark.parametrize("interval", ["1D", "5m"])
def test_noren_loader_resolves_real_request_fields(monkeypatch, noren_replay, interval):
    from backtest.loaders import india_broker_loader as loader
    from src.trading.connectors.shoonya import directory
    from tests.test_shoonya_directory import HEADER, NSE, BSE

    cfg, _, _ = noren_replay
    monkeypatch.setattr(loader, "_resolve_broker", lambda: ("shoonya", sh))
    monkeypatch.setattr(sh, "load_config", lambda: cfg)
    downloads, queries = [], []

    def download(venue):
        downloads.append(venue)
        return HEADER + (NSE if venue == "NSE" else BSE)

    def replay(self, request, **kwargs):
        if request.url.endswith("QuickAuth"):
            return _json_response({"stat": "Ok", "uid": "demo", "susertoken": "example"})
        query = json.loads(request.body.split("&jKey=")[0].removeprefix("jData="))
        queries.append(query)
        return _json_response([{"time": "01-04-2024 09:15:00", "into": "10", "inth": "12",
                                "intl": "9", "intc": "11", "intv": "50"}])

    monkeypatch.setattr(directory, "_download", download)
    monkeypatch.setattr(requests.Session, "send", replay)
    result = loader.DataLoader().fetch(["RELIANCE.NS", "UNKNOWN.NS", "500325.BO"],
                                       "2024-04-01", "2024-04-02", interval=interval)
    assert set(result) == {"RELIANCE.NS", "500325.BO"}
    assert all(df.close.tolist() == [11] for df in result.values())
    assert sorted(downloads) == ["BSE", "NSE"]
    if interval == "1D":
        assert [q["sym"] for q in queries] == ["NSE:RELIANCE-EQ", "BSE:RELIANCE"]
    else:
        assert [(q["exch"], q["token"]) for q in queries] == [("NSE", "2885"), ("BSE", "500325")]
    for query in queries:
        assert float(query.get("st", query.get("from"))) == 1711909800
        assert float(query.get("et", query.get("to"))) == 1712082599


def test_noren_daily_json_rows_and_reverse_intraday_bars(noren_replay):
    cfg, replies, _ = noren_replay
    fields = dict(into="10", inth="11", intl="9", intc="10", intv="100.00")
    daily = [json.dumps(dict(fields, time=f"0{n}-APR-2024", ssboe=str(1711929600 + (n-1)*86400)))
             for n in (3, 2, 1)]
    replies["EODChartData"] = 200, daily
    result = sh.get_historical_bars("XYZ-EQ", config=cfg, period="1d", limit=2)
    assert [bar["time"] for bar in result["bars"]] == [1712016000, 1712102400]
    gap = dict(stat="Ok", time="01-04-2024 09:25:00", into="0", inth="0", intl="0", intc="0",
               intv="0", v="2500")
    intraday = [gap, dict(fields, time="01/04/2024 09:20:00", v="2500"),
                dict(fields, time="01-04-2024 09:15:00", v="2400")]
    replies["TPSeries"] = 200, intraday
    result = sh.get_historical_bars("123", config=cfg, period="5m", limit=1)
    assert result["bars"] == [dict(time=1711943400, open=10, high=11, low=9, close=10, volume=100)]
    for bad in (dict(gap, intv="1"), dict(gap, intc="10"), intraday[1], dict(intraday[1], intv=None)):
        replies["TPSeries"] = 200, [bad, intraday[1]]
        assert sh.get_historical_bars("123", config=cfg, period="5m")["status"] == "error"


@pytest.mark.parametrize("bad", [{"qty": "-1"}, {"fillshares": "3"}, {"fillshares": "-1"},
                                {"status": "COMPLETE"}, {"prc": "nan"}, {"norenordno": " "}])
def test_noren_invalid_open_orders(noren_replay, bad):
    cfg, replies, _ = noren_replay
    order = dict(norenordno="1", tsym="XYZ", trantype="B", status="OPEN", qty="2")
    replies["OrderBook"] = 200, [order]
    assert sh.get_open_orders(cfg)["open_orders"][0]["filled_qty"] is None
    assert sh.get_open_orders(cfg, include_executions=True)["status"] == "error"
    order["fillshares"] = "0"
    assert sh.get_open_orders(cfg, include_executions=True)["executions"] == []
    order.update(bad)
    assert sh.get_open_orders(cfg)["status"] == "error"
