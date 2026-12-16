"""Connector history should print the bars the user asked for."""

from __future__ import annotations

import cli.commands.common as _cmd_common
import cli.commands.connectors as _cmd_connectors

from io import StringIO

from rich.console import Console



def _bars(n: int) -> list[dict[str, object]]:
    return [
        {"date": f"2026-01-{i:02d}", "open": i, "high": i, "low": i, "close": i, "volume": i}
        for i in range(1, n + 1)
    ]


def _run(monkeypatch, rows: list[dict[str, object]], limit: int) -> str:
    monkeypatch.setattr(
        "src.trading.service.get_history",
        lambda *args, **kwargs: {
            "status": "ok",
            "symbol": "AAPL",
            "profile_id": "paper",
            "bars": rows,
        },
    )
    buf = StringIO()
    monkeypatch.setattr(
        _cmd_common,
        "console",
        Console(file=buf, force_terminal=False, width=200, no_color=True),
    )
    assert _cmd_connectors.cmd_connector_history("AAPL", limit=limit) == 0
    return buf.getvalue()


def test_history_prints_every_bar_inside_the_requested_limit(monkeypatch) -> None:
    text = _run(monkeypatch, _bars(40), 40)
    assert "2026-01-01" in text
    assert "2026-01-40" in text


def test_history_does_not_print_bars_outside_the_limit(monkeypatch) -> None:
    text = _run(monkeypatch, _bars(40), 5)
    assert "2026-01-36" in text
    assert "2026-01-40" in text
    assert "2026-01-01" not in text


def test_connector_history_keeps_numeric_time_and_zero_volume(monkeypatch):
    text = _run(monkeypatch, [{"time": 1750000000, "volume": 0}, {"time": "", "timestamp": "2026-01-03T00:00:00Z"}], 2)
    assert "2026-01-03T00:00:00Z" in text
    assert next(line for line in text.splitlines() if "1750000000" in line).split() == ["1750000000", "0"]


def test_etoro_candle_replay_through_cli_and_agent(monkeypatch):
    import json

    from src.tools.trading_connector_tool import TradingHistoryTool
    from src.trading import service
    from src.trading.connectors.etoro.client import EtoroClient, EtoroConfig
    from src.trading.connectors.etoro import sdk

    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    monkeypatch.setattr(service, "_sdk_config", lambda *_: cfg)
    calls = []
    stamp = "2025-03-05T10:30:00Z"

    class Response:
        status_code = 200
        content = b"{}"
        headers = {}

        def json(self):
            return {"interval": "TenMinutes", "candles": [{"instrumentId": 12, "candles": [
                {"instrumentID": 12, "fromDate": stamp, "open": 1.70, "high": 1.71,
                 "low": 1.69, "close": 1.70, "volume": 0}]}]}

    def transport(method, url, **kwargs):
        calls.append((method, url))
        return Response()

    monkeypatch.setattr(sdk, "_client", lambda c: EtoroClient(c, transport=transport))
    buf = StringIO()
    monkeypatch.setattr(_cmd_common, "console", Console(file=buf, width=200, no_color=True))
    profile = "etoro-paper-sdk"
    assert _cmd_connectors.cmd_connector_history("12", profile, period="10m") == 0
    assert stamp in buf.getvalue()
    tool = TradingHistoryTool()
    data = json.loads(tool.execute(symbol="12", connection=profile, period="10m"))
    assert data["bars"][0]["timestamp"] == stamp and data["bars"][0]["volume"] == 0
    assert _cmd_connectors.cmd_connector_history("12", profile, period="1M") != 0
    for period in ("1M", ""):
        assert json.loads(tool.execute(symbol="12", connection=profile, period=period))["status"] == "error"
    assert len(calls) == 2
    assert all(method == "GET" and "/desc/TenMinutes/90" in url for method, url in calls)


def test_short_binance_month_sample_is_visible_to_agent_and_cli(monkeypatch):
    import json
    from types import SimpleNamespace

    from src.tools.trading_connector_tool import TradingHistoryTool
    from src.trading.connectors.binance import sdk

    calls = []

    def fetch(symbol, timeframe, limit):
        calls.append((timeframe, limit))
        return [[1796083200000, 10, 11, 9, 10, 1]]

    monkeypatch.setattr(sdk, "_public_exchange", lambda cfg, pair: SimpleNamespace(fetch_ohlcv=fetch))
    tool = TradingHistoryTool()
    args = dict(symbol="BTC-USDT", connection="binance-paper-sdk", period="1M")
    for invalid in (True, 0, -1, 1.5):
        assert json.loads(tool.execute(**args, limit=invalid))["status"] == "error"
    result = json.loads(tool.execute(**args, limit=3))
    assert result["requested_limit"] == 3 and result["returned_count"] == len(result["bars"]) == 1
    buf = StringIO()
    monkeypatch.setattr(_cmd_common, "console", Console(file=buf, no_color=True))
    assert _cmd_connectors.cmd_connector_history("BTC-USDT", "binance-paper-sdk", period="1M", limit=3) == 0
    assert "Received 1 of up to 3 bars" in buf.getvalue()
    assert calls == [("1M", 3), ("1M", 3)]
