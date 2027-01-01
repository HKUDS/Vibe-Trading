"""Zerodha Kite Connect SDK unit tests (no network, no real SDK).

Covers the behaviors that regressed in review: IST day-bar dating (no -1 day
shift), 4h fail-closed, interval-aware windows/pagination (no duplicate
boundary bars), cred-gated availability, and the per-exchange instrument
cache. Mirrors the loader-test style: fake SDK injected, no real creds.
"""

from __future__ import annotations

import datetime as dt
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from src.trading.connectors.zerodha import sdk as zsdk


_NSE_RELIANCE = {
    "exchange": "NSE",
    "segment": "NSE",
    "instrument_type": "EQ",
    "tradingsymbol": "RELIANCE",
    "exchange_token": "2885",
    "instrument_token": 738561,
}
_BSE_RELIANCE = {
    "exchange": "BSE",
    "segment": "BSE",
    "instrument_type": "EQ",
    "tradingsymbol": "RELIANCE",
    "exchange_token": "500325",
    "instrument_token": 128083204,
}
_BSE_NUMERIC_TICKER = dict(
    _BSE_RELIANCE, tradingsymbol="500325", exchange_token="123456", instrument_token=999
)


def _ist(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=zsdk._IST)


class _FakeKite:
    """Minimal kiteconnect stand-in recording calls."""

    def __init__(self) -> None:
        self._instruments = {"NSE": [_NSE_RELIANCE], "BSE": [_BSE_RELIANCE]}
        self.instruments_calls = 0
        self.historical_calls: list[dict] = []

    def instruments(self, exchange: str = "NSE"):
        self.instruments_calls += 1
        return self._instruments[exchange]

    def margins(self):
        return {
            "equity": {
                "net": 123456.0,
                "available": {"cash": 50000.0, "collateral": 70000.0, "intraday_payin": 1000.0},
                "utilised": {"margins": 6543.0, "debits": 0.0},
            },
            "commodity": {},
        }

    def positions(self):
        return {
            "day": [
                {"tradingsymbol": "RELIANCE", "exchange": "NSE", "product": "CNC",
                 "quantity": 5, "average_price": 1500.0, "last_price": 1600.0,
                 "unrealised": 500.0, "realised": 0.0, "overnight_quantity": 0, "multiplier": 1},
            ],
            "net": [
                {"tradingsymbol": "RELIANCE", "exchange": "NSE", "product": "CNC",
                 "quantity": 5, "average_price": 1500.0, "last_price": 1600.0,
                 "unrealised": 500.0, "realised": 0.0, "overnight_quantity": 0, "multiplier": 1},
            ],
        }

    def orders(self):
        return [
            {"order_id": "1001", "tradingsymbol": "RELIANCE", "exchange": "NSE",
             "transaction_type": "BUY", "status": "OPEN", "order_type": "LIMIT",
             "quantity": 10, "filled_quantity": 0, "price": 1550.0, "product": "CNC"},
            {"order_id": "1002", "tradingsymbol": "TCS", "exchange": "NSE",
             "transaction_type": "SELL", "status": "COMPLETE", "order_type": "MARKET",
             "quantity": 5, "filled_quantity": 5, "price": 4200.0, "product": "CNC"},
        ]

    def trades(self):
        return [
            {"order_id": "1002", "trade_id": "fill-1", "tradingsymbol": "TCS", "exchange": "NSE",
             "transaction_type": "SELL", "quantity": 5, "average_price": 4199.5,
             "fill_timestamp": "2024-04-01 10:00:00"},
        ]

    def historical_data(self, instrument_token, from_date, to_date, interval):
        self.historical_calls.append({
            "instrument_token": instrument_token,
            "from_date": from_date,
            "to_date": to_date,
            "interval": interval,
        })
        # One candle at the chunk start, IST-dated, so any chunk overlap
        # surfaces as a duplicated epoch in the merged output.
        return [{
            "date": _ist(from_date.year, from_date.month, from_date.day),
            "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10,
        }]


def _patch_kite(monkeypatch, fake: Any) -> None:
    monkeypatch.setattr(zsdk, "_login", lambda cfg: fake)
    # Fresh cache per test so instruments_calls is deterministic.
    monkeypatch.setattr(zsdk, "_INSTRUMENT_CACHE", {})


def _cfg() -> zsdk.ZerodhaConfig:
    return zsdk.ZerodhaConfig(api_key="k", access_token="t")


# ---------------------------------------------------------------------------
# Timezone: day bars keep their IST calendar date
# ---------------------------------------------------------------------------

def test_day_bar_keeps_ist_calendar_date() -> None:
    # 2024-04-01 00:00 IST == 2024-03-31 18:30 UTC. The bar must be dated
    # 2024-04-01 (midnight UTC), never shifted back a day.
    epoch = zsdk._bar_epoch(_ist(2024, 4, 1), day_bar=True)
    assert epoch == int(datetime(2024, 4, 1, tzinfo=timezone.utc).timestamp())


def test_intraday_bar_keeps_exact_instant() -> None:
    # 09:15 IST == 03:45 UTC the same day (real instant, no date shift).
    epoch = zsdk._bar_epoch(_ist(2024, 4, 1, 9, 15), day_bar=False)
    assert epoch == int(datetime(2024, 4, 1, 3, 45, tzinfo=timezone.utc).timestamp())


def test_bar_epoch_tolerates_naive_and_missing_input() -> None:
    naive = datetime(2024, 4, 1)  # defensive: assume IST, like kiteconnect
    assert zsdk._bar_epoch(naive, day_bar=True) == int(
        datetime(2024, 4, 1, tzinfo=timezone.utc).timestamp()
    )
    assert zsdk._bar_epoch(None, day_bar=True) is None


def test_loader_alignment_no_first_day_loss(monkeypatch) -> None:
    """End-to-end: a window starting on a trading day keeps that day's bar."""
    from backtest.loaders.india_broker_loader import _bars_to_frame
    # One daily bar dated 2024-04-01 midnight IST (the Kite convention).
    bars = [{"time": zsdk._bar_epoch(_ist(2024, 4, 1), day_bar=True),
             "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10}]
    frame = _bars_to_frame(bars, "2024-04-01", "2024-04-30")
    assert frame is not None
    assert len(frame) == 1  # the 04-01 bar survives the clip (previously dropped)
    assert frame.index[0] == dt.datetime(2024, 4, 1)


# ---------------------------------------------------------------------------
# Interval handling
# ---------------------------------------------------------------------------

def test_4h_rejected_not_aliased_to_daily() -> None:
    out = zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="4h")
    assert out["status"] == "error"
    assert "unsupported period" in out["error"]
    out2 = zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="4H")
    assert out2["status"] == "error"


def test_1h_window_no_longer_truncated_to_5_days(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    out = zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1h", limit=90)
    assert out["status"] == "ok"
    span = fake.historical_calls[0]["to_date"] - fake.historical_calls[0]["from_date"]
    # 90 bars * 2x trading-day headroom = 180 days (previously a hardcoded 5).
    assert 170 <= span.days <= 190


def test_minute_window_bounded_by_kite_cap(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1m", limit=2000)
    span = fake.historical_calls[0]["to_date"] - fake.historical_calls[0]["from_date"]
    assert span.days == 60  # Kite's 1-minute per-request cap


def test_pagination_advances_past_boundary_no_duplicates(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    # limit=2000 daily -> 4000-day window -> two 2000-day chunks.
    out = zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1d", limit=2000)
    assert out["status"] == "ok"
    assert len(fake.historical_calls) == 2
    # Second chunk must start the day AFTER the first chunk's end (Kite ranges
    # are inclusive), so the boundary candle is fetched exactly once.
    assert fake.historical_calls[1]["from_date"] == (
        fake.historical_calls[0]["to_date"] + timedelta(days=1)
    )
    times = [b["time"] for b in out["bars"]]
    assert len(times) == len(set(times))


def test_instrument_dump_cached_per_exchange(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1d", limit=90)
    zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1d", limit=90)
    assert fake.instruments_calls == 1


def test_token_resolved_once_before_pagination(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1d", limit=2000)
    assert fake.instruments_calls == 1  # not once per chunk


def test_bse_history_by_scrip_code_and_ticker(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)

    queries = [("BSE", "500325"), ("BSE", "RELIANCE"), ("NSE", "RELIANCE")]
    for exchange, symbol in queries:
        result = zsdk.get_historical_bars(symbol, exchange=exchange, config=_cfg())
        assert result["status"] == "ok" and result["bars"]
    tokens = [call["instrument_token"] for call in fake.historical_calls]
    assert tokens == [128083204, 128083204, 738561]
    assert fake.instruments_calls == 2


@pytest.mark.parametrize(
    ("exchange", "symbol", "rows"),
    [
        ("NSE", "2885", [_NSE_RELIANCE]),
        ("BSE", "128083204", [_BSE_RELIANCE]),
        ("BSE", "500325", [_BSE_RELIANCE | {"exchange": "NSE"}]),
        ("BSE", "500325", [_BSE_RELIANCE | {"segment": "INDICES"}]),
        ("BSE", "500325", [_BSE_RELIANCE | {"instrument_type": "FUT"}]),
        ("BSE", "500325", [_BSE_RELIANCE | {"expiry": "2026-12-31"}]),
        ("BSE", "500325", [_BSE_RELIANCE, _BSE_RELIANCE | {"instrument_token": 999}]),
        ("BSE", "500325", [_BSE_RELIANCE, _BSE_NUMERIC_TICKER]),
    ],
)
def test_history_rejects_invalid_codes(monkeypatch, exchange, symbol, rows) -> None:
    fake = _FakeKite()
    fake._instruments[exchange] = rows
    _patch_kite(monkeypatch, fake)
    result = zsdk.get_historical_bars(symbol, exchange=exchange, config=_cfg())
    assert result["status"] == "error"
    assert not fake.historical_calls


# ---------------------------------------------------------------------------
# Availability gating
# ---------------------------------------------------------------------------

def test_available_requires_import_and_creds(monkeypatch) -> None:
    class _DummyKite:
        pass

    def _raise_dep():
        raise zsdk.ZerodhaDependencyError("not installed")

    monkeypatch.setattr(zsdk, "_require_kite", lambda: _DummyKite)
    monkeypatch.setattr(zsdk, "load_config", lambda: _cfg())
    assert zsdk.zerodha_available() is True

    monkeypatch.setattr(zsdk, "load_config", lambda: zsdk.ZerodhaConfig(api_key="k"))
    assert zsdk.zerodha_available() is False  # import alone is not enough

    monkeypatch.setattr(zsdk, "load_config", lambda: _cfg())
    monkeypatch.setattr(zsdk, "_require_kite", _raise_dep)
    assert zsdk.zerodha_available() is False  # missing package is not enough


# ---------------------------------------------------------------------------
# Service-layer surface (service.py broker_sdk dispatch)
# ---------------------------------------------------------------------------

def test_get_account_snapshot_maps_kite_margins(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    out = zsdk.get_account_snapshot(_cfg())
    assert out["status"] == "ok"
    assert out["account"]["currency"] == "INR"
    assert out["account"]["cash"] == 50000.0
    assert out["account"]["margin_available"] == 123456.0
    assert out["account"]["margin_used"] == 6543.0
    assert out["account"]["collateral"] == 70000.0


def test_get_positions_maps_net_rows(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    out = zsdk.get_positions(_cfg())
    assert out["status"] == "ok"
    assert len(out["positions"]) == 1
    row = out["positions"][0]
    assert row["symbol"] == "RELIANCE"
    assert row["quantity"] == 5
    assert row["average_cost"] == 1500.0
    assert row["unrealized_pnl"] == 500.0
    assert row["multiplier"] == 1


def test_get_open_orders_filters_and_optional_executions(monkeypatch) -> None:
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    out = zsdk.get_open_orders(_cfg())
    assert out["status"] == "ok"
    assert [o["order_id"] for o in out["open_orders"]] == ["1001"]
    assert "executions" not in out

    out2 = zsdk.get_open_orders(_cfg(), include_executions=True)
    assert out2["status"] == "ok"
    assert [o["order_id"] for o in out2["executions"]] == ["1002"]
    assert out2["executions"][0]["side"] == "sell"
    assert out2["executions"][0]["price"] == 4199.5
    assert out2["executions"][0]["trade_id"] == "fill-1"
    monkeypatch.setattr(fake, "trades", lambda: [])
    missing = zsdk.get_open_orders(_cfg(), include_executions=True)
    assert missing["status"] == "error" and "executions" not in missing


def test_read_ops_error_envelope_on_broker_failure(monkeypatch) -> None:
    class _FailingKite:
        def margins(self):
            raise RuntimeError("kite down")

        def positions(self):
            raise RuntimeError("kite down")

        def orders(self):
            raise RuntimeError("kite down")

    _patch_kite(monkeypatch, _FailingKite())
    for out in (zsdk.get_account_snapshot(_cfg()),
                zsdk.get_positions(_cfg()),
                zsdk.get_open_orders(_cfg())):
        assert out["status"] == "error"
        assert "kite down" not in out["error"]
        assert "Check account access" in out["error"]


def test_place_order_accepts_service_surface_kwargs() -> None:
    # service.py passes notional/time_in_force for every broker_sdk connector.
    out = zsdk.place_order(
        _cfg(), symbol="RELIANCE", side="buy", quantity=10,
        notional=None, time_in_force="day",
    )
    assert out["status"] == "ok"
    assert out["is_paper"] is True


@pytest.mark.parametrize("quantity", [0.5, 1.5, "1.5", float("nan"), "invalid"])
def test_place_order_rejects_non_whole_quantity(quantity) -> None:
    out = zsdk.place_order(_cfg(), symbol="RELIANCE", side="buy", quantity=quantity)
    assert out["status"] == "error"
    assert "whole number" in out["error"]


def test_cancel_order_paper_only_and_validation() -> None:
    assert zsdk.cancel_order(_cfg(), "PAPER-RELIANCE-B-10")["status"] == "error"
    placed = zsdk.place_order(_cfg(), symbol="RELIANCE", side="buy", quantity=10)
    out = zsdk.cancel_order(_cfg(), placed["order_id"])
    assert out["status"] == "ok"
    assert out["cancelled"] is True

    out2 = zsdk.cancel_order(_cfg(), "")
    assert out2["status"] == "error"

    live = zsdk.ZerodhaConfig(api_key="k", access_token="t", profile="live")
    out3 = zsdk.cancel_order(live, "PAPER-RELIANCE-B-10")
    assert out3["status"] == "error"
    assert "paper" in out3["error"]


def test_service_dispatch_reaches_zerodha_sdk(monkeypatch) -> None:
    """check_connection('zerodha-paper-sdk') must route to the zerodha SDK
    (previously ValueError), returning the SDK's missing-config error."""
    # Deterministic: empty config regardless of any real zerodha.json on disk.
    monkeypatch.setattr(zsdk, "load_config", lambda: zsdk.ZerodhaConfig())
    from src.trading.service import check_connection

    out = check_connection("zerodha-paper-sdk")
    assert out["status"] == "error"
    assert "not configured" in out["error"]
    assert out["connector"] == "zerodha"
    assert out["profile_id"] == "zerodha-paper-sdk"


def test_hourly_pages_cover_every_exchange_second(monkeypatch):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1h", limit=450)
    assert len(fake.historical_calls) == 3
    for first, second in zip(fake.historical_calls, fake.historical_calls[1:]):
        assert first["to_date"].utcoffset() == timedelta(hours=5, minutes=30)
        assert first["to_date"].microsecond == 0
        assert second["from_date"] == first["to_date"] + timedelta(seconds=1)


@pytest.mark.parametrize("bad", [None, [None], [{}], [{"close": float("nan")}], [{"volume": 0.5}], [{"date": None}]])
def test_incomplete_candles_fail_the_whole_read(monkeypatch, bad):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    valid = dict(date=_ist(2024, 4, 1), open=1, high=2, low=1, close=2, volume=0)
    rows = bad
    if bad and isinstance(bad[0], dict):
        rows = [valid, valid | bad[0] if bad[0] else {}]
    monkeypatch.setattr(fake, "historical_data", lambda **kwargs: rows)
    result = zsdk.get_historical_bars("RELIANCE", config=_cfg())
    assert result["status"] == "error" and "bars" not in result


def test_kite_sdk_serialized_hourly_window(monkeypatch):
    """Exercise real SDK serialization and parsing with offline transport."""
    import requests
    from urllib.parse import parse_qs, urlsplit

    pytest.importorskip("kiteconnect")
    monkeypatch.setattr(zsdk, "_INSTRUMENT_CACHE", {
        "NSE": ({"tradingsymbol": "RELIANCE", "instrument_token": 12345},),
    })
    queries = []

    def replay(self, request, **kwargs):
        url = urlsplit(request.url)
        assert request.method == "GET" and url.path.endswith("/12345/60minute")
        queries.append(parse_qs(url.query))
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = (
            b'{"status":"success","data":{"candles":[]}}' if len(queries) == 1 else
            b'{"status":"success","data":{"candles":[["2024-04-01T09:15:00+0530",1,2,1,2,0]]}}'
        )
        return response

    monkeypatch.setattr(requests.Session, "send", replay)
    before = datetime.now(zsdk._IST).replace(microsecond=0, tzinfo=None)
    result = zsdk.get_historical_bars("RELIANCE", config=_cfg(), period="1h", limit=250)
    assert result["status"] == "ok"
    assert len(queries) == 2
    assert before <= datetime.fromisoformat(queries[-1]["to"][0]) <= datetime.now(zsdk._IST).replace(tzinfo=None)
    assert datetime.fromisoformat(queries[1]["from"][0]) - datetime.fromisoformat(queries[0]["to"][0]) == timedelta(seconds=1)
    assert result["bars"][0]["time"] == _ist(2024, 4, 1, 9, 15).timestamp()


def test_missing_values_are_distinct_from_reported_zero(monkeypatch):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    fake.margins = lambda: {"equity": {"net": 40, "available": {"cash": 0}}}
    fake.positions = lambda: {"net": [{"tradingsymbol": "XYZ", "quantity": -2, "realised": 0}]}
    account = zsdk.get_account_snapshot(_cfg())["account"]
    assert account["cash"] == 0
    assert account["margin_used"] is account["collateral"] is account["payin"] is None
    row = zsdk.get_positions(_cfg())["positions"][0]
    assert row["quantity"] == -2 and row["realized_pnl"] == 0
    for key in ("average_cost", "ltp", "unrealized_pnl", "overnight_quantity", "multiplier"):
        assert row[key] is None


@pytest.mark.parametrize("bad", [
    {"partial": True}, {"error": "private"}, {"complete": False},
    {"overnight_quantity": 1.5}, {"multiplier": 0}, {"last_price": "nan"},
    {"unrealised": True}, {"realised": "private"}, {"average_price": "inf"},
])
def test_invalid_second_position_rejects_whole_book(monkeypatch, bad):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    first = fake.positions()["net"][0]
    fake.positions = lambda: {"net": [first, dict(first, tradingsymbol="XYZ", **bad)]}
    result = zsdk.get_positions(_cfg())
    assert result["status"] == "error" and "positions" not in result and "private" not in str(result)


@pytest.mark.parametrize("bad", [
    {"quantity": 0}, {"filled_quantity": -1}, {"filled_quantity": 11},
    {"status": "COMPLETE", "filled_quantity": 3}, {"price": "nan"}, {"order_id": " "},
])
def test_invalid_order_never_reported_as_clean_book(monkeypatch, bad):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    order = fake.orders()[0] | bad
    fake.orders = lambda: [order]
    assert zsdk.get_open_orders(_cfg())["status"] == "error"


def test_unknown_fill_count_cannot_reconcile_as_zero(monkeypatch):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    order = fake.orders()[0]
    del order["filled_quantity"]
    fake.orders = lambda: [order]
    fake.trades = lambda: []
    assert zsdk.get_open_orders(_cfg())["open_orders"][0]["filled_qty"] is None
    result = zsdk.get_open_orders(_cfg(), include_executions=True)
    assert result["status"] == "error" and "executions" not in result
    order["filled_quantity"] = 0
    assert zsdk.get_open_orders(_cfg(), include_executions=True)["executions"] == []


@pytest.mark.parametrize("flags", [{"status": "PARTIAL"}, {"nextPageToken": "private"}, {"error": "private"}])
def test_incomplete_net_book_is_not_flat(monkeypatch, flags):
    fake = _FakeKite()
    _patch_kite(monkeypatch, fake)
    fake.positions = lambda: {"net": [], **flags}
    result = zsdk.get_positions(_cfg())
    assert result["status"] == "error" and "positions" not in result and "private" not in str(result)
