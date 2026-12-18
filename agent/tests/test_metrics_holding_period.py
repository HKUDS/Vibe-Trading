"""Zero-bar completed trades belong in the average holding-period sample."""

from dataclasses import replace

import pandas as pd
import pytest

from backtest.engines.crypto import CryptoEngine
from backtest.metrics import calc_metrics, win_rate_and_stats
from backtest.models import Position, TradeRecord


def _trade(holding_bars: float) -> TradeRecord:
    return TradeRecord(
        symbol="BTCUSDT",
        direction=1,
        entry_price=100,
        exit_price=100,
        entry_time=pd.Timestamp("2026-01-01"),
        exit_time=pd.Timestamp("2026-01-02"),
        size=1,
        leverage=1,
        pnl=0,
        pnl_pct=0,
        exit_reason="signal",
        holding_bars=holding_bars,
        commission=0,
    )


@pytest.mark.parametrize(
    "durations, expected",
    [
        ([0, 10], 5.0),
        ([0, 0, 9], 3.0),
        ([0, 1.5], 0.8),
        ([0, 0], 0.0),
        ([5, 10, 15], 10.0),
        ([-1, 0, 10], 5.0),
        ([], 0.0),
    ],
)
def test_average_uses_all_nonnegative_holding_periods(durations, expected) -> None:
    trades = [_trade(value) for value in durations]

    assert win_rate_and_stats(trades)["avg_holding_bars"] == expected
    equity = pd.Series([1000.0, 1010.0], index=pd.date_range("2026-01-01", periods=2))
    # Preserve the existing compatibility key; its input is measured in bars.
    assert calc_metrics(equity, trades, 1000.0)["avg_holding_days"] == expected


def test_engine_zero_bar_close_counts_in_average() -> None:
    engine = CryptoEngine({"initial_cash": 1000.0})
    opened = pd.Timestamp("2026-01-01")
    position = Position(
        symbol="BTCUSDT",
        direction=1,
        entry_price=100,
        entry_time=opened,
        size=1,
        entry_bar_idx=0,
    )
    engine.positions["BTCUSDT"] = position
    engine._bar_idx = 0
    engine._close_position("BTCUSDT", 100.0, opened, "end_of_backtest")
    engine.positions["BTCUSDT"] = replace(
        position, entry_time=pd.Timestamp("2026-01-02")
    )
    engine._bar_idx = 10
    engine._close_position("BTCUSDT", 100.0, pd.Timestamp("2026-01-12"), "signal")

    assert [trade.holding_bars for trade in engine.trades] == [0.0, 10.0]
    assert win_rate_and_stats(engine.trades)["avg_holding_bars"] == 5.0


@pytest.mark.parametrize(
    "bars_per_day, expected",
    [(1.0, 24.0), (24.0, 1.0), (6.0, 4.0), (1 / 5, 120.0)],
    ids=["daily", "1H-crypto", "4H-crypto", "weekly-equity"],
)
def test_avg_holding_days_is_converted_from_bars(bars_per_day, expected) -> None:
    """An intraday run reports days, not bars, under Avg Hold Days (#2483)."""
    equity = pd.Series([1000.0, 1010.0], index=pd.date_range("2026-01-01", periods=2))
    metrics = calc_metrics(equity, [_trade(24)], 1000.0, bars_per_day=bars_per_day)
    assert metrics["avg_holding_days"] == pytest.approx(expected)


def test_engine_reports_hourly_holding_in_days() -> None:
    import contextlib
    import io
    import tempfile
    from pathlib import Path

    import numpy as np

    from backtest.metrics import _market_bars_per_year

    index = pd.date_range("2026-01-01", periods=24 * 6, freq="1h")
    close = 100 + np.arange(len(index)) * 0.01
    bars = pd.DataFrame(
        {"open": close, "high": close + 0.1, "low": close - 0.1, "close": close, "volume": 1.0},
        index=index,
    )
    signal = pd.Series(0.0, index=index)
    signal.iloc[10:34] = 1.0  # held 24 hourly bars

    class Loader:
        def fetch(self, *a, **k):
            return {"BTC-USDT": bars.copy()}

    class Signal:
        def generate(self, data_map):
            return {"BTC-USDT": signal}

    cfg = {
        "codes": ["BTC-USDT"], "start_date": "2026-01-01", "end_date": "2026-01-06",
        "interval": "1H", "source": "okx", "initial_cash": 10_000.0,
    }
    engine = CryptoEngine(cfg)
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
        metrics = engine.run_backtest(cfg, Loader(), Signal(), Path(d), bars_per_year=_market_bars_per_year("1H", "crypto"))
    assert engine.trades and engine.trades[0].holding_bars == 24
    assert metrics["avg_holding_days"] == pytest.approx(1.0)
