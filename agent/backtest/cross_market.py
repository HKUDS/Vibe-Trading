"""Opt-in USD ledger for independently executed, long-only market sleeves.

Existing single-market pipelines and CompositeEngine are deliberately untouched.
Targets are known-at UTC observations. A closed sleeve keeps its last mark;
cash can move only when available, without borrowing against a later market.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Protocol

import numpy as np
import pandas as pd


def utc(value: Any) -> pd.Timestamp:
    """Return a timezone-aware UTC instant; reject undated/naive observations."""
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("An explicit timezone-aware timestamp is required")
    return stamp.tz_convert("UTC")


class FXBook:
    """Causal local-units-per-USD quotes, indexed by actual availability time.

    Args:
        quotes: Currency to positive Series, with timezone-aware availability index.
        max_age: Maximum age before a valuation or transfer fails.
    """

    def __init__(self, quotes: dict[str, pd.Series], max_age: str = "7D"):
        self.quotes = {}
        self.max_age = pd.Timedelta(max_age)
        if self.max_age <= pd.Timedelta(0):
            raise ValueError("max_age must be positive")
        for currency, series in quotes.items():
            index = pd.DatetimeIndex([utc(value) for value in series.index])
            values = np.asarray(series, dtype=float)
            if (
                index.has_duplicates
                or not np.isfinite(values).all()
                or (values <= 0).any()
            ):
                raise ValueError(
                    "FX needs unique availability times and positive finite rates"
                )
            self.quotes[currency] = pd.Series(values, index=index).sort_index()

    def rate(self, currency: str, timestamp: Any) -> float:
        """Return last available local units per USD, never a future observation."""
        if currency == "USD":
            return 1.0
        now = utc(timestamp)
        series = self.quotes.get(currency)
        if series is None:
            raise ValueError(f"Missing FX for {currency}")
        position = series.index.searchsorted(now, side="right") - 1
        if position < 0 or now - series.index[position] > self.max_age:
            raise ValueError(f"Missing or stale prior FX for {currency}")
        return float(series.iloc[position])


class Sleeve(Protocol):
    """Native market adapter contract; cash and positions remain in local units."""

    currency: str
    events: dict[pd.Timestamp, str]

    @property
    def cash(self) -> float: ...

    def value(self) -> float: ...

    def transfer(self, local_amount: float) -> None: ...

    def observe(self, timestamp: pd.Timestamp, kind: str) -> None: ...

    def execute(self, timestamp: pd.Timestamp, scale: float) -> None: ...


@dataclass
class PortfolioResult:
    """Daily USD book, local/USD sleeve values, cash-flow ledger and metrics."""

    equity: pd.DataFrame
    transfers: list[dict]
    metrics: dict


def validate_config(config: dict) -> dict[str, float]:
    """Validate the documented market weights, weekly clock and USD numeraire."""
    if config.get("base_currency") != "USD" or config.get("rebalance") != "weekly":
        raise ValueError("Require base_currency=USD and rebalance=weekly")
    if config.get("fx_hedging", "unhedged") != "unhedged":
        raise ValueError(
            "Hedging requires a separately reviewed instrument/carry model"
        )
    markets = config.get("markets", {})
    if not markets or set(markets) - {"us", "in", "hk"}:
        raise ValueError("Markets must be a nonempty subset of us/in/hk")
    weights = {}
    for market, item in markets.items():
        value = item.get("weight")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Weights must be finite, positive numbers")
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Weights must be finite, positive numbers")
        weights[market] = float(value)
    if not math.isclose(sum(weights.values()), 1.0, abs_tol=1e-10, rel_tol=0):
        raise ValueError("Market weights must sum to 1")
    return weights


def equity_metrics(equity: pd.Series, initial: float, periods: int = 252) -> dict:
    """Return zero-risk-free arithmetic Sharpe, total return and drawdown.

    The explicit initial balance is the observation before the first close.
    Annualisation is supplied by the caller and records the reporting clock.
    """
    values = np.r_[initial, np.asarray(equity, dtype=float)]
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("Equity must be finite and positive")
    returns = values[1:] / values[:-1] - 1
    sd = returns.std(ddof=1) if len(returns) > 1 else 0
    return {
        "sharpe": float(returns.mean() / sd * np.sqrt(periods)) if sd > 0 else None,
        "return": float(values[-1] / initial - 1),
        "max_drawdown": float(np.min(values / np.maximum.accumulate(values) - 1)),
        "periods_per_year": periods,
        "observations": len(returns),
    }


def run_portfolio(
    config: dict,
    sleeves: dict[str, Sleeve],
    fx: FXBook,
    initial_usd: float,
    start: Any,
    end: Any,
) -> PortfolioResult:
    """Execute one USD book over native open/close events and weekly allocations.

    Args:
        config: markets with weights summing to one, weekly rebalance, USD base.
        sleeves: Matching zero-funded native engine adapters with dated targets.
        fx: Historical quotes with explicit availability times.
        initial_usd: Positive initial capital, funded once before the first event.
        start: Inclusive UTC instant, before the first intended market event.
        end: Inclusive UTC instant. Positions remain marked, without fake exits.

    Returns:
        Daily union-session values and self-financing transfer/P&L attribution.
        Closed-market transfers and target execution wait for that market's open.
    """
    weights = validate_config(config)
    if (
        set(sleeves) != set(weights)
        or not math.isfinite(initial_usd)
        or initial_usd <= 0
    ):
        raise ValueError("Require matching sleeves and positive initial USD capital")
    first, last = utc(start), utc(end)
    if first > last or any(abs(s.value()) > 1e-10 for s in sleeves.values()):
        raise ValueError("Invalid period or sleeve already funded")
    timeline = {}
    days = set()
    for market, sleeve in sleeves.items():
        for stamp, kind in sleeve.events.items():
            stamp = utc(stamp)
            if first <= stamp <= last:
                timeline.setdefault(stamp, []).append((market, kind))
                days.add(stamp.normalize())
    if not days:
        raise ValueError("No market events in the requested period")
    for day in days:
        stamp = day + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        if stamp <= last:
            timeline.setdefault(stamp, []).append(("", "report"))
    reserve = initial_usd
    pending = {market: initial_usd * weight for market, weight in weights.items()}
    transfers, records = [], []
    flow = {market: 0.0 for market in sleeves}
    previous_values = {market: 0.0 for market in sleeves}
    previous_reserve = reserve
    contributions = {market: 0.0 for market in sleeves}
    week = None

    def values(stamp):
        return {m: s.value() / fx.rate(s.currency, stamp) for m, s in sleeves.items()}

    def move(market, usd, stamp):
        nonlocal reserve
        sleeve = sleeves[market]
        rate = fx.rate(sleeve.currency, stamp)
        sleeve.transfer(usd * rate)
        reserve -= usd
        flow[market] += usd
        pending[market] -= usd
        transfers.append(
            {
                "timestamp": stamp.isoformat(),
                "market": market,
                "usd": usd,
                "local": usd * rate,
                "local_per_usd": rate,
            }
        )

    for stamp, events in sorted(timeline.items()):
        # Earlier closes are observed before allocation, never today's future close.
        for market, kind in sorted(events):
            if kind in {"close", "open"}:
                sleeves[market].observe(stamp, kind)
        current_week = stamp.isocalendar()[:2]
        if current_week != week:
            current_values = values(stamp)
            total = reserve + sum(current_values.values())
            pending = {m: total * w - current_values[m] for m, w in weights.items()}
            week = current_week
        for market, kind in sorted(events):
            if kind != "open":
                continue
            sleeve = sleeves[market]
            rate = fx.rate(sleeve.currency, stamp)
            surplus = min(max(0.0, -pending[market]), max(0.0, sleeve.cash / rate))
            if surplus:
                move(market, -surplus, stamp)
            deficit = max(0.0, pending[market])
            funding = min(max(0.0, reserve), deficit)
            if funding:
                move(market, funding, stamp)
            current = sleeve.value() / rate
            scale = (
                max(0.0, min(1.0, (current + min(0.0, pending[market])) / current))
                if current > 0
                else 0.0
            )
            sleeve.execute(stamp, scale)
            surplus = min(
                max(0.0, -pending[market]),
                max(0.0, sleeve.cash / rate),
            )
            if surplus:
                move(market, -surplus, stamp)
        if any(kind == "report" for _, kind in events):
            marked = values(stamp)
            record = {
                "date": stamp.date().isoformat(),
                "equity_usd": reserve + sum(marked.values()),
                "reserve_usd": reserve,
            }
            for market, value in marked.items():
                pnl = value - previous_values[market] - flow[market]
                contributions[market] += pnl / initial_usd
                record.update(
                    {
                        f"{market}_local": sleeves[market].value(),
                        f"{market}_usd": value,
                        f"{market}_flow_usd": flow[market],
                        f"{market}_contribution": contributions[market],
                    }
                )
            # Transfers net to zero with the reserve, so sleeve contributions sum
            # to portfolio cumulative return. Reserve earns zero cash interest.
            if not math.isclose(
                sum(flow.values()) + reserve - previous_reserve,
                0.0,
                abs_tol=max(1e-6, initial_usd * 1e-10),
            ):
                raise ArithmeticError("Cash transfer ledger did not conserve capital")
            records.append(record)
            previous_values, previous_reserve = marked, reserve
            flow = {market: 0.0 for market in sleeves}
    frame = pd.DataFrame(records).set_index("date")
    if frame.empty:
        raise ValueError("No completed reporting day")
    metrics = equity_metrics(frame.equity_usd, initial_usd)
    metrics.update(
        {
            "base_currency": "USD",
            "fx_hedging": "unhedged",
            "contribution_to_return": contributions,
            "terminal_positions": "marked; no forced out-of-session liquidation",
        }
    )
    return PortfolioResult(frame, transfers, metrics)


def run_single_market(engine: Any, *args: Any, **kwargs: Any) -> Any:
    """Retain the exact existing single-market pipeline and artifacts.

    This dispatch does not change configurations, bars, targets, costs or results.
    Historical USD translation, when wanted, belongs in the explicit USD mode.
    """
    return engine.run_backtest(*args, **kwargs)
