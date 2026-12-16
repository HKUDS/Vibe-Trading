"""Deterministic same-underlying stress margin for research, not broker quotes."""

from collections import defaultdict
from dataclasses import dataclass
import math

import numpy as np
from pydantic import BaseModel, ConfigDict, Field


class PortfolioMargin(BaseModel):
    """Equity-option scenario parameters inspired by FINRA 4210(g)(2)(F), (7)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
    risk_free_rate: float = Field(default=0.05, ge=-1, le=1)
    spot_range: float = Field(default=0.15, gt=0, lt=1)
    minimum_per_unit: float = Field(default=0.375, gt=0)
    initial_factor: float = Field(default=1.0, ge=1.0)
    volatility_shock: float = Field(default=0.0, ge=0)


@dataclass(frozen=True)
class Exposure:
    """One signed option in underlying units, marked on the same time slice."""

    symbol: str
    kind: str
    strike: float
    years: float
    spot: float
    volatility: float
    units: float


def stress_margin(legs, policy: PortfolioMargin) -> tuple[float, float]:
    """Calculate net option value and minimum equity to maintain the portfolio.

    Within an underlying, all legs see the same relative move and constant
    strike IV or a common absolute shock. No credit across different issuers.

    Args:
        legs: Iterable of current Exposure records.
        policy: PortfolioMargin scenario assumptions.

    Returns:
        A pair of net market value and maintenance requirement.

    Raises:
        ValueError: Invalid valuation input or inconsistent underlying prices.
    """
    from .options import bs_price

    rate = policy.risk_free_rate
    grid = np.linspace(-policy.spot_range, policy.spot_range, 11)
    iv_moves = [0] if not policy.volatility_shock else [-policy.volatility_shock, 0, policy.volatility_shock]
    pnl = defaultdict(lambda: np.zeros((len(iv_moves), len(grid))))
    floors = defaultdict(float)
    quantities = defaultdict(float)
    spots = {}
    for leg in legs:
        if (
            not all(math.isfinite(v) for v in (leg.strike, leg.years, leg.spot, leg.volatility, leg.units, rate))
            or min(leg.spot, leg.strike) <= 0
            or min(leg.years, leg.volatility) < 0
            or spots.setdefault(leg.symbol, leg.spot) != leg.spot
        ):
            raise ValueError("Invalid or inconsistent portfolio margin marks")
        quantities[(leg.symbol, leg.kind, leg.strike, leg.years, leg.volatility)] += leg.units
    net = 0.0
    for (symbol, kind, strike, years, iv), units in quantities.items():
        if not units:
            continue
        spot = spots[symbol]
        mark = bs_price(spot, strike, years, rate, iv, kind)
        net += mark * units
        floor = policy.minimum_per_unit
        floors[symbol] += abs(units) * (min(mark, floor) if units > 0 else floor)
        for i, shift in enumerate(iv_moves):
            for j, move in enumerate(grid):
                value = bs_price(spot * (1 + move), strike, years, rate, max(0.0, iv + shift), kind)
                pnl[symbol][i, j] += (value - mark) * units
    requirement = sum(max(floors[s], -float(loss.min())) for s, loss in pnl.items())
    if not math.isfinite(net + requirement):
        raise ValueError("Non-finite portfolio margin")
    return net, requirement
