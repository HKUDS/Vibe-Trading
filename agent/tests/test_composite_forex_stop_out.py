"""A composite pool stops out its forex sleeve at the margin level (#2516)."""

from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtest.engines.composite import CompositeEngine
from backtest.engines.forex import ForexEngine

DATES = pd.bdate_range("2025-01-06", periods=10)
SLIDE = np.array([1.1000, 1.0950, 1.0900, 1.0850, 1.0800, 1.0750, 1.0800, 1.0850, 1.0900, 1.0950])


def _bars(close) -> pd.DataFrame:
    close = np.asarray(close, dtype=float)
    return pd.DataFrame(
        {"open": close, "high": close + 0.001, "low": close - 0.001, "close": close, "volume": 1e6},
        index=DATES,
    )


def _run(engine_factory, frames, weights):
    codes = list(frames)

    class Loader:
        def fetch(self, *a, **k):
            return {code: frame.copy() for code, frame in frames.items()}

    class Signal:
        def generate(self, dm):
            return {code: pd.Series(weights[code], index=DATES) for code in codes}

    cfg = {
        "codes": codes, "start_date": "2025-01-06", "end_date": "2025-01-17",
        "source": "yfinance", "initial_cash": 100_000.0, "swap_enabled": False,
    }
    engine = engine_factory(cfg, codes)
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
        metrics = engine.run_backtest(cfg, Loader(), Signal(), Path(d))
    return engine, metrics


def test_forex_only_pool_matches_the_forex_engine():
    frames = {"EURUSD=X": _bars(SLIDE)}
    weights = {"EURUSD=X": 1.0}
    pool, pool_metrics = _run(CompositeEngine, frames, weights)
    solo, solo_metrics = _run(lambda cfg, codes: ForexEngine(cfg), frames, weights)
    assert [round(s.equity, 6) for s in pool.equity_snapshots] == [
        round(s.equity, 6) for s in solo.equity_snapshots
    ]
    assert pool_metrics["stop_outs"] == solo_metrics["stop_outs"]
    assert min(s.equity for s in pool.equity_snapshots) > 0


def test_stop_out_closes_the_forex_sleeve_and_keeps_the_equity():
    frames = {"EURUSD=X": _bars(SLIDE), "AAPL.US": _bars(np.full(10, 200.0))}
    engine, metrics = _run(CompositeEngine, frames, {"EURUSD=X": 0.5, "AAPL.US": 0.5})
    stopped = [t for t in engine.trades if t.exit_reason == "stop_out"]
    assert stopped and {t.symbol for t in stopped} == {"EURUSD=X"}
    assert [t.exit_reason for t in engine.trades if t.symbol == "AAPL.US"] == ["end_of_backtest"]
    assert metrics["market_diagnostics"]["forex"]["stop_outs"][0]["symbols"] == ["EURUSD=X"]
    assert metrics["stop_outs"] == metrics["market_diagnostics"]["forex"]["stop_outs"]
    assert min(s.equity for s in engine.equity_snapshots) > 0
    assert pd.Timestamp(metrics["stop_outs"][0]["timestamp"]) == DATES[2]


def test_equity_losses_alone_never_trigger_a_forex_stop_out():
    crash = np.linspace(200.0, 60.0, 10)  # -70% on a fully paid stock
    frames = {"EURUSD=X": _bars(np.full(10, 1.10)), "AAPL.US": _bars(crash)}
    engine, metrics = _run(CompositeEngine, frames, {"EURUSD=X": 0.01, "AAPL.US": 0.9})
    assert "stop_outs" not in metrics
    assert all(t.exit_reason != "stop_out" for t in engine.trades)
