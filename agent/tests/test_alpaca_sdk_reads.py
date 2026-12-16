"""Replay read requests through alpaca-py without connecting to a broker."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from src.live.enforcement import _position_signed_market_value
from src.trading import service
from src.trading.connectors.alpaca import sdk
from src.trading.connectors.alpaca.profiles import ALPACA_PROFILES


@pytest.mark.parametrize("profile", ALPACA_PROFILES, ids=lambda profile: profile.id)
def test_sdk_reads_are_scoped_to_profile(profile, monkeypatch, tmp_path):
    pytest.importorskip("alpaca.trading.client")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: False)
    account_host = "paper-api.alpaca.markets" if profile.environment == "paper" else "api.alpaca.markets"
    uid = "00000000-0000-4000-8000-000000000001"
    at = "2026-01-05T15:00:00Z"
    order = dict(
        id=uid,
        client_order_id="sample",
        symbol="AAPL",
        side="buy",
        qty="1",
        type="limit",
        created_at=at,
        updated_at=at,
        submitted_at=at,
        order_class="simple",
        time_in_force="day",
        extended_hours=False,
        filled_qty="0",
        status="new",
    )
    replies = {
        "/v2/account": dict(id=uid, account_number="sample", status="ACTIVE", currency="USD", cash="400"),
        "/v2/positions": [
            dict(
                asset_id=uid,
                symbol="AAPL",
                exchange="NASDAQ",
                asset_class="us_equity",
                side="short",
                qty="-2",
                avg_entry_price="100",
                cost_basis="-200",
                market_value="-220",
            )
        ],
        "/v2/orders": [order],
        "/v2/stocks/quotes/latest": {
            "quotes": {"AAPL": {"bp": 110, "ap": 111, "bs": 1, "as": 2, "t": at, "bx": "Q", "ax": "Q"}}
        },
        "/v2/stocks/bars": {
            "bars": {"AAPL": [{"t": at, "o": 103, "h": 112, "l": 101, "c": 110, "v": 1000, "n": 10, "vw": 105}]}
        },
    }
    seen = []

    def replay(self, request, **kwargs):
        url = urlsplit(request.url)
        params = parse_qs(url.query)
        assert request.method == "GET"
        assert request.headers["APCA-API-KEY-ID"] == profile.id
        assert url.hostname == ("data.alpaca.markets" if url.path.startswith("/v2/stocks/") else account_host)
        seen.append(url.path)
        payload = replies[url.path]
        if params.get("status") == ["closed"]:
            payload = [
                dict(order, status="canceled"),
                dict(order, id=uid[:-1] + "2", status="canceled", filled_qty="0.25", filled_at=at),
            ]
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests.Session, "send", replay)
    args = dict(api_key=profile.id, secret_key="fixture")
    snapshot = service.get_account(profile.id, **args)
    positions = service.get_positions(profile.id, **args)
    orders = service.get_open_orders(profile.id, include_executions=True, **args)
    quote = service.get_quote("AAPL", profile.id, **args)
    history = service.get_history("AAPL", profile.id, **args)
    assert set(seen) == set(replies)
    assert snapshot["account"]["cash"] == "400"
    from src.live.mandate.sdk_accounts import live_account_ref

    assert live_account_ref("alpaca", snapshot) is None
    raw = replies["/v2/account"]
    raw.update(trading_blocked=False, account_blocked=False, trade_suspended_by_user=False, transfers_blocked=True)
    target = "sample" if profile.environment == "live" else None
    assert live_account_ref("alpaca", service.get_account(profile.id, **args)) == target
    for field in ("account_blocked", "trade_suspended_by_user", "trading_blocked"):
        for value in (True, "false", 0, None):
            raw[field] = value
            assert live_account_ref("alpaca", service.get_account(profile.id, **args)) is None
        raw.pop(field)
        assert live_account_ref("alpaca", service.get_account(profile.id, **args)) is None
        raw[field] = False
    raw["trade_suspended_by_user"] = "private-invalid-flag"
    with pytest.raises(RuntimeError, match="Invalid Alpaca account data") as error:
        service.get_account(profile.id, **args)
    assert "private-invalid-flag" not in str(error.value)
    raw["trade_suspended_by_user"] = False
    from decimal import Decimal
    from src.portfolio.normalization import account_total_usd

    rates = {"USD": Decimal(1)}
    with pytest.raises(ValueError, match="Alpaca equity"):
        account_total_usd("alpaca", snapshot, rates, Decimal(220))
    for equity in ("0", "-12.50", "180"):
        replies["/v2/account"]["equity"] = equity
        account = service.get_account(profile.id, **args)
        assert account_total_usd("alpaca", account, rates, Decimal(220)) == Decimal(equity)
    assert quote["quote"]["ask"] == 111
    assert history["bars"][0]["close"] == 110
    assert orders["execution_basis"] == "order_summary"
    assert orders["executions"][0]["filled_at"] == "2026-01-05T15:00:00+00:00"
    assert [row["filled_qty"] for row in orders["executions"]] == ["0.25"]
    replies["/v2/orders"] = [dict(order, side="sell", asset_class="us_equity", limit_price="88",
                                 qty="1.25", filled_qty="0.5", status="partially_filled")]
    sale = service.get_open_orders(profile.id, **args)["open_orders"][0]
    assert sale["pending_sell_qty"] == "0.75"
    assert not sale.get("reserved_usd")
    short = positions["positions"][0]
    assert short["quantity"] == -2 and short["exact_quantity"] == "-2"
    assert _position_signed_market_value(short) == -220
    from src.trading.verification import alpaca_account_digest

    for path, read in (("/v2/positions", service.get_positions), ("/v2/orders", service.get_open_orders)):
        original = replies[path][0]
        for marker in ({"is_paper": profile.environment != "paper"}, {"partial": True},
                       {"config": {"nextPageToken": "more"}}, {"account_number": 123}):
            replies[path] = [dict(original, **marker)]
            with pytest.raises(RuntimeError, match="Alpaca"):
                read(profile.id, **args)
        if target:
            replies[path] = [dict(original, account_number="private-number")]
            result = read(profile.id, **args)
            assert result["account_digest"] == alpaca_account_digest("private-number")
            assert "private-number" not in str(result)
        replies[path] = [original]
    replies["/v2/positions"] = []
    assert service.get_positions(profile.id, **args)["positions"] == []
    replies["/v2/stocks/quotes/latest"] = {"quotes": {}}
    replies["/v2/stocks/bars"] = {"bars": {}}
    for read in (service.get_quote, service.get_history):
        with pytest.raises(RuntimeError, match="Alpaca"):
            read("AAPL", profile.id, **args)


@pytest.mark.parametrize("bad", [None, {}, [None], [{}], "error"])
def test_tap_malformed_book_is_not_empty(monkeypatch, bad):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(sdk, "_read_via_tap", lambda _: bad)
    for read in (sdk.get_account_snapshot, sdk.get_positions, sdk.get_open_orders):
        with pytest.raises(RuntimeError, match="Alpaca"):
            read(sdk.AlpacaConfig())


def test_tap_closed_orders_must_match_open_account_even_without_fills(monkeypatch):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    cfg = sdk.AlpacaConfig(profile="live-readonly")
    closed = {"id": "closed", "account_number": "first", "filled_qty": "0"}

    def read(target):
        if target.endswith("status=closed"):
            return [closed]
        return [{"id": "open", "account_number": "first"}]

    monkeypatch.setattr(sdk, "_read_via_tap", read)
    assert sdk.get_open_orders(cfg, include_executions=True)["executions"] == []
    closed["account_number"] = "second"
    with pytest.raises(RuntimeError, match="Conflicting Alpaca accounts"):
        sdk.get_open_orders(cfg, include_executions=True)


@pytest.mark.parametrize("qty", ["-2", "2"])
def test_short_sign_and_partial_cancellations_on_tap(monkeypatch, qty):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    cfg = sdk.AlpacaConfig()

    def read(target):
        if target.endswith("positions"):
            return [dict(symbol="AAPL", side="short", qty=qty, market_value="-220")]
        if target.endswith("status=open&limit=500"):
            return []
        return [{"id": "a", "filled_qty": "0.00"}, {"id": "b", "filled_qty": "0.5"}]

    monkeypatch.setattr(sdk, "_read_via_tap", read)
    row = sdk.get_positions(cfg)["positions"][0]
    assert row["exact_quantity"] == "-2" and row["quantity"] == -2
    assert _position_signed_market_value(row) == -220
    assert [r["order_id"] for r in sdk.get_open_orders(cfg, include_executions=True)["executions"]] == ["b"]


@pytest.mark.parametrize("qty", ["NaN", "Infinity", None, True, "-2", "bad"])
def test_unusable_long_position_is_not_evidence(monkeypatch, qty):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(sdk, "_read_via_tap", lambda _: [dict(symbol="AAPL", side="long", qty=qty)])
    with pytest.raises(RuntimeError, match="Alpaca"):
        sdk.get_positions(sdk.AlpacaConfig())


@pytest.mark.parametrize("symbol", ["MSFT", None, "AAPL"])
def test_tap_market_reads_require_matching_usable_data(monkeypatch, symbol):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    price = 10 if symbol != "AAPL" else "NaN"
    payload = dict(
        symbol=symbol, quote=dict(t="time", bp=price, ap=10), bars=[dict(t="time", o=10, h=10, l=10, c=price)]
    )
    monkeypatch.setattr(sdk, "_read_via_tap", lambda _: payload)
    for read in (sdk.get_quote, sdk.get_historical_bars):
        with pytest.raises(RuntimeError, match="Alpaca"):
            read("AAPL", config=sdk.AlpacaConfig())


@pytest.mark.parametrize("tap", [False, True])
def test_unknown_interval_never_becomes_daily(monkeypatch, tap):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: tap)
    with pytest.raises(ValueError, match="Unsupported Alpaca period"):
        sdk.get_historical_bars("AAPL", config=sdk.AlpacaConfig(), period="2m")


def test_open_order_full_page_is_inconclusive(monkeypatch):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(sdk, "_read_via_tap", lambda url: [{"id": str(i)} for i in range(500)])
    with pytest.raises(RuntimeError, match="truncated"):
        sdk.get_open_orders(sdk.AlpacaConfig(profile="live"))


def test_expired_order_can_later_report_a_fill(monkeypatch):
    # Snapshot sequence based on QuantConnect/Lean.Brokerages.Alpaca issue 85.
    order = dict(id="moc", symbol="BABA", side="sell", status="expired", filled_qty="0")
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(sdk, "_read_via_tap", lambda url: [order] if url.endswith("status=closed") else [])

    def read():
        return sdk.get_open_orders(sdk.AlpacaConfig(), include_executions=True)["executions"]

    assert read() == []
    order.update(status="filled", filled_qty="100", filled_avg_price="109.26", filled_at="2026-10-06T20:05:19Z")
    row, = read()
    assert row["filled_at"] == order["filled_at"]
    assert row["filled_qty"] == "100" and row["filled_avg_price"] == "109.26"
    del order["filled_at"]
    order["submitted_at"] = "2026-10-06T19:00:00Z"
    assert "filled_at" not in read()[0]


@pytest.mark.parametrize("rows", [
    [dict(id="x", status="filled")],
    [dict(id="x", status="partially_filled", filled_qty="0")],
    [dict(id="x", filled_qty="3"), dict(id="x", filled_qty="3")],
])
def test_conflicting_execution_summary_fails(monkeypatch, rows):
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(sdk, "_read_via_tap", lambda url: rows if url.endswith("status=closed") else [])
    with pytest.raises(RuntimeError, match="Alpaca"):
        sdk.get_open_orders(sdk.AlpacaConfig(), include_executions=True)
