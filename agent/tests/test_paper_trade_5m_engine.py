"""T3 gate — cn_a per-bar 5m reference, all-or-none fills and day settlement.

Every continuous 5m bar (09:30 opening-auction print excluded) is a matching
opportunity.  A market order fills at the first bar whose fill gates pass; a
limit order rests until a bar trades through it (buy ``bar.low < limit``,
sell ``bar.high > limit``) and fills at its 委托价, or is canceled at session
end if none does.  The first continuous bar may instead fill a strictly better
``ref``.  ``bar_median`` / ``bar_close`` drive the reference, a market order's
fill price and the first-bar marketable price; the cash gate, notional and fee
follow the actual fill price.
A failed order keeps its specific pt-v1.1 reason in ``rejected_orders`` AND
gets one ``canceled_after_failed_match`` row in ``canceled_orders`` (D2).
Offline: synthetic frames through a fake loader, never the network.
"""

from __future__ import annotations

import datetime as dt
import json

import pandas as pd
import pytest

from src.paper.matching import engine, state_hash
from src.paper.matching.data import fetch_market_data
from tests.paper_contracts import validate_payload, load_contract_schema
from src.paper.matching.schema import (
    CANCELED_REASON_CODE, REASON_CODES, parse_request,
)
from src.paper.matching.simulation import simulate

_DAY = "2026-10-20"
_PREV = "2026-10-19"
_SYM = "600519.SH"
_OTHER = "000001.SZ"
_FEE_MODEL = {
    "commission_rate": 0.00025,
    "commission_min": 5.0,
    "stamp_tax_sell": 0.0005,
    "transfer_fee": 0.00001,
}


def _session_labels(day: str = _DAY) -> list[str]:
    stamps: list[str] = []
    for hour, minute in ((9, 30), (13, 0)):
        start = dt.datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00")
        stamps.extend((start + dt.timedelta(minutes=5 * step)).strftime("%H:%M") for step in range(1, 25))
    return stamps


def _intraday(day: str, prices: dict[str, float], auction: float | None = None) -> pd.DataFrame:
    records = []
    if auction is not None:
        records.append(
            {
                "bar_time": f"{day} 09:30",
                "open": auction,
                "high": auction,
                "low": auction,
                "close": auction,
                "volume": 48000.0,
            }
        )
    for label, price in prices.items():
        records.append(
            {
                "bar_time": f"{day} {label}",
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": 120000.0,
            }
        )
    frame = pd.DataFrame(records)
    frame["bar_time"] = pd.to_datetime(frame["bar_time"])
    return frame.set_index("bar_time")


def _normal_5m(day: str = _DAY, *, close: float = 10.20) -> pd.DataFrame:
    labels = _session_labels(day)
    prices = {label: 10.00 for label in labels[:-1]}
    prices[labels[-1]] = close
    return _intraday(day, prices, auction=10.05)


def _flat_5m(day: str, price: float) -> pd.DataFrame:
    return _intraday(day, {label: price for label in _session_labels(day)}, auction=price)


def _dispersed_5m(day: str = _DAY) -> pd.DataFrame:
    labels = _session_labels(day)
    frame = _intraday(day, {label: 10.20 for label in labels}, auction=10.05)
    first = pd.Timestamp(f"{day} {labels[0]}")
    frame.loc[first, ["open", "high", "low", "close"]] = [10.00, 10.20, 10.00, 10.20]
    return frame


def _daily(rows: list[tuple[str, float]]) -> pd.DataFrame:
    records = [
        {"trade_date": day, "open": close, "high": close, "low": close, "close": close, "volume": 1000.0}
        for day, close in rows
    ]
    frame = pd.DataFrame(records)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    return frame.set_index("trade_date")


class FakeChClient:
    def get_bars(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        return pd.DataFrame()


class FakeLoader:
    def __init__(self, daily: dict[str, pd.DataFrame], five: dict[str, pd.DataFrame] | None = None) -> None:
        self.name = "tencent"
        self._daily = daily
        self._five = five or {}
        self.calls: list[tuple[tuple[str, ...], str, str, str]] = []

    def is_available(self) -> bool:
        return True

    def fetch(self, codes, start_date, end_date, *, interval="1D", fields=None):
        self.calls.append((tuple(codes), start_date, end_date, interval))
        source = self._five if interval == "5m" else self._daily
        return {code: source[code] for code in codes if code in source}


class FakeCalendarClient:
    def __init__(self, open_days: frozenset[str]) -> None:
        self._open = open_days

    def get_trade_calendar(self, start_date: str, end_date: str) -> pd.DataFrame:
        rows = [
            {
                "exchange": "SSE",
                "cal_date": day.strftime("%Y-%m-%d"),
                "is_open": int(day.strftime("%Y-%m-%d") in self._open),
                "pretrade_date": "",
            }
            for day in pd.date_range(start_date, end_date)
        ]
        return pd.DataFrame(rows, columns=["exchange", "cal_date", "is_open", "pretrade_date"])


def _market_data(daily: dict[str, pd.DataFrame], five: dict[str, pd.DataFrame], *, symbols: tuple[str, ...] = (_SYM,)):
    return fetch_market_data(
        "cn_a",
        list(symbols),
        _DAY,
        _DAY,
        loader=FakeLoader(daily, five),
        ch_client=FakeChClient(),
        interval="5m",
    )


def _cn_a_data(**overrides) -> tuple[object, FakeLoader]:
    five_overrides = overrides.pop("five", None)
    daily_overrides = overrides.pop("daily", None)
    symbols = tuple(overrides.pop("symbols", (_SYM,)))
    daily = {_SYM: _daily([(_PREV, 10.00), (_DAY, 10.20)])}
    if daily_overrides:
        daily.update(daily_overrides)
    five = {_SYM: _normal_5m()}
    if five_overrides is not None:
        five = five_overrides
    return _market_data(daily, five, symbols=symbols), FakeLoader(daily, five)


def _outcome(
    *,
    orders,
    cash=100000.0,
    positions=(),
    path_model="bar_median",
    market_data=None,
    open_days=frozenset({_DAY}),
    fill_model="all_or_none",
    order_volume_ratio=1.0,
    **frames,
):
    if market_data is None:
        market_data, _ = _cn_a_data(**frames)
    payload = {
        "account_id": "pa_5m",
        "market": "cn_a",
        "account_state": {"cash": cash, "positions": list(positions)},
        "orders": list(orders),
        "from_date": _DAY,
        "to_date": _DAY,
        "fee_model": dict(_FEE_MODEL),
        "interval": "5m",
        "path_model": path_model,
    }
    if fill_model != "all_or_none":
        payload["fill_model"] = fill_model
        payload["order_volume_ratio"] = order_volume_ratio
    request = parse_request(payload)
    return engine.match_orders(request, market_data=market_data, calendar_client=FakeCalendarClient(open_days))


def _buy(limit=None, qty=100, symbol=_SYM):
    order = {"symbol": symbol, "side": "buy", "qty": qty}
    if limit is not None:
        order["limit"] = limit
    return order


def _sell(limit=None, qty=100, symbol=_SYM):
    order = {"symbol": symbol, "side": "sell", "qty": qty}
    if limit is not None:
        order["limit"] = limit
    return order


@pytest.mark.parametrize(("seller", "buyer"), [(_OTHER, _SYM), (_SYM, _OTHER)])
@pytest.mark.parametrize("sale_before_purchase", [False, True])
def test_multiple_symbols_share_a_chronological_cash_ledger(seller, buyer, sale_before_purchase):
    labels = _session_labels()
    sale_label = labels[0] if sale_before_purchase else labels[-1]
    purchase_label = labels[-1] if sale_before_purchase else labels[0]
    prices = {label: 10.0 for label in labels}
    prices[sale_label] = 10.6
    sell_bars = _intraday(_DAY, prices)
    buy_bars = _flat_5m(_DAY, 10.0)
    buy_bars.loc[buy_bars.index < pd.Timestamp(f"{_DAY} {purchase_label}"), "volume"] = 0
    daily = {symbol: _daily([(_PREV, 10.0), (_DAY, 10.0)]) for symbol in (seller, buyer)}
    kwargs = dict(
        # A first-live-bar buy limit must still get the better price even
        # when another symbol has already traded earlier in this session.
        orders=[_sell(limit=10.5, symbol=seller), _buy(limit=10.5, symbol=buyer)],
        cash=0.0, positions=[{"symbol": seller, "qty": 100, "avg_cost": 10.0}],
        daily=daily, five={seller: sell_bars, buyer: buy_bars}, symbols=(seller, buyer),
    )
    result = _outcome(**kwargs)
    assert result.error is None
    if sale_before_purchase:
        assert [(f.symbol, f.side, f.price) for f in result.fills] == [
            (seller, "sell", 10.6), (buyer, "buy", 10.0),
        ]
        assert result.rejected_orders == ()
        assert result.end_state.cash == 49.45
    else:
        assert [(f.symbol, f.side, f.price) for f in result.fills] == [(seller, "sell", 10.5)]
        assert [(r.symbol, r.reason_code) for r in result.rejected_orders] == [(buyer, "insufficient_cash")]
        assert result.end_state.cash == 1044.46

    # Loader dictionary order and row order must not determine execution time.
    kwargs["five"] = {buyer: buy_bars.iloc[::-1], seller: sell_bars.iloc[::-1]}
    kwargs["symbols"] = (buyer, seller)
    replay = _outcome(**kwargs)
    assert replay.fills == result.fills
    assert replay.rejected_orders == result.rejected_orders
    assert replay.end_state == result.end_state
    assert replay.engine_fingerprint == result.engine_fingerprint


@pytest.mark.parametrize(("seller", "buyer"), [(_OTHER, _SYM), (_SYM, _OTHER)])
@pytest.mark.parametrize("sale_before_purchase", [False, True])
def test_volume_share_keeps_the_shared_chronological_ledger(seller, buyer, sale_before_purchase):
    """pt-v1.3 caps must not break the pt-rules-v4 cross-symbol cash order.

    With ``order_volume_ratio=1.0`` each per-order cap is at least the order
    size, so the volume-share path must produce exactly the all-or-none
    outcome: an earlier buy still cannot spend a later sale's proceeds, and a
    sale that happens first can fund a later buy. The fingerprint must still
    differ because the fill model and ratio are part of the v1.3 tuple.
    """
    labels = _session_labels()
    sale_label = labels[0] if sale_before_purchase else labels[-1]
    purchase_label = labels[-1] if sale_before_purchase else labels[0]
    prices = {label: 10.0 for label in labels}
    prices[sale_label] = 10.6
    sell_bars = _intraday(_DAY, prices)
    buy_bars = _flat_5m(_DAY, 10.0)
    buy_bars.loc[buy_bars.index < pd.Timestamp(f"{_DAY} {purchase_label}"), "volume"] = 0
    daily = {symbol: _daily([(_PREV, 10.0), (_DAY, 10.0)]) for symbol in (seller, buyer)}
    kwargs = dict(
        orders=[_sell(limit=10.5, symbol=seller), _buy(limit=10.5, symbol=buyer)],
        cash=0.0, positions=[{"symbol": seller, "qty": 100, "avg_cost": 10.0}],
        daily=daily, five={seller: sell_bars, buyer: buy_bars}, symbols=(seller, buyer),
    )
    baseline = _outcome(**kwargs)
    result = _outcome(
        **kwargs, fill_model="volume_share", order_volume_ratio=1.0)
    assert result.error is None
    assert result.fills == baseline.fills
    assert result.rejected_orders == baseline.rejected_orders
    assert result.canceled_orders == baseline.canceled_orders
    assert result.end_state == baseline.end_state
    assert result.engine_fingerprint != baseline.engine_fingerprint

    # Loader dictionary order and row order must not determine execution time.
    kwargs["five"] = {buyer: buy_bars.iloc[::-1], seller: sell_bars.iloc[::-1]}
    kwargs["symbols"] = (buyer, seller)
    replay = _outcome(**kwargs, fill_model="volume_share", order_volume_ratio=1.0)
    assert replay.fills == result.fills
    assert replay.rejected_orders == result.rejected_orders
    assert replay.end_state == result.end_state
    assert replay.engine_fingerprint == result.engine_fingerprint


@pytest.mark.parametrize(("seller", "buyer"), [(_OTHER, _SYM), (_SYM, _OTHER)])
@pytest.mark.parametrize("buy_first", [False, True])
def test_same_timestamp_uses_submission_order_across_symbols(seller, buyer, buy_first):
    daily = {symbol: _daily([(_PREV, 10.0), (_DAY, 10.0)]) for symbol in (seller, buyer)}
    orders = [_sell(symbol=seller), _buy(symbol=buyer)]
    if buy_first:
        orders.reverse()
    result = _outcome(
        orders=orders, cash=20.0, positions=[{"symbol": seller, "qty": 100, "avg_cost": 10.0}],
        daily=daily, five={seller: _flat_5m(_DAY, 10.0), buyer: _flat_5m(_DAY, 10.0)},
        symbols=(seller, buyer),
    )
    assert result.error is None
    expected = [(seller, "sell")] if buy_first else [(seller, "sell"), (buyer, "buy")]
    assert [(f.symbol, f.side) for f in result.fills] == expected
    assert [(r.symbol, r.reason_code) for r in result.rejected_orders] == (
        [(buyer, "insufficient_cash")] if buy_first else []
    )
    assert result.end_state.cash == (1014.49 if buy_first else 9.48)


def test_market_buy_fills_at_the_first_continuous_bar() -> None:
    outcome = _outcome(orders=[_buy()])

    assert outcome.error is None
    assert [(f.side, f.qty, f.price, f.fee) for f in outcome.fills] == [("buy", 100.0, 10.00, 5.01)]
    assert outcome.rejected_orders == ()
    assert outcome.canceled_orders == ()
    assert outcome.end_state.cash == 98994.99
    assert outcome.end_state.positions[0].avg_cost == 10.00
    assert outcome.events == ()
    assert outcome.nav_series[0].nav == 100014.99


def test_market_sell_fills_at_the_first_continuous_bar() -> None:
    outcome = _outcome(orders=[_sell()], positions=[{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}])

    assert outcome.error is None
    assert [(f.side, f.qty, f.price, f.fee) for f in outcome.fills] == [("sell", 100.0, 10.00, 5.51)]
    assert outcome.end_state.cash == 100994.49
    assert outcome.end_state.positions == ()
    assert outcome.canceled_orders == ()


@pytest.mark.parametrize(("limit", "expected"), [(10.50, 10.00), (10.10, 10.00), (10.00, None), (9.90, None)])
def test_buy_limit_fills_at_the_first_marketable_bar(limit: float, expected: float | None) -> None:
    outcome = _outcome(orders=[_buy(limit=limit)])

    if expected is not None:
        assert [(f.side, f.price) for f in outcome.fills] == [("buy", expected)]
        assert outcome.rejected_orders == ()
        assert outcome.canceled_orders == ()
        return
    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert [(c.reason_code, c.detail) for c in outcome.canceled_orders] == [
        (CANCELED_REASON_CODE, "unfilled day order canceled at session end")
    ]


@pytest.mark.parametrize(("limit", "expected"), [(10.00, 10.00), (10.10, 10.10), (10.20, None), (10.30, None)])
def test_sell_limit_fills_at_the_first_marketable_bar(limit: float, expected: float | None) -> None:
    outcome = _outcome(orders=[_sell(limit=limit)], positions=[{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}])

    if expected is not None:
        assert [(f.side, f.price) for f in outcome.fills] == [("sell", expected)]
        assert outcome.rejected_orders == ()
        assert outcome.canceled_orders == ()
        return
    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert [(c.reason_code, c.detail) for c in outcome.canceled_orders] == [
        (CANCELED_REASON_CODE, "unfilled day order canceled at session end")
    ]


def test_path_model_changes_only_the_first_bar_marketable_price() -> None:
    market_data, _ = _cn_a_data(five={_SYM: _dispersed_5m()})
    median = _outcome(orders=[_buy(limit=10.15)], market_data=market_data)
    close = _outcome(orders=[_buy(limit=10.15)], market_data=market_data, path_model="bar_close")

    assert [f.price for f in median.fills] == [10.10]
    assert median.rejected_orders == ()
    assert [f.price for f in close.fills] == [10.15]
    assert close.rejected_orders == ()
    assert close.canceled_orders == ()
    assert median.engine_fingerprint != close.engine_fingerprint


@pytest.mark.parametrize("path_model", ["bar_median", "bar_close"])
def test_fill_price_equals_the_first_bar_reference_under_both_path_models(path_model: str) -> None:
    market_data, _ = _cn_a_data(five={_SYM: _dispersed_5m()})
    expected = 10.20 if path_model == "bar_close" else 10.10

    outcome = _outcome(orders=[_buy(), _buy(qty=200)], market_data=market_data, path_model=path_model, cash=1000000.0)

    assert [f.price for f in outcome.fills] == [expected, expected]
    assert outcome.canceled_orders == ()
    assert outcome.engine_fingerprint == state_hash.engine_fingerprint(
        interval="5m", path_model=path_model, fill_model="all_or_none", bar_fingerprint=market_data.bar_fingerprint
    )


def test_insufficient_cash_rejects_and_cancels() -> None:
    outcome = _outcome(orders=[_buy()], cash=500.0)

    assert outcome.fills == ()
    assert [r.reason_code for r in outcome.rejected_orders] == ["insufficient_cash"]
    assert "1005.01" in outcome.rejected_orders[0].detail
    assert len(outcome.canceled_orders) == 1
    assert outcome.canceled_orders[0].detail == "rejected: insufficient_cash"
    assert outcome.end_state.cash == 500.0


def test_insufficient_position_rejects_and_cancels() -> None:
    outcome = _outcome(orders=[_sell(qty=200)], positions=[{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}])

    assert outcome.fills == ()
    assert [r.reason_code for r in outcome.rejected_orders] == ["insufficient_position"]
    assert [c.reason_code for c in outcome.canceled_orders] == [CANCELED_REASON_CODE]
    assert outcome.end_state.positions[0].qty == 100


def test_lot_size_rejects_and_cancels() -> None:
    outcome = _outcome(orders=[_buy(qty=150)])

    assert outcome.fills == ()
    assert [r.reason_code for r in outcome.rejected_orders] == ["lot_size"]
    assert len(outcome.canceled_orders) == 1


@pytest.mark.parametrize("limit,prices", [(11.0, [11.5]), (10.99, [11.5, 10.99])])
def test_new_listing_band_checks_each_execution_price(limit: float, prices: list[float]) -> None:
    bars = _flat_5m(_DAY, 10.2)
    bars.loc[pd.Timestamp(f"{_DAY} 09:35"), ["open", "high", "low", "close"]] = 11.5
    outcome = _outcome(orders=[_buy(), _buy(limit=limit)], five={_SYM: bars})
    assert outcome.error is None
    assert [fill.price for fill in outcome.fills] == prices
    assert [order.detail for order in outcome.canceled_orders] == (
        ["unfilled day order canceled at session end"] if limit == 11.0 else []
    )
    assert sum("estimated limit" in warning for warning in outcome.warnings) == 1


def test_limit_up_buy_cancels_with_a_price_limit_event() -> None:
    daily = {_SYM: _daily([(_PREV, 10.00), (_DAY, 11.00)])}
    five = {_SYM: _flat_5m(_DAY, 11.00)}
    outcome = _outcome(orders=[_buy()], daily=daily, five=five)

    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert [(e.symbol, e.event_type) for e in outcome.events] == [(_SYM, "price_limit")]
    assert "up limit 11.00" in outcome.events[0].detail
    assert len(outcome.canceled_orders) == 1
    assert "limit_up" in outcome.canceled_orders[0].detail


def test_limit_down_sell_cancels_with_a_price_limit_event() -> None:
    daily = {_SYM: _daily([(_PREV, 10.00), (_DAY, 9.00)])}
    five = {_SYM: _flat_5m(_DAY, 9.00)}
    outcome = _outcome(
        orders=[_sell()], daily=daily, five=five, positions=[{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}]
    )

    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert [(e.symbol, e.event_type) for e in outcome.events] == [(_SYM, "price_limit")]
    assert len(outcome.canceled_orders) == 1
    assert "limit_down" in outcome.canceled_orders[0].detail


@pytest.mark.parametrize("side,blocked,later", [("buy", 11.0, 10.2), ("sell", 9.0, 9.8)])
def test_price_limit_canceled_market_order_never_revives(side, blocked, later) -> None:
    labels = _session_labels()
    prices = {label: later for label in labels}
    prices[labels[0]] = blocked
    daily = {_SYM: _daily([(_PREV, 10.0), (_DAY, later)])}
    five = {_SYM: _intraday(_DAY, prices)}
    positions = [{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}] if side == "sell" else []
    outcome = _outcome(orders=[{"symbol": _SYM, "side": side, "qty": 100}],
                       positions=positions, daily=daily, five=five)
    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert len(outcome.canceled_orders) == 1
    expected_reason = "limit_up" if side == "buy" else "limit_down"
    assert expected_reason in outcome.canceled_orders[0].detail
    assert [event.event_type for event in outcome.events] == ["price_limit"]
    assert outcome.end_state.cash == 100000.0
    assert len(outcome.end_state.positions) == len(positions)
    if positions:
        assert outcome.end_state.positions[0].qty == 100


@pytest.mark.parametrize("side,price", [("buy", 9.0), ("sell", 11.0)])
def test_opposite_side_of_price_limit_can_fill(side, price):
    daily = {_SYM: _daily([(_PREV, 10.0), (_DAY, price)])}
    positions = [{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}] if side == "sell" else []
    outcome = _outcome(orders=[{"symbol": _SYM, "side": side, "qty": 100}],
                       positions=positions, daily=daily, five={_SYM: _flat_5m(_DAY, price)})
    assert len(outcome.fills) == 1
    assert outcome.fills[0].price == price
    assert outcome.rejected_orders == ()
    assert outcome.canceled_orders == ()


def test_price_limit_blocked_limit_order_expires_without_rejection() -> None:
    daily = {_SYM: _daily([(_PREV, 10.0), (_DAY, 11.0)])}
    five = {_SYM: _flat_5m(_DAY, 11.0)}
    # The first bar reference is better than this limit but is itself at the
    # exchange ceiling, so the limit cannot fill and must remain resting.
    outcome = _outcome(orders=[_buy(limit=11.1)], daily=daily, five=five)
    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert len(outcome.canceled_orders) == 1
    assert outcome.canceled_orders[0].detail == "unfilled day order canceled at session end"


def test_price_limit_cancellation_reaches_the_wire_and_replays_identically():
    labels = _session_labels()
    prices = {label: 10.2 for label in labels}
    prices[labels[0]] = 11.0
    daily = {_SYM: _daily([(_PREV, 10.0), (_DAY, 10.2)])}
    five = {_SYM: _intraday(_DAY, prices)}
    loader = FakeLoader(daily, five)
    payload = {
        "account_id": "pa_cancel", "market": "cn_a",
        "account_state": {"cash": 100000.0, "positions": []},
        "orders": [_buy()], "from_date": _DAY, "to_date": _DAY,
        "fee_model": dict(_FEE_MODEL), "interval": "5m",
    }
    kwargs = {"loader": loader, "ch_client": FakeChClient(),
              "calendar_client": FakeCalendarClient(frozenset({_DAY})), "limits_client": None}
    first = simulate(payload, **kwargs)
    assert first == simulate(payload, **kwargs)
    result = json.loads(first)
    assert validate_payload(result, load_contract_schema(version="pt-v1.2")) == []
    assert result["schema_version"] == "pt-v1.2"
    assert result["fills"] == result["rejected_orders"] == []
    assert len(result["canceled_orders"]) == 1
    assert result["canceled_orders"][0]["reason_code"] == CANCELED_REASON_CODE
    assert "limit_up" in result["canceled_orders"][0]["detail"]
    assert [event["event_type"] for event in result["events"]] == ["price_limit"]
    assert result["end_state"] == payload["account_state"]
    assert result["engine_fingerprint"] != state_hash.engine_fingerprint(
        interval="5m", bar_fingerprint=_market_data(daily, five).bar_fingerprint,
        rules_version="pt-rules-v2")


def test_halted_symbol_rejects_suspended_and_its_position_is_untouched() -> None:
    daily = {
        _SYM: _daily([(_PREV, 10.00), (_DAY, 10.20)]),
        _OTHER: _daily([(_PREV, 20.00)]),
    }
    five = {_SYM: _normal_5m()}
    market_data, _ = _cn_a_data(daily=daily, five=five, symbols=(_SYM, _OTHER))
    outcome = _outcome(
        orders=[_buy(symbol=_OTHER)],
        market_data=market_data,
        positions=[{"symbol": _OTHER, "qty": 100, "avg_cost": 20.0}],
    )

    assert outcome.fills == ()
    assert [(r.symbol, r.reason_code) for r in outcome.rejected_orders] == [(_OTHER, "suspended")]
    assert [(e.symbol, e.event_type) for e in outcome.events] == [(_OTHER, "halted")]
    assert [(p.symbol, p.qty, p.avg_cost) for p in outcome.end_state.positions] == [(_OTHER, 100.0, 20.0)]
    assert outcome.end_state.cash == 100000.0
    assert outcome.nav_series[0].position_value == 2000.0
    assert len(outcome.canceled_orders) == 1


def test_every_order_is_terminal_and_every_failure_has_a_reason() -> None:
    orders = [
        _buy(),
        _buy(limit=9.90),
        _buy(qty=150),
        _buy(symbol="999999.SZ"),
        _sell(qty=200),
    ]
    outcome = _outcome(orders=orders, positions=[{"symbol": _SYM, "qty": 100, "avg_cost": 10.0}])

    assert len(outcome.fills) == 1
    assert len(outcome.rejected_orders) == 3
    assert all(r.reason_code in REASON_CODES for r in outcome.rejected_orders)
    assert len(outcome.canceled_orders) == 4
    assert {c.reason_code for c in outcome.canceled_orders} == {CANCELED_REASON_CODE}
    day_end = [c for c in outcome.canceled_orders
               if c.detail == "unfilled day order canceled at session end"]
    assert [(c.symbol, c.side, c.qty) for c in day_end] == [(_SYM, "buy", 100.0)]


def test_1d_mode_is_unchanged_and_never_cancels_or_events() -> None:
    daily = {_SYM: _daily([(_PREV, 10.00), (_DAY, 10.20)])}
    market_data = fetch_market_data("cn_a", [_SYM], _DAY, _DAY, loader=FakeLoader(daily), ch_client=FakeChClient())
    request = parse_request(
        {
            "account_id": "pa_5m_1d",
            "market": "cn_a",
            "account_state": {"cash": 100000.0, "positions": []},
            "orders": [_buy(limit=10.00)],
            "from_date": _DAY,
            "to_date": _DAY,
            "fee_model": dict(_FEE_MODEL),
        }
    )
    outcome = engine.match_orders(
        request, market_data=market_data, calendar_client=FakeCalendarClient(frozenset({_DAY}))
    )

    assert outcome.fills == ()
    assert outcome.rejected_orders[0].detail == "close 10.20 > limit 10.00"
    assert outcome.canceled_orders == ()
    assert outcome.events == ()
    assert market_data.interval == "1d"
    assert len(market_data.bar_fingerprint) == 64


def test_5m_request_refuses_a_daily_frame() -> None:
    daily = {_SYM: _daily([(_PREV, 10.00), (_DAY, 10.20)])}
    market_data = fetch_market_data("cn_a", [_SYM], _DAY, _DAY, loader=FakeLoader(daily), ch_client=FakeChClient())
    request = parse_request(
        {
            "account_id": "pa_5m_gate",
            "market": "cn_a",
            "account_state": {"cash": 100000.0, "positions": []},
            "orders": [_buy()],
            "from_date": _DAY,
            "to_date": _DAY,
            "fee_model": dict(_FEE_MODEL),
            "interval": "5m",
        }
    )
    outcome = engine.match_orders(
        request, market_data=market_data, calendar_client=FakeCalendarClient(frozenset({_DAY}))
    )

    assert outcome.error is not None
    assert outcome.error.code == "INVALID_REQUEST"
    assert "interval" in outcome.error.message
    assert outcome.fills == () and outcome.canceled_orders == ()


def test_late_limit_up_does_not_reject_an_earlier_fill():
    outcome = _outcome(orders=[_buy()],
        daily={_SYM: _daily([(_PREV, 10.0), (_DAY, 11.0)])},
        five={_SYM: _normal_5m(close=11.0)})
    assert len(outcome.fills) == 1
    assert outcome.fills[0].price == 10.0


def test_market_order_does_not_wait_for_limit_to_reopen():
    bars = _flat_5m(_DAY, 10.0)
    bars.loc[pd.Timestamp(f"{_DAY} 09:35"), ["open", "high", "low", "close"]] = 11.0
    outcome = _outcome(orders=[_buy()], five={_SYM: bars})
    assert outcome.fills == ()
    assert outcome.rejected_orders == ()
    assert len(outcome.canceled_orders) == 1
    assert "limit_up" in outcome.canceled_orders[0].detail


def test_zero_volume_bar_cannot_fill():
    bars = _flat_5m(_DAY, 10.2)
    stamp = pd.Timestamp(f"{_DAY} 09:35")
    bars.loc[stamp, ["open", "high", "low", "close", "volume"]] = [10, 10, 10, 10, 0]
    outcome = _outcome(orders=[_buy()], five={_SYM: bars})
    assert outcome.fills[0].price == 10.2
