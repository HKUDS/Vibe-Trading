"""Optional daily, in-sample execution diagnostic for the leading Alpha Zoo signal."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from backtest.factor_costs import DEFAULT_MAX_PARTICIPATION, rebalance_cost
from src.quantlib.impact import DEFAULT_SLIPPAGE_BPS


class Locate(BaseModel):
    """Gross shares available on one execution day, with that day's annual fee."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    symbol: str = Field(min_length=1)
    day: str
    available: int | None = Field(default=None, ge=0)
    rate: float | None = Field(default=None, ge=0)
    recalled: bool = False


def located_target(requested, quote):
    """Limit short shares before capacity and fees. Missing quotes remain unknown."""
    if quote and quote.recalled:
        return 0
    if not quote or quote.available is None:
        return None
    return min(requested, quote.available)


class CostScenario(BaseModel):
    """Explicit assumptions for a daily long-short replay in local currency."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    locates: list[Locate] | None = Field(default=None, min_length=1, max_length=20000)
    capital: float = Field(gt=0, description="Starting capital in the universe's local currency.")
    borrow_rate: float = Field(ge=0, description="Annual short borrow rate as a decimal, e.g. 0.03.")
    slippage_bps: float = Field(default=DEFAULT_SLIPPAGE_BPS, ge=0)
    max_participation: float = Field(default=DEFAULT_MAX_PARTICIPATION, gt=0, le=1)
    impact_coefficient: float = Field(default=0.1, ge=0)
    adv_days: int = Field(default=20, gt=0)
    periods_per_year: int = Field(default=252, gt=0)


def replay_leader(registry, ranked, panel, universe: str, costs: CostScenario) -> dict:
    """Replay the highest-IR signal using lagged ranks and dollar volume.

    Args:
        registry: Registry used for this bench.
        ranked: Evaluated rows in descending information ratio order.
        panel: Daily market data from the same universe and period.
        universe: Panel key determining turnover units.
        costs: Explicit capital and annual borrow assumptions.

    Returns:
        In-sample gross and net performance of the same achieved exposures.

    Raises:
        ValueError: If the scenario cannot be valued without inventing data.
    """
    if not ranked:
        raise ValueError("Cost replay requires at least one evaluated alpha")
    alpha_id = ranked[0]["id"]
    close = panel["close"]
    if not close.index.is_monotonic_increasing or not close.index.is_unique or not close.columns.is_unique:
        raise ValueError("Cost replay requires unique symbols and increasing dates")
    if universe == "csi300" and "amount" in panel:
        traded = panel["amount"] * 1000  # Tushare reports thousands of CNY.
        basis = "amount_x1000"
    elif "volume" in panel:
        traded = close * panel["volume"] * (100 if universe == "csi300" else 1)
        basis = "close_x_shares"
    else:
        raise ValueError("Cost replay requires traded volume or CSI 300 amount")
    traded = traded.reindex_like(close).where(lambda x: np.isfinite(x) & (x >= 0))
    adv = traded.rolling(costs.adv_days).mean()
    signal = registry.compute(alpha_id, panel).reindex_like(close)
    prices = close.where(np.isfinite(close) & (close > 0))
    returns = prices.pct_change(fill_method=None)
    current = pd.Series(0.0, index=close.columns)
    nav = gross_nav = costs.capital
    impact = borrow = turnover = unfilled = 0.0
    periods = capped = 0
    quotes = {(r.symbol, r.day): r for r in costs.locates or []}
    if len(quotes) != len(costs.locates or []):
        raise ValueError("Duplicate borrowing quote")
    log = []
    # Decide after close t, trade at close t+1 and mark at close t+2.
    for t in range(costs.adv_days - 1, len(close) - 2):
        scores = signal.iloc[t]
        available = adv.iloc[t]
        eligible = scores[np.isfinite(scores) & prices.iloc[t].notna() & (available > 0)]
        target = pd.Series(0.0, index=current.index)
        if len(eligible) >= 5:
            ranks = eligible.rank(pct=False)
            # Keep ties together and avoid arbitrary ticker-order bets.
            size = len(ranks) // 5
            shorts = ranks.index[ranks <= size]
            longs = ranks.index[ranks > len(ranks) - size]
            if len(longs) and len(shorts):
                target.loc[longs] = 0.5 / len(longs)
                target.loc[shorts] = -0.5 / len(shorts)
        if not target.any() and not current.any() and not periods:
            continue
        # Missing liquidity cannot support a new trade. Never drop a held
        # name based on tomorrow's return or silently mark it at zero.
        liquid = available.where(prices.iloc[t + 1].notna() & (traded.iloc[t + 1] > 0), 0.0)
        rates = costs.borrow_rate
        rows = []
        if quotes:
            rates = pd.Series(0.0, index=current.index)
            day = str(close.index[t + 1])[:10]
            for symbol in current.index[(current < 0) | (target < 0)]:
                q = quotes.get((symbol, day))
                price = prices.iloc[t + 1][symbol]
                if not math.isfinite(price):
                    raise ValueError(f"Missing short price: {symbol} {day}")
                requested = max(0, -target[symbol] * nav / price)
                allowed = located_target(requested, q)
                if allowed is None:
                    raise ValueError(f"Unknown borrow availability: {symbol} {day}")
                if target[symbol] < 0:
                    target[symbol] = -allowed * price / nav
                rows.append(dict(day=day, symbol=symbol, requested=requested, available=q.available,
                                 rate=q.rate, recalled=q.recalled))
                if q.rate is not None:
                    rates[symbol] = q.rate
        cost, capacity = rebalance_cost(
            target, current, nav, costs.periods_per_year, adv_value=liquid,
            max_participation=costs.max_participation, impact_model="linear",
            slippage_bps=costs.slippage_bps, impact_coefficient=costs.impact_coefficient,
            borrow_annual_rate=rates,
        )
        held = capacity.achieved_weights
        for r in rows:
            symbol = r["symbol"]
            value = max(0, -held[symbol] * nav)
            if value and r["rate"] is None:
                raise ValueError(f"Unknown borrow fee: {symbol} {day}")
            actual = value / prices.iloc[t + 1][symbol]
            r.update(quantity=float(actual), fee=value * rates[symbol] / costs.periods_per_year,
                     reason="recall_pending" if r["recalled"] and actual else None)
            log.append(r)
        moves = returns.iloc[t + 2].where(held != 0, 0.0)
        if not np.isfinite(moves).all():
            raise ValueError(f"Missing price for a held symbol at {close.index[t + 2]}")
        gross = float(held.dot(moves))
        growth = 1 + gross - cost.total_cost
        if not math.isfinite(growth) or growth <= 0:
            raise ValueError("Cost replay exhausted capital or encountered invalid prices")
        impact += nav * cost.impact_cost
        borrow += nav * cost.borrow_cost
        turnover += cost.turnover
        unfilled += cost.unfilled_turnover
        capped += len(cost.capped_symbols)
        gross_nav *= 1 + gross
        nav *= growth
        if not all(math.isfinite(value) for value in (gross_nav, nav, impact, borrow)) or nav <= 0:
            raise ValueError("Cost replay exceeded numeric limits")
        current = held * (1 + moves) / growth
        periods += 1
    if not periods or not turnover:
        raise ValueError("No executable long-short portfolio. Check signal coverage, volume and ADV window")
    return {
        "alpha_id": alpha_id, "assumptions": costs.model_dump(exclude={"locates"}),
        **({"locates": log} if quotes else {}), "adv_basis": basis,
        "selection": "in_sample_highest_ir", "rebalance": "daily_next_close", "impact_model": "linear",
        "periods": periods, "gross_return": gross_nav / costs.capital - 1,
        "net_return": nav / costs.capital - 1, "impact_and_spread": impact, "borrow": borrow,
        "turnover": turnover, "unfilled_turnover": unfilled, "capped_orders": capped,
    }
