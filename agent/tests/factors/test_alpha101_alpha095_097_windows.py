"""Alpha101 #95 takes the 12-day low of the open and #97 a 7-day outer ts_rank.

The paper gives 12.4105 and 6.71659 days. Both files round to the nearest day.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    ind_neutralize,
    rank,
    rolling_sum,
    signed_power,
    ts_corr,
    ts_mean,
    ts_min,
    ts_rank,
)
from src.factors.zoo.alpha101 import alpha_095, alpha_097


def _panel() -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(95)
    idx = pd.bdate_range("2024-01-01", periods=200)
    cols = [f"S{i}" for i in range(8)]
    close = pd.DataFrame(100 + rng.normal(0, 3, (200, 8)), index=idx, columns=cols)
    open_ = close.shift(1).fillna(close) + rng.normal(0, 0.5, (200, 8))
    high = np.maximum(open_, close) + rng.uniform(0.1, 1.0, (200, 8))
    low = np.minimum(open_, close) - rng.uniform(0.1, 1.0, (200, 8))
    volume = pd.DataFrame(rng.uniform(1e5, 5e5, (200, 8)), index=idx, columns=cols)
    sector = pd.DataFrame([["A"] * 4 + ["B"] * 4] * 200, index=idx, columns=cols)
    return {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "vwap": (high + low + close) / 3.0,
        "sector": sector,
    }


def test_alpha095_uses_the_12_day_low_of_the_open() -> None:
    p = _panel()
    mid = rolling_sum((p["high"] + p["low"]) / 2.0, 19)
    adv = rolling_sum(ts_mean(p["volume"], 40), 19)
    lhs = rank(p["open"] - ts_min(p["open"], 12))
    rhs = ts_rank(signed_power(rank(ts_corr(mid, adv, 13)), 5.0), 12)
    expected = (lhs < rhs).astype(float)

    got = alpha_095.compute(p)

    assert got.iloc[:80].isna().all().all()
    assert got.iloc[80:].notna().all().all()
    pd.testing.assert_frame_equal(got.iloc[80:], expected.iloc[80:])

    # A missing open leaves the 12-day window after 12 bars.
    gap = p["open"].copy()
    gap.iloc[150, 0] = np.nan
    masked = alpha_095.compute({**p, "open": gap}).iloc[:, 0]
    assert masked.iloc[150:162].isna().all()
    pd.testing.assert_series_equal(masked.iloc[162:], got.iloc[162:, 0])


def test_alpha097_uses_a_7_day_outer_rank() -> None:
    p = _panel()
    mix = p["low"] * 0.721001 + p["vwap"] * (1.0 - 0.721001)
    first = rank(decay_linear(delta(ind_neutralize(mix, p), 3), 20))
    corr = ts_corr(ts_rank(p["low"], 8), ts_rank(ts_mean(p["volume"], 60), 17), 5)
    second = ts_rank(decay_linear(ts_rank(corr, 19), 16), 7)
    expected = (first - second) * -1.0

    got = alpha_097.compute(p)

    warmup = alpha_097.__alpha_meta__["min_warmup_bars"]
    assert got.iloc[: warmup - 1].isna().all().all()
    assert got.iloc[warmup - 1].notna().any()
    pd.testing.assert_frame_equal(got, expected)
