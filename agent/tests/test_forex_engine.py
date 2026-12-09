"""Tests for ForexEngine market rules.

Validates:
  - 24x5: no restrictions on direction or timing
  - Zero explicit commission (cost via spread)
  - Spread-based slippage
  - Micro-lot rounding (1000 units)
  - Swap (overnight rollover)
  - Symbol normalization
  - Pip value detection
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.engines.forex import (
    ForexEngine,
    _lot_units,
    _METAL_SPECS,
    _normalize_symbol,
    _pip_value,
    _SPREAD_PIPS,
    STANDARD_LOT,
)
from backtest.engines._market_hooks import _SWAP_LONG
from backtest.models import Position


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_bar(close: float = 1.1050, open_: float | None = None) -> pd.Series:
    return pd.Series({"close": close, "open": open_ or close})


def _make_engine(**overrides) -> ForexEngine:
    config = {"initial_cash": 100_000}
    config.update(overrides)
    return ForexEngine(config)


# ---------------------------------------------------------------------------
# Symbol normalization
# ---------------------------------------------------------------------------


class TestNormalize:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("EUR/USD", "EUR/USD"),
            ("EURUSD", "EUR/USD"),
            ("EURUSD.FX", "EUR/USD"),
            ("gbpjpy", "GBP/JPY"),
            ("usd/jpy", "USD/JPY"),
            ("EURUSD=X", "EUR/USD"),
            ("usdjpy=x", "USD/JPY"),
            ("XAUUSD=X", "XAU/USD"),
            ("JPY=X", "USD/JPY"),
            ("  eurusd.fx  ", "EUR/USD"),
        ],
    )
    def test_normalize(self, raw: str, expected: str) -> None:
        assert _normalize_symbol(raw) == expected


# ---------------------------------------------------------------------------
# Pip values
# ---------------------------------------------------------------------------


class TestPipValue:
    def test_eurusd(self) -> None:
        assert _pip_value("EUR/USD") == 0.0001

    def test_usdjpy(self) -> None:
        assert _pip_value("USD/JPY") == 0.01

    def test_gbpjpy(self) -> None:
        assert _pip_value("GBP/JPY") == 0.01

    def test_audusd(self) -> None:
        assert _pip_value("AUD/USD") == 0.0001


# ---------------------------------------------------------------------------
# can_execute: always allowed
# ---------------------------------------------------------------------------


class TestCanExecute:
    def test_long_allowed(self) -> None:
        engine = _make_engine()
        assert engine.can_execute("EUR/USD", 1, _make_bar()) is True

    def test_short_allowed(self) -> None:
        engine = _make_engine()
        assert engine.can_execute("EUR/USD", -1, _make_bar()) is True

    def test_close_allowed(self) -> None:
        engine = _make_engine()
        assert engine.can_execute("EUR/USD", 0, _make_bar()) is True


# ---------------------------------------------------------------------------
# round_size: micro-lot (1000 units)
# ---------------------------------------------------------------------------


class TestRoundSize:
    def test_rounds_to_micro_lot(self) -> None:
        engine = _make_engine()
        assert engine.round_size(15500.0, 1.1) == 15000

    def test_exact_lot(self) -> None:
        engine = _make_engine()
        assert engine.round_size(100000.0, 1.1) == 100000

    def test_less_than_micro_is_zero(self) -> None:
        engine = _make_engine()
        assert engine.round_size(999.0, 1.1) == 0

    def test_negative_clamps(self) -> None:
        engine = _make_engine()
        assert engine.round_size(-5000.0, 1.1) == 0


# ---------------------------------------------------------------------------
# Commission: zero (cost in spread)
# ---------------------------------------------------------------------------


class TestCommission:
    def test_zero_commission(self) -> None:
        engine = _make_engine()
        assert engine.calc_commission(100000, 1.1, 1, is_open=True) == 0.0

    def test_zero_on_close(self) -> None:
        engine = _make_engine()
        assert engine.calc_commission(100000, 1.1, -1, is_open=False) == 0.0


# ---------------------------------------------------------------------------
# Slippage: half-spread + extra
# ---------------------------------------------------------------------------


class TestSlippage:
    def test_buy_increases_price(self) -> None:
        engine = _make_engine()
        engine._active_symbol = "EUR/USD"
        assert engine.apply_slippage(1.1050, 1) > 1.1050

    def test_sell_decreases_price(self) -> None:
        engine = _make_engine()
        engine._active_symbol = "EUR/USD"
        assert engine.apply_slippage(1.1050, -1) < 1.1050

    def test_symbol_aware_spread(self) -> None:
        """EUR/USD has 1.0 pip spread; half = 0.5 pip + 0.3 slippage."""
        engine = _make_engine(slippage_pips=0.0)  # no extra slippage
        slipped = engine.apply_slippage_for_symbol("EUR/USD", 1.1050, 1)
        pip = 0.0001
        expected = 1.1050 + 0.5 * pip  # half spread
        assert slipped == pytest.approx(expected)

    def test_jpy_pair_pip(self) -> None:
        """JPY pairs have pip = 0.01."""
        engine = _make_engine(slippage_pips=0.0)
        slipped = engine.apply_slippage_for_symbol("USD/JPY", 150.00, 1)
        pip = 0.01
        expected = 150.00 + 0.5 * pip  # half of 1.0 pip spread
        assert slipped == pytest.approx(expected)

    def test_yahoo_notation_uses_pair_spread(self) -> None:
        """USDJPY=X is USD/JPY: it gets the 1.0 pip spread, not the 2.0 default."""
        engine = _make_engine(slippage_pips=0.0)
        slipped = engine.apply_slippage_for_symbol("USDJPY=X", 150.00, 1)
        assert slipped == pytest.approx(150.00 + 0.5 * 0.01)


# ---------------------------------------------------------------------------
# Swap (overnight rollover)
# ---------------------------------------------------------------------------


class TestSwap:
    def test_swap_applied_once_per_day(self) -> None:
        engine = _make_engine()
        engine.positions["EUR/USD"] = Position(
            symbol="EUR/USD", direction=1, entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        initial_capital = engine.capital
        ts = pd.Timestamp("2025-06-10 17:00")
        engine.on_bar("EUR/USD", _make_bar(), ts)
        # Long EUR/USD swap is negative → capital decreases
        swap = _SWAP_LONG.get("EUR/USD", 0)
        expected = initial_capital + 1.0 * swap  # 1 standard lot
        assert engine.capital == pytest.approx(expected, abs=0.1)

    def test_swap_uses_pair_rate_for_yahoo_notation(self) -> None:
        """EURUSD=X is charged the EUR/USD swap rate, not the -1.0 fallback."""
        engine = _make_engine()
        engine.positions["EURUSD=X"] = Position(
            symbol="EURUSD=X",
            direction=1,
            entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"),
            size=100000,
        )
        initial_capital = engine.capital
        engine.on_bar("EURUSD=X", _make_bar(), pd.Timestamp("2025-06-10 17:00"))
        assert engine.capital == pytest.approx(initial_capital + _SWAP_LONG["EUR/USD"])

    def test_swap_not_applied_twice_same_day(self) -> None:
        engine = _make_engine()
        engine.positions["EUR/USD"] = Position(
            symbol="EUR/USD", direction=1, entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        ts = pd.Timestamp("2025-06-10 17:00")
        engine.on_bar("EUR/USD", _make_bar(), ts)
        capital_after_first = engine.capital
        engine.on_bar("EUR/USD", _make_bar(), ts)
        assert engine.capital == capital_after_first

    def test_swap_multi_symbol(self) -> None:
        """Each symbol gets its own daily swap (not shared)."""
        engine = _make_engine()
        engine.positions["EUR/USD"] = Position(
            symbol="EUR/USD", direction=1, entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        engine.positions["USD/JPY"] = Position(
            symbol="USD/JPY", direction=1, entry_price=150.00,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        initial = engine.capital
        ts = pd.Timestamp("2025-06-10 17:00")
        engine.on_bar("EUR/USD", _make_bar(), ts)
        after_eur = engine.capital
        engine.on_bar("USD/JPY", _make_bar(close=150.0), ts)
        after_both = engine.capital
        # Both symbols should have gotten swap, not just the first
        assert after_both != after_eur

    def test_triple_swap_wednesday(self) -> None:
        """Wednesday gets 3x swap (covers weekend)."""
        engine = _make_engine()
        engine.positions["EUR/USD"] = Position(
            symbol="EUR/USD", direction=1, entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        initial = engine.capital
        # 2025-06-11 is a Wednesday
        ts = pd.Timestamp("2025-06-11 17:00")
        engine.on_bar("EUR/USD", _make_bar(), ts)
        swap = _SWAP_LONG.get("EUR/USD", 0)
        expected = initial + 1.0 * swap * 3.0
        assert engine.capital == pytest.approx(expected, abs=0.1)

    def test_swap_disabled(self) -> None:
        engine = _make_engine(swap_enabled=False)
        engine.positions["EUR/USD"] = Position(
            symbol="EUR/USD", direction=1, entry_price=1.1050,
            entry_time=pd.Timestamp("2025-06-10"), size=100000,
        )
        initial = engine.capital
        engine.on_bar("EUR/USD", _make_bar(), pd.Timestamp("2025-06-10 17:00"))
        assert engine.capital == initial

    def test_no_position_no_swap(self) -> None:
        engine = _make_engine()
        initial = engine.capital
        engine.on_bar("EUR/USD", _make_bar(), pd.Timestamp("2025-06-10 17:00"))
        assert engine.capital == initial


# ---------------------------------------------------------------------------
# Leverage default
# ---------------------------------------------------------------------------


class TestLeverage:
    def test_default_100x(self) -> None:
        engine = _make_engine()
        assert engine.default_leverage == 100.0

    def test_custom_leverage(self) -> None:
        engine = _make_engine(leverage=50.0)
        assert engine.default_leverage == 50.0


# ---------------------------------------------------------------------------
# Contract multiplier
# ---------------------------------------------------------------------------


class TestContractMultiplier:
    def test_forex_multiplier_is_one(self) -> None:
        engine = _make_engine()
        assert engine.get_contract_multiplier("EUR/USD") == 1.0


# ---------------------------------------------------------------------------
# Metals (XAU/XAG/XPT/XPD)
# ---------------------------------------------------------------------------


class TestMetals:
    """Metals are not generic FX pairs: different pip size and different lot size."""

    @pytest.mark.parametrize("symbol,expected", [
        ("XAUUSD", 0.10), ("XAU/USD", 0.10), ("XAG/USD", 0.01),
        ("XPT/USD", 0.10), ("XPD/USD", 0.10),
    ])
    def test_pip_value(self, symbol: str, expected: float) -> None:
        assert _pip_value(_normalize_symbol(symbol)) == expected

    def test_gold_pip_is_not_fx_pip(self) -> None:
        """Regression: XAU/USD used to fall through to the 0.0001 FX default,
        understating the spread by three orders of magnitude."""
        assert _pip_value("XAU/USD") > _pip_value("EUR/USD") * 100

    @pytest.mark.parametrize("symbol,expected", [
        ("XAU/USD", 100.0), ("XAG/USD", 5_000.0), ("EUR/USD", STANDARD_LOT),
    ])
    def test_lot_units(self, symbol: str, expected: float) -> None:
        assert _lot_units(symbol) == expected

    def test_gold_spread_is_listed(self) -> None:
        assert "XAU/USD" in _SPREAD_PIPS
        cost = _SPREAD_PIPS["XAU/USD"] * _METAL_SPECS["XAU"][0]
        assert 0.20 <= cost <= 0.60          # a realistic full spread, in dollars

    def test_half_spread_applied_to_gold(self) -> None:
        engine = _make_engine()
        engine._active_symbol = "XAUUSD"
        buy = engine.apply_slippage(2000.0, 1)
        sell = engine.apply_slippage(2000.0, -1)
        assert buy > 2000.0 and sell < 2000.0
        assert 0.30 <= (buy - sell) <= 0.60  # full round trip, spread + slippage

    def test_gold_position_under_1000_oz_survives_rounding(self) -> None:
        """Regression: micro-lot rounding at 1,000 units zeroed every realistic
        gold position (a micro lot of gold is 1 oz, not 1,000)."""
        engine = _make_engine()
        engine._active_symbol = "XAUUSD"
        assert engine.round_size(5.0, 2000.0) == 5.0

    def test_fx_rounding_unchanged(self) -> None:
        engine = _make_engine()
        engine._active_symbol = "EURUSD"
        assert engine.round_size(5500.0, 1.10) == 5000.0


# ---------------------------------------------------------------------------
# Margin stop-out (#2516)
# ---------------------------------------------------------------------------


def _run_stop_out(closes, weight=1.0, **config):
    import contextlib
    import io
    import tempfile
    from pathlib import Path

    import numpy as np

    dates = pd.bdate_range("2025-01-06", periods=len(closes))
    close = np.asarray(closes, dtype=float)
    bars = pd.DataFrame(
        {"open": close, "high": close + 0.001, "low": close - 0.001, "close": close, "volume": 1e6},
        index=dates,
    )

    class Loader:
        def fetch(self, *a, **k):
            return {"EURUSD=X": bars.copy()}

    class Signal:
        def generate(self, dm):
            return {"EURUSD=X": pd.Series(weight, index=dates)}

    cfg = {
        "codes": ["EURUSD=X"], "start_date": str(dates[0].date()), "end_date": str(dates[-1].date()),
        "source": "yfinance", "initial_cash": 100_000.0, "swap_enabled": False, **config,
    }
    engine = ForexEngine(cfg)
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
        metrics = engine.run_backtest(cfg, Loader(), Signal(), Path(d))
    return engine, metrics


_SLIDE = [1.1000, 1.0950, 1.0900, 1.0850, 1.0800, 1.0750, 1.0800, 1.0850, 1.0900, 1.0950]


class TestStopOut:
    def test_leveraged_loss_is_stopped_out_before_equity_goes_negative(self) -> None:
        engine, metrics = _run_stop_out(_SLIDE)
        equity = [round(s.equity) for s in engine.equity_snapshots]
        assert equity == [100000, 99270, 43753, 43430, 18916, 18775, 27570, 36365, 45160, 53814]
        assert min(equity) > 0
        assert metrics["total_return"] == pytest.approx(-0.4619, abs=1e-4)
        assert metrics["stop_outs"][0]["timestamp"].startswith("2025-01-08")
        assert engine.trades[0].exit_reason == "stop_out"

    def test_stop_out_fills_at_the_adverse_extreme(self) -> None:
        engine, _ = _run_stop_out(_SLIDE)
        trade = engine.trades[0]
        expected = engine.apply_slippage_for_symbol("EURUSD=X", 1.0900 - 0.001, -1)
        assert trade.exit_price == pytest.approx(expected)

    def test_book_within_margin_is_not_stopped_out(self) -> None:
        # 10x effective exposure: a 5% slide costs half the account, and the
        # margin level (about 4.9) stays far above 0.5.
        closes = [1.10 * (1 - 0.05 * i / 9) for i in range(10)]
        engine, metrics = _run_stop_out(closes, weight=0.1)
        assert metrics["max_drawdown"] < -0.4
        assert "stop_outs" not in metrics
        assert all(t.exit_reason != "stop_out" for t in engine.trades)

    def test_short_is_marked_at_the_bar_high(self) -> None:
        rising = [1.1000, 1.1050, 1.1100, 1.1150, 1.1200, 1.1250]
        engine, metrics = _run_stop_out(rising, weight=-1.0)
        assert metrics["stop_outs"]
        trade = engine.trades[0]
        assert trade.exit_reason == "stop_out"
        bar_high = rising[2] + 0.001
        assert trade.exit_price == pytest.approx(
            engine.apply_slippage_for_symbol("EURUSD=X", bar_high, 1)
        )

    @pytest.mark.parametrize("level", [-0.1, float("nan"), float("inf"), True, "0.5"])
    def test_invalid_stop_out_level_is_rejected(self, level) -> None:
        with pytest.raises(ValueError, match="stop_out_level"):
            ForexEngine({"codes": ["EURUSD=X"], "initial_cash": 100_000.0, "stop_out_level": level})
