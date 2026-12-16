"""Alpaca USD pair reads share no authentication or execution rights."""

from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from src.trading import service
from src.trading.connectors.alpaca import sdk


@pytest.fixture
def market(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: False)
    today = datetime.now(timezone.utc).date()
    quote = {"bp": 10, "ap": 11, "bs": 1, "as": 2, "t": today.isoformat() + "T00:00:00.000000001Z"}
    rows = [dict(o=10, h=11, l=8, c=9, v=0, t=(today - timedelta(days=i)).isoformat() + "T00:00:00Z")
            for i in range(3)]
    calls = []

    def send(self, request):
        assert request.method == "GET" and request.url.host == "data.alpaca.markets"
        assert not any(k.startswith(("apca-", "authorization", "cookie")) for k in request.headers)
        assert request.url.params["symbols"] == "BTC/USD"
        calls.append(request.url.path)
        if request.url.path == "/v1beta3/crypto/us/latest/quotes":
            return httpx.Response(200, json={"quotes": {"BTC/USD": quote}})
        assert request.url.path == "/v1beta3/crypto/us/bars"
        assert request.url.params["start"] == (today - timedelta(days=2)).isoformat()
        return httpx.Response(200, json={"bars": {"BTC/USD": rows}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    return quote, rows, calls


@pytest.mark.parametrize("profile", ["alpaca-paper-sdk", "alpaca-live-sdk-readonly"])
def test_public_pair_cli_agent_and_service(market, profile, capsys):
    from cli.commands.connectors import cmd_connector_history, cmd_connector_quote
    from src.tools.trading_connector_tool import TradingHistoryTool, TradingQuoteTool

    creds = {"api_key": "fixture-key", "secret_key": "fixture-secret"}
    quote = service.get_quote("btc/usd", profile, **creds)
    history = service.get_history("BTC/USD", profile, limit=3, **creds)
    assert quote["quote"]["bid"] == 10 and "last" not in quote["quote"]
    assert history["bars"][0]["time"] < history["bars"][-1]["time"]
    assert json.loads(TradingQuoteTool().execute(connection=profile, symbol="BTC/USD")) == quote
    assert json.loads(TradingHistoryTool().execute(connection=profile, symbol="BTC/USD", limit=3)) == history
    assert cmd_connector_quote("BTC/USD", profile) == 0
    assert cmd_connector_history("BTC/USD", profile, limit=3) == 0
    out = capsys.readouterr().out
    assert "BTC/USD" in out and "fixture-" not in out
    assert f"Alpaca US crypto · {market[0]['t']}" in out
    assert len(market[2]) == 6


@pytest.mark.parametrize("change", [{"bp": "11.00000000000000001"}, {"bp": True}, {"ap": 9}, {"as": 0}, {"bs": "NaN"},
                                    {"t": "bad"}, {"t": "2099-01-01T00:00:00Z"}])
def test_unusable_public_quote(market, change):
    market[0].update(change)
    with pytest.raises(RuntimeError, match="Invalid Alpaca"):
        sdk.get_quote("BTC/USD")


@pytest.mark.parametrize("change", [{"v": "-1e-400"}, {"c": "11.00000000000000001"}, {"v": -1}, {"v": True}, {"h": 8}, {"t": None}, {"c": "NaN"}])
def test_unusable_public_bars(market, change):
    market[1][1].update(change)
    with pytest.raises(RuntimeError, match="Invalid Alpaca"):
        sdk.get_historical_bars("BTC/USD", limit=3)


def test_no_fallback_to_stock_or_tap(market, monkeypatch):
    for bad in ("BTC/USDT", "BTC/USD,ETH/USD", "BTC/USD?x=y"):
        with pytest.raises(ValueError):
            sdk.get_quote(bad)
    for period, limit in (("1s", 3), ("5M", 3), ("1d", True), ("1D", 1001)):
        with pytest.raises(ValueError):
            sdk.get_historical_bars("BTC/USD", period=period, limit=limit)
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    with pytest.raises(sdk.AlpacaConfigError, match="TAP"):
        sdk.get_quote("BTC/USD")
    with pytest.raises(sdk.AlpacaConfigError, match="TAP"):
        sdk.get_historical_bars("BTC/USD")
    assert not market[2]


@pytest.mark.parametrize("scope", ["paper", "live"])
def test_alpaca_crypto_read_never_enables_orders(market, monkeypatch, scope):
    def unexpected(*args, **kwargs):
        pytest.fail("A crypto order reached a broker client")

    monkeypatch.setattr(sdk, "_trading_client", unexpected)
    monkeypatch.setattr(sdk, "get_account_snapshot", unexpected)
    request = {"symbol": "BTC/USD", "side": "buy", "quantity": 1}
    assert "read-only" in sdk.place_order(sdk.AlpacaConfig(profile=scope), **request)["error"]
    result = service.place_order(profile_id=f"alpaca-{scope}-trade", **request)
    assert result["status"] == ("blocked" if scope == "live" else "error")
    assert "read-only" in str(result)
    assert not market[2]


@pytest.mark.parametrize("ahead", [7100, 48640])
def test_small_clock_lead_requires_a_fresh_quote(market, monkeypatch, ahead):
    from src.trading.connectors.alpaca import crypto

    first = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    current = [first]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0]

    def wait(seconds):
        assert 0 < seconds < 0.1
        current[0] += timedelta(seconds=seconds)
        market[0].update(bp=9)

    monkeypatch.setattr(crypto, "datetime", Clock)
    monkeypatch.setattr(crypto, "sleep", wait, raising=False)
    market[0]["t"] = (first + timedelta(microseconds=ahead)).isoformat().replace("+00:00", "Z")
    result = sdk.get_quote("BTC/USD")
    assert result["quote"]["bid"] == 9
    assert datetime.fromisoformat(result["quote"]["time"]) <= current[0]
    assert len(market[2]) == 2


@pytest.mark.parametrize("lead,reads", [(0.05, 2), (5, 1), (-86401, 1)])
def test_persistent_clock_difference_or_stale_quote_fails(market, monkeypatch, lead, reads):
    from src.trading.connectors.alpaca import crypto

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 15, 12, tzinfo=timezone.utc)

    monkeypatch.setattr(crypto, "datetime", Clock)
    monkeypatch.setattr(crypto, "sleep", lambda _: None, raising=False)
    market[0]["t"] = (Clock.now() + timedelta(seconds=lead)).isoformat().replace("+00:00", "Z")
    with pytest.raises(RuntimeError, match="clock|stale"):
        sdk.get_quote("BTC/USD")
    assert len(market[2]) == reads


def test_submicrosecond_future_quote_cannot_pass_via_truncation(market, monkeypatch):
    from src.trading.connectors.alpaca import crypto

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 15, 12, tzinfo=timezone.utc)

    monkeypatch.setattr(crypto, "datetime", Clock)
    market[0]["t"] = "2026-12-15T12:00:00.000000001Z"
    with pytest.raises(RuntimeError, match="clock"):
        sdk.get_quote("BTC/USD")
    assert len(market[2]) == 2


def test_future_quote_has_actionable_cli_and_agent_errors(market, capsys):
    from cli.commands.connectors import cmd_connector_quote
    from src.tools.trading_connector_tool import TradingQuoteTool

    market[0]["t"] = "2099-01-01T00:00:00Z"
    profile = "alpaca-paper-sdk"
    assert cmd_connector_quote("BTC/USD", profile) != 0
    assert "clock" in capsys.readouterr().out
    report = json.loads(TradingQuoteTool().execute(connection=profile, symbol="BTC/USD"))
    assert report["status"] == "error" and "clock" in report["error"]
    assert "quote" not in report and len(market[2]) == 2


@pytest.mark.parametrize("period,timeframe,start,step", [
    ("1m", "1Min", "2024-03-01T00:04:00", 1),
    ("5m", "5Min", "2024-02-29T23:50:00", 5),
    ("15m", "15Min", "2024-02-29T23:15:00", 15),
    ("30m", "30Min", "2024-02-29T22:30:00", 30),
    ("1h", "1Hour", "2024-02-29T21:00:00", 60),
    ("4h", "4Hour", "2024-02-29T12:00:00", 240),
    ("1w", "1Week", "2024-02-05T00:00:00", 10080),
    ("1M", "1Month", "2023-12-01T00:00:00", None),
])
def test_public_crypto_intervals(market, monkeypatch, period, timeframe, start, step, capsys):
    from cli.commands.connectors import cmd_connector_history
    from src.tools.trading_connector_tool import TradingHistoryTool
    from src.trading.connectors.alpaca import crypto

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2024, 3, 1, 0, 7, 23, tzinfo=timezone.utc)

    monkeypatch.setattr(crypto, "datetime", Clock)
    first = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    if step:
        times = [first + timedelta(minutes=step * i) for i in range(3)]
        boundary = first + timedelta(minutes=step * 3)
    else:
        times = [first, first.replace(year=2024, month=1), first.replace(year=2024, month=2)]
        boundary = first.replace(year=2024, month=3)
    cutoff = (boundary - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [dict(o=10, h=11, l=8, c=9, v=0, t=t.strftime("%Y-%m-%dT%H:%M:%SZ")) for t in reversed(times)]

    def send(self, request):
        assert request.url.host == "data.alpaca.markets"
        assert request.url.path == "/v1beta3/crypto/us/bars"
        assert not any(k.startswith(("apca-", "authorization", "cookie")) for k in request.headers)
        assert dict(request.url.params) == dict(symbols="BTC/USD", start=start[:10], timeframe=timeframe,
                                               limit="3", sort="desc", end=cutoff)
        return httpx.Response(200, json={"bars": {"BTC/USD": rows}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    profile = "alpaca-live-sdk-readonly"
    result = service.get_history("BTC/USD", profile, period=period, limit=3)
    assert result["closed_only"] is True
    assert result["requested_limit"] == result["returned_count"] == 3
    assert [row["time"] for row in result["bars"]] == [str(int(t.timestamp()) * 1000) for t in times]
    assert json.loads(TradingHistoryTool().execute(connection=profile, symbol="BTC/USD", period=period, limit=3)) == result
    assert cmd_connector_history("BTC/USD", profile, period=period, limit=3) == 0
    output = capsys.readouterr().out
    assert "BTC/USD" in output and f"{period} UTC · closed bars only" in output
    rows[1]["t"] = rows[0]["t"]
    with pytest.raises(RuntimeError, match="Invalid Alpaca"):
        sdk.get_historical_bars("BTC/USD", period=period, limit=3)
    rows.pop()
    with pytest.raises(RuntimeError, match="Incomplete"):
        sdk.get_historical_bars("BTC/USD", period=period, limit=3)
