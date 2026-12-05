"""Native equity-engine adapter for the opt-in cross-market cash ledger."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

from backtest.cross_market import utc


class NativeSleeve:
    """Wrap one existing native engine without changing its fee/lot/T+1 rules.

    Args:
        engine: Zero-funded GlobalEquityEngine or IndiaEquityEngine instance.
        currency: Actual local currency, USD/INR/HKD.
        frames: Symbol to daily bars, UTC open-time index, explicit close_at.
        targets: Long-only decision weights, indexed by known-at UTC timestamps.
        can_trade: B3 calendar/session hook, called at each prospective open.

    The adapter supports daily, unlevered equity sleeves. Its execution view
    contains the observable open and previous close, not the future day's close.
    Full-session volume is used solely to reject unavailable bars, not as a signal.
    Dividends, when provided, accrue to positions held into the ex-date.
    """

    def __init__(
        self,
        engine: Any,
        currency: str,
        frames: dict[str, pd.DataFrame],
        targets: pd.DataFrame,
        can_trade: Callable[[pd.Timestamp], bool],
    ):
        if (
            currency not in {"USD", "INR", "HKD"}
            or engine.capital != 0
            or engine.positions
        ):
            raise ValueError("Require zero-funded native USD/INR/HKD equity engine")
        if engine.default_leverage != 1:
            raise ValueError("NativeSleeve supports unlevered equity books only")
        if not callable(can_trade):
            raise ValueError("An explicit B3 calendar/session hook is required")
        self.engine, self.currency, self.can_trade = engine, currency, can_trade
        self.frames, self.events, self.close_events, self.open_events = {}, {}, {}, {}
        self.marks, self.trade_count = {}, 0
        self.funding_version, self.last_funding, self.last_decision = 0, -1, -1
        self.last_scale = None
        self.targets = targets.copy()
        self.targets.index = pd.DatetimeIndex([utc(t) for t in targets.index])
        if (
            self.targets.index.has_duplicates
            or not self.targets.index.is_monotonic_increasing
        ):
            raise ValueError("Decision times must be unique and increasing")
        values = self.targets.to_numpy(dtype=float)
        if (
            not np.isfinite(values).all()
            or (values < 0).any()
            or (values.sum(axis=1) > 1 + 1e-9).any()
        ):
            raise ValueError("Targets must be finite, long-only and unlevered")
        for symbol, original in frames.items():
            frame = original.copy()
            frame.index = pd.DatetimeIndex([utc(t) for t in frame.index])
            if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
                raise ValueError("Bars must have unique increasing opens")
            if not {"open", "close", "close_at", "volume"}.issubset(frame):
                raise ValueError("Bars require open, close, close_at and volume")
            if "pre_close" not in frame:
                frame["pre_close"] = frame["close"].shift(1).fillna(frame["open"])
            for opened, bar in frame.iterrows():
                closed = utc(bar.close_at)
                if closed <= opened:
                    raise ValueError("Close must occur after its open")
                if not self.can_trade(opened):
                    continue
                self.events[opened], self.events[closed] = "open", "close"
                self.open_events.setdefault(opened, []).append(symbol)
                self.close_events.setdefault(closed, []).append((symbol, bar))
            self.frames[symbol] = frame
        if set(targets.columns) - set(frames):
            raise ValueError("Targets contain an instrument without bars")

    @property
    def cash(self) -> float:
        """Return settled/free cash in native units."""
        return float(self.engine.capital)

    def value(self) -> float:
        """Value existing shares using only closes already observed by the clock."""
        value = self.cash
        for symbol, pos in self.engine.positions.items():
            price = self.marks.get(symbol, pos.entry_price)
            value += self.engine._calc_margin(
                symbol, pos.size, pos.entry_price, pos.leverage
            )
            value += self.engine._calc_pnl(
                symbol, pos.direction, pos.size, pos.entry_price, price
            )
        return float(value)

    def transfer(self, local_amount: float) -> None:
        """Move free native cash; reject borrowing or non-finite amounts."""
        if not np.isfinite(local_amount) or self.cash + local_amount < -1e-6:
            raise ValueError("Cash transfer exceeds available funds")
        self.engine.capital += local_amount
        self.funding_version += 1

    def observe(self, timestamp: pd.Timestamp, kind: str) -> None:
        """Observe the current open or a completed close, at its own timestamp."""
        if kind == "open":
            for symbol in self.open_events.get(timestamp, []):
                bar = self.frames[symbol].loc[timestamp]
                if np.isfinite(bar.open) and bar.open > 0:
                    self.marks[symbol] = float(bar.open)
                dividend = float(bar.get("dividend", 0) or 0)
                if not np.isfinite(dividend) or dividend < 0:
                    raise ValueError("Invalid dividend")
                pos = self.engine.positions.get(symbol)
                if pos:
                    self.engine.capital += pos.size * dividend
            return
        if kind != "close":
            raise ValueError("Unknown observation kind")
        for symbol, bar in self.close_events.get(timestamp, []):
            if np.isfinite(bar.close) and bar.close > 0:
                self.marks[symbol] = float(bar.close)

    def execute(self, timestamp: pd.Timestamp, scale: float) -> None:
        """Execute latest known targets at this market's permitted observable open."""
        if not self.can_trade(timestamp):
            return
        index = self.targets.index.searchsorted(timestamp, side="left") - 1
        if index < 0:
            return
        selected = self.targets.iloc[index] * scale
        available = self.open_events.get(timestamp, [])
        execution = {}
        engine = self.engine
        engine._bar_ts = timestamp
        for symbol in available:
            row = self.frames[symbol].loc[timestamp].copy()
            if not np.isfinite(row.open) or row.open <= 0 or row.volume <= 0:
                continue
            row["pre_close"] = row.get("pre_close", self.marks.get(symbol, row.open))
            row["close"] = row["high"] = row["low"] = row.open
            execution[symbol] = pd.DataFrame([row], index=[timestamp])
        if not execution:
            return
        if (
            index == self.last_decision
            and self.last_funding == self.funding_version
            and scale == self.last_scale
        ):
            engine._bar_idx += 1
            return
        # Local opening values are known now, so position sizing uses them.
        opening_equity = self.cash
        for symbol, pos in engine.positions.items():
            price = (
                float(execution[symbol].iloc[0].open)
                if symbol in execution
                else self.marks.get(symbol, pos.entry_price)
            )
            opening_equity += engine._calc_margin(
                symbol, pos.size, pos.entry_price, pos.leverage
            )
            opening_equity += engine._calc_pnl(
                symbol, pos.direction, pos.size, pos.entry_price, price
            )
        weights = {symbol: float(selected.get(symbol, 0)) for symbol in execution}
        engine._execute_target_rebalance(
            weights, execution, timestamp, opening_equity, sorted(execution)
        )
        for symbol, frame in execution.items():
            engine.on_bar(symbol, frame.iloc[0], timestamp)
        engine._bar_idx += 1
        self.trade_count = len(engine.fill_records)
        self.last_decision, self.last_funding, self.last_scale = (
            index,
            self.funding_version,
            scale,
        )
