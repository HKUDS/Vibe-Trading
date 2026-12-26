"""Tests for ChinaAEngine market rules.

Validates:
  - T+1 lock: can't sell shares bought today
  - No short selling
  - Price limit (涨跌停) enforcement
  - 100-share lot rounding
  - Commission structure (min ¥5, stamp tax sell-only, transfer fee)
  - Slippage
  - Price limit detection helper
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from backtest.engines.china_a import (
    ChinaAEngine,
    _bar_date,
    _order_grid,
)
from backtest.engines.composite import CompositeEngine
from backtest.models import Position
from src.paper.price_limits import CONFIG, board, daily_limit, unrestricted_sessions


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_bar(
    close: float = 15.0,
    pre_close: float | None = None,
    pct_chg: float | None = None,
    trade_date: str | None = None,
    open_: float | None = None,
) -> pd.Series:
    """Build a minimal bar Series for testing."""
    d: dict = {"close": close, "open": open_ or close}
    if pre_close is not None:
        d["pre_close"] = pre_close
    if pct_chg is not None:
        d["pct_chg"] = pct_chg
    if trade_date is not None:
        d["trade_date"] = pd.Timestamp(trade_date)
    return pd.Series(d)


def _make_engine(**overrides) -> ChinaAEngine:
    config = {"initial_cash": 1_000_000}
    config.update(overrides)
    return ChinaAEngine(config)


# ---------------------------------------------------------------------------
# can_execute: no short selling
# ---------------------------------------------------------------------------


class TestNoShortSelling:
    def test_short_blocked(self) -> None:
        engine = _make_engine()
        bar = _make_bar()
        assert engine.can_execute("000001.SZ", -1, bar) is False

    def test_long_allowed(self) -> None:
        engine = _make_engine()
        bar = _make_bar()
        assert engine.can_execute("000001.SZ", 1, bar) is True

    def test_close_allowed_when_no_position(self) -> None:
        engine = _make_engine()
        bar = _make_bar()
        assert engine.can_execute("000001.SZ", 0, bar) is True


# ---------------------------------------------------------------------------
# can_execute: T+1
# ---------------------------------------------------------------------------


class TestTPlusOne:
    def test_sell_same_day_blocked(self) -> None:
        engine = _make_engine()
        # Simulate position bought today
        engine.positions["000001.SZ"] = Position(
            symbol="000001.SZ",
            direction=1,
            entry_price=15.0,
            entry_time=pd.Timestamp("2025-06-10"),
            size=100.0,
        )
        bar = _make_bar(trade_date="2025-06-10")
        assert engine.can_execute("000001.SZ", 0, bar) is False

    def test_sell_next_day_allowed(self) -> None:
        engine = _make_engine()
        engine.positions["000001.SZ"] = Position(
            symbol="000001.SZ",
            direction=1,
            entry_price=15.0,
            entry_time=pd.Timestamp("2025-06-10"),
            size=100.0,
        )
        bar = _make_bar(trade_date="2025-06-11")
        assert engine.can_execute("000001.SZ", 0, bar) is True

    def test_sell_allowed_when_no_position(self) -> None:
        engine = _make_engine()
        bar = _make_bar(trade_date="2025-06-10")
        assert engine.can_execute("000001.SZ", 0, bar) is True


# ---------------------------------------------------------------------------
# can_execute: price limits (涨跌停)
# ---------------------------------------------------------------------------


class TestPriceLimits:

    @pytest.mark.parametrize(
        "symbol,listing,expected",
        [
            ("920001.BJ", "2020-07-24", 0),
            ("830799.BJ", "2020-07-27", 1),
            ("688001.SH", "2019-07-22", 5),
            ("300001.SZ", "2020-08-21", 0),
            ("300001.SZ", "2020-08-24", 5),
            ("600000", "2013-12-13", 0),
            ("900901.SH", "2013-12-13", 0),
            ("000001.SZ", "2013-12-13", 1),
            ("588000.SH", "2024-03-08", 0),
            ("159915.SZ", "2024-03-08", 0),
            ("510300.SH", "2024-03-08", 0),
        ],
    )
    def test_unrestricted_sessions(self, symbol: str, listing: str, expected: int) -> None:
        assert unrestricted_sessions(symbol, date.fromisoformat(listing)) == expected

    @pytest.mark.parametrize(
        "symbol,listing,session,previous,opening,allowed",
        [
            ("688001.SH", "2024-03-08", 2, 10, 13.1, True),
            ("688001.SH", "2024-03-01", 7, 10, 13.1, False),
            ("300001.SZ", "2020-08-24", 5, 10, 13.1, True),
            ("300001.SZ", "2020-08-24", 6, 10, 13.1, False),
            ("600001.SH", "2023-04-07", 2, 10, 11.5, False),
            ("600001.SH", "2023-04-10", 2, 10, 11.5, True),
            ("000001.SZ", "2023-04-10", 2, 10.05, 11.06, False),
            ("000001.SZ", "2023-04-10", 2, 10, 11.09, False),
            ("000001.SZ", "2023-04-10", 2, 10, 11.10, False),
            ("000001.SZ", "2023-04-10", 2, 10, 11, False),
            ("588000.SH", "2024-03-08", 2, 10, 13.1, False),
        ],
    )
    def test_new_listing_buy(
        self, symbol: str, listing: str, session: int, previous: float, opening: float, allowed: bool
    ) -> None:
        engine = _make_engine()
        dates = pd.bdate_range(listing, periods=session)
        bars = pd.DataFrame({"open": previous, "close": previous}, index=dates, dtype=float)
        bars.loc[dates[-1], ["open", "high", "low", "close"]] = [opening, 15, 6, 14]
        weights = pd.DataFrame({symbol: 0.0}, index=dates)
        weights.loc[dates[-1], symbol] = 0.5
        close = pd.DataFrame({symbol: bars["close"]})
        engine._execute_bars(dates, {symbol: bars}, close, weights, [symbol])
        assert any(fill.action == "open" for fill in engine.fill_records) is allowed

    @pytest.mark.parametrize("warmup,allowed", [(0, True), (5, False)])
    def test_composite_first_evaluated_open(self, warmup: int, allowed: bool) -> None:
        symbol, other = "688001.SH", "RELIANCE.NS"
        codes = [symbol, other]
        engine = CompositeEngine({"initial_cash": 1000000}, codes)
        history = pd.bdate_range(end="2024-03-11", periods=max(2, warmup + 1))
        dates = history[warmup:]
        bars = pd.DataFrame({"open": 10.0, "close": 10.0, "pre_close": 10.0}, index=history)
        bars.loc[dates[-1], "open"] = 13.1
        frames = {symbol: bars, other: bars.loc[dates]}
        close = pd.DataFrame(10.0, index=dates, columns=codes)
        weights = pd.DataFrame(0.0, index=dates, columns=codes)
        weights.loc[dates[-1], symbol] = 0.5
        engine._execute_bars(dates, frames, close, weights, codes)
        assert [fill.symbol for fill in engine.fill_records if fill.action == "open"] == (
            [symbol] if allowed else []
        )
        assert not engine.can_execute(symbol, 1, bars.iloc[-1])

    def test_third_session_sell_counts_distinct_days(self) -> None:
        symbol = "688001.SH"
        engine = _make_engine()
        dates = pd.to_datetime([f"2024-03-08 {hour}:00" for hour in range(10, 15)] + [
            "2024-03-11 10:00", "2024-03-12 10:00", "2024-03-13 10:00"
        ])
        bars = pd.DataFrame({"open": 10.0, "close": 10.0}, index=dates)
        bars.loc[dates[-2], "open"] = 7.0
        close = pd.DataFrame({symbol: bars["close"]})
        weights = pd.DataFrame({symbol: 0.0}, index=dates)
        weights.loc[dates[-3], symbol] = 0.5
        engine._execute_bars(dates, {symbol: bars}, close, weights, [symbol])
        assert [fill.timestamp for fill in engine.fill_records if fill.action == "close"] == [dates[-2]]

    @pytest.mark.parametrize("symbol", ["300059.SZ", "302132.SZ"])
    @pytest.mark.parametrize(
        "day,direction,inside,boundary",
        [
            ("2020-08-21", 1, 10.99, 11.0),
            ("2020-08-21", 0, 9.01, 9.0),
            ("2020-08-24", 1, 11.99, 12.0),
            ("2020-08-24", 0, 8.01, 8.0),
        ],
    )
    def test_chinext_execution(
        self, symbol: str, day: str, direction: int, inside: float, boundary: float
    ) -> None:
        engine = _make_engine(slippage=0)
        engine.positions[symbol] = Position(
            symbol,
            1,
            10.0,
            pd.Timestamp(day) - pd.Timedelta(days=1),
            100.0,
        )
        assert (
            engine.can_execute(
                symbol, direction, _make_bar(inside, 10.0, trade_date=day)
            )
            is True
        )
        assert (
            engine.can_execute(
                symbol, direction, _make_bar(boundary, 10.0, trade_date=day)
            )
            is False
        )

    @pytest.mark.parametrize("price,fills", [(11.5, [11.5]), (12.0, [])])
    def test_chinext_etf_buy(self, price: float, fills: list[float]) -> None:
        engine = _make_engine(slippage=0)
        day = pd.Timestamp("2026-12-24")
        bars = pd.DataFrame([_make_bar(price, 10, trade_date="2026-12-24")], index=[day])
        engine._rebalance("159781.SZ", 0.1, bars, day, 1_000_000)
        assert [position.entry_price for position in engine.positions.values()] == fills

    @pytest.mark.parametrize("symbol,limit", [
        ("301269.SZ", 0.20), ("689009.SH", 0.20),
        ("430047.BJ", 0.30), ("920002.BJ", 0.30),
    ])
    @pytest.mark.parametrize("direction", [0, 1])
    def test_new_board_codes_enforce_both_sides_of_band(self, symbol, limit, direction):
        engine = _make_engine(slippage=0)
        engine.positions[symbol] = Position(
            symbol, 1, 100.0, pd.Timestamp("2025-06-09"), 100.0,
        )
        sign = 1 if direction == 1 else -1
        inside = _make_bar(close=100 * (1 + sign * (limit - 0.01)),
                           pre_close=100, trade_date="2025-06-10")
        boundary = _make_bar(close=100 * (1 + sign * limit),
                             pre_close=100, trade_date="2025-06-10")
        assert engine.can_execute(symbol, direction, inside) is True
        assert engine.can_execute(symbol, direction, boundary) is False

    def test_limit_up_buy_blocked(self) -> None:
        """Mainboard +10% limit-up: can't buy."""
        engine = _make_engine()
        bar = _make_bar(close=16.5, pre_close=15.0)  # +10%
        assert engine.can_execute("000001.SZ", 1, bar) is False

    def test_limit_down_sell_blocked(self) -> None:
        """Mainboard -10% limit-down: can't sell."""
        engine = _make_engine()
        engine.positions["000001.SZ"] = Position(
            "000001.SZ", 1, 15.0, pd.Timestamp("2025-06-09"), 100.0,
        )
        bar = _make_bar(close=13.5, pre_close=15.0, trade_date="2025-06-10")
        assert engine.can_execute("000001.SZ", 0, bar) is False

    def test_within_limit_allowed(self) -> None:
        engine = _make_engine()
        bar = _make_bar(close=15.5, pre_close=15.0)  # +3.3%
        assert engine.can_execute("000001.SZ", 1, bar) is True

    def test_pct_chg_field_used(self) -> None:
        """pct_chg in percentage points (tushare format)."""
        engine = _make_engine()
        bar = _make_bar(pct_chg=10.0)  # 10% in tushare = +0.10
        assert engine.can_execute("000001.SZ", 1, bar) is False

    def test_chinext_20pct_limit(self) -> None:
        """ChiNext (300xxx) has ±20% limit."""
        engine = _make_engine()
        bar = _make_bar(close=18.0, pre_close=15.0)  # +20%
        assert engine.can_execute("300750.SZ", 1, bar) is False

    def test_chinext_within_limit(self) -> None:
        engine = _make_engine()
        bar = _make_bar(close=17.0, pre_close=15.0)  # +13.3%
        assert engine.can_execute("300750.SZ", 1, bar) is True


# ---------------------------------------------------------------------------
# round_size: 100-share lots
# ---------------------------------------------------------------------------


class TestRoundSize:
    def test_exact_lots(self) -> None:
        engine = _make_engine()
        assert engine.round_size(300.0, 15.0) == 300

    def test_rounds_down(self) -> None:
        engine = _make_engine()
        assert engine.round_size(350.0, 15.0) == 300
        assert engine.round_size(199.0, 15.0) == 100
        assert engine.round_size(99.0, 15.0) == 0

    def test_zero_size(self) -> None:
        engine = _make_engine()
        assert engine.round_size(0.0, 15.0) == 0

    def test_negative_clamps_to_zero(self) -> None:
        engine = _make_engine()
        assert engine.round_size(-50.0, 15.0) == 0


# ---------------------------------------------------------------------------
# calc_commission: fee structure
# ---------------------------------------------------------------------------


class TestCommission:
    def test_minimum_commission(self) -> None:
        """Small trades hit the ¥5 minimum."""
        engine = _make_engine()
        # 100 shares × ¥3 = ¥300 notional → 0.025% = ¥0.075 → min ¥5
        comm = engine.calc_commission(100, 3.0, 1, is_open=True)
        assert comm >= 5.0

    def test_buy_no_stamp_tax(self) -> None:
        """Buy side: no stamp tax."""
        engine = _make_engine()
        comm_buy = engine.calc_commission(1000, 15.0, 1, is_open=True)
        comm_sell = engine.calc_commission(1000, 15.0, 1, is_open=False)
        # Sell has stamp tax, buy doesn't → sell > buy
        assert comm_sell > comm_buy

    def test_stamp_tax_sell_only(self) -> None:
        """Stamp tax: 0.05% on sell side only."""
        engine = _make_engine()
        size, price = 10000, 15.0
        notional = size * price  # 150,000
        comm_sell = engine.calc_commission(size, price, 1, is_open=False)
        # Stamp tax portion = 150000 × 0.0005 = ¥75
        stamp_portion = notional * engine.stamp_tax
        assert stamp_portion == pytest.approx(75.0, abs=0.01)
        # Sell commission includes stamp tax
        comm_buy = engine.calc_commission(size, price, 1, is_open=True)
        assert comm_sell - comm_buy == pytest.approx(stamp_portion, abs=0.1)

    def test_leverage_forced_one(self) -> None:
        """A-share engine forces leverage=1."""
        engine = _make_engine(leverage=10.0)
        assert engine.default_leverage == 1.0


# ---------------------------------------------------------------------------
# apply_slippage
# ---------------------------------------------------------------------------


class TestSlippage:
    def test_buy_slippage_increases_price(self) -> None:
        engine = _make_engine()
        assert engine.apply_slippage(100.0, 1) > 100.0

    def test_sell_slippage_decreases_price(self) -> None:
        engine = _make_engine()
        assert engine.apply_slippage(100.0, -1) < 100.0

    def test_custom_slippage_rate(self) -> None:
        engine = _make_engine(slippage=0.005)
        assert engine.apply_slippage(100.0, 1) == pytest.approx(100.5)


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


class TestPriceLimit:

    @pytest.mark.parametrize(
        "symbol, before, expected",
        [
            ("000001.SZ", 0.10, 0.10),  # Mainboard
            ("600519.SH", 0.10, 0.10),
            ("300750.SZ", 0.10, 0.20),  # ChiNext
            ("688001.SH", 0.20, 0.20),  # STAR Market
            ("830799.BJ", 0.30, 0.30),  # Beijing
            ("301269.SZ", 0.10, 0.20),  # ChiNext 301 segment
            ("302132.SZ", 0.10, 0.20),  # ChiNext 302 segment
            ("689009.SH", 0.20, 0.20),  # STAR Market CDR
            ("430047.BJ", 0.30, 0.30),  # Beijing legacy 43 segment
            ("920002.BJ", 0.30, 0.30),  # Beijing current 920 segment
            ("002594.SZ", 0.10, 0.10),  # SZSE main board
            ("900901.SH", 0.10, 0.10),  # SSE B-share stays on the default band
        ],
    )
    def test_price_limits(self, symbol: str, before: float, expected: float) -> None:
        assert daily_limit(symbol, None) == Decimal(str(expected))
        assert daily_limit(symbol, date(2020, 8, 21)) == Decimal(str(before))
        assert daily_limit(symbol, date(2020, 8, 24)) == Decimal(str(expected))

    @pytest.mark.parametrize(
        "symbol,expected",
        [
            ("588000", "0.20"),
            ("589000", "0.20"),
            ("587000", "0.20"),
            ("506000", "0.20"),
            ("159915", "0.20"),
            ("159781", "0.20"),
            ("160223", "0.20"),
            ("510300", "0.10"),
            ("159919", "0.10"),
            ("501075", "0.10"),
        ],
    )
    def test_fund_limits(self, symbol: str, expected: str) -> None:
        assert daily_limit(symbol, date(2026, 12, 24)) == Decimal(expected)

    def test_chinext_fund_codes(self) -> None:
        codes = CONFIG["chinext_etfs"]
        assert codes and len(codes) == len(set(codes))
        assert all(
            len(code) == 6 and code.isdigit() and code.startswith(("15", "16"))
            for code in codes
        )

    @pytest.mark.parametrize("day", [None, "NaT"])
    def test_missing_day_uses_latest_band(self, day: str | None) -> None:
        engine = _make_engine(slippage=0)
        assert engine.can_execute("302132", 1, _make_bar(11.5, 10, trade_date=day))
        assert not engine.can_execute("302132", 1, _make_bar(12, 10, trade_date=day))

    def test_before_first_rule_does_not_block(self) -> None:
        engine = _make_engine(slippage=0)
        assert engine.can_execute("830799.BJ", 1, _make_bar(13, 10, trade_date="2020-07-24"))
        assert not engine.can_execute("830799.BJ", 1, _make_bar(13, 10, trade_date="2020-07-27"))

    @pytest.mark.parametrize(
        "symbol, is_st, previous, effective, before, after",
        [
            ("600519", False, "1996-12-13", "1996-12-16", None, "0.10"),
            ("300001", False, "2009-10-29", "2009-10-30", None, "0.10"),
            ("302132", False, "2020-08-21", "2020-08-24", "0.10", "0.20"),
            ("688001", False, "2019-07-19", "2019-07-22", None, "0.20"),
            ("830799", False, "2020-07-24", "2020-07-27", None, "0.30"),
            ("510300", False, "1996-12-13", "1996-12-16", None, "0.10"),
            ("588000", False, "1996-12-13", "1996-12-16", None, "0.10"),
            ("588000", False, "2020-08-20", "2020-08-21", "0.10", "0.20"),
            ("159915", False, "1996-12-13", "1996-12-16", None, "0.10"),
            ("159915", False, "2020-08-21", "2020-08-24", "0.10", "0.20"),
            ("600519", True, "1998-04-21", "1998-04-22", "0.10", "0.05"),
            ("600519", True, "2026-07-03", "2026-07-06", "0.05", "0.10"),
            ("300001", True, "2009-10-29", "2009-10-30", None, "0.05"),
            ("300001", True, "2020-08-21", "2020-08-24", "0.05", "0.20"),
        ],
    )
    def test_dated_limits(
        self, symbol: str, is_st: bool, previous: str, effective: str, before: str | None, after: str
    ) -> None:
        expected = Decimal(before) if before is not None else None
        assert daily_limit(symbol, date.fromisoformat(previous), is_st=is_st) == expected
        assert daily_limit(symbol, date.fromisoformat(effective), is_st=is_st) == Decimal(after)

    @pytest.mark.parametrize(
        "symbol, expected, grid",
        [
            ("600519.SH", "main", (100, 100)),
            ("302132", "chinext", (100, 100)),
            ("688001.SH", "star", (200, 1)),
            ("689009", "star", (200, 1)),
            ("430047", "bse", (100, 1)),
            ("830799.BJ", "bse", (100, 1)),
            ("920002", "bse", (100, 1)),
            ("83079", "main", (100, 100)),
            ("510300.SH", "etf", (100, 100)),
            ("159919", "etf", (100, 100)),
            ("160223", "chinext_etf", (100, 100)),
            ("180001", "etf", (100, 100)),
            ("588000.SH", "star_etf", (100, 100)),
            ("159915.SZ", "chinext_etf", (100, 100)),
        ],
    )
    def test_board_grid(self, symbol: str, expected: str, grid: tuple[int, int]) -> None:
        assert board(symbol) == expected
        assert _order_grid(symbol) == grid


class TestBarDate:
    def test_from_trade_date_col(self) -> None:
        bar = _make_bar(trade_date="2025-06-10")
        assert _bar_date(bar) == pd.Timestamp("2025-06-10").date()

    def test_from_index_name(self) -> None:
        bar = pd.Series({"close": 15.0}, name=pd.Timestamp("2025-06-10"))
        assert _bar_date(bar) == pd.Timestamp("2025-06-10").date()

    @pytest.mark.parametrize("value", [20250610, 20250610.0])
    def test_from_numeric_date(self, value: float) -> None:
        bar = pd.Series({"trade_date": value, "close": 15.0}, dtype=object, name=pd.Timestamp("2025-06-10"))
        assert _bar_date(bar) == date(2025, 6, 10)

    def test_none_when_no_date(self) -> None:
        bar = pd.Series({"close": 15.0})
        assert _bar_date(bar) is None
