"""IC weights must not read forward returns that are not yet realized.

``returns`` is a forward-return panel: the value at row ``t`` is the return
earned after observing ``t``. When that return spans ``h`` rows (a 5-day
holding return, say), the IC at row ``t`` is known only once row ``t + h`` has
closed. The walk-forward weights used every IC row strictly before the
rebalance row, so with ``h > 1`` the last ``h - 1`` of them were built from
returns that had not happened yet. ``horizon`` declares ``h``; a weight set at
row ``p`` then uses IC rows ``<= p - h`` only. The default ``horizon=1`` keeps
the one-row behaviour.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.quantlib.combination import combine_factors

_ROWS = 60
_DATES = pd.date_range("2024-01-01", periods=_ROWS, freq="B")
_COLUMNS = [f"S{i}" for i in range(10)]
_REBALANCE_ROW = 40
_HORIZON = 5


def _panels(seed: int = 3) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    return {
        "a": pd.DataFrame(rng.normal(size=(_ROWS, 10)), index=_DATES, columns=_COLUMNS),
        "b": pd.DataFrame(rng.normal(size=(_ROWS, 10)), index=_DATES, columns=_COLUMNS),
    }


def _forward(seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame(rng.normal(size=(_ROWS, 10)), index=_DATES, columns=_COLUMNS)


def _weights_at_rebalance(panels, forward, **kwargs) -> pd.Series:
    result = combine_factors(
        panels, forward, method="ic", min_periods=10, diagnostics=False, **kwargs
    )
    return result.weights.iloc[_REBALANCE_ROW]


def _with_b_perfect(panels, forward, rows: slice) -> pd.DataFrame:
    """Make factor ``b`` predict the forward return exactly on ``rows``."""
    altered = forward.copy()
    altered.iloc[rows] = panels["b"].iloc[rows].to_numpy()
    return altered


def test_weights_ignore_forward_returns_not_yet_realized():
    panels, forward = _panels(), _forward()
    # Rows p-h+1 .. p-1 hold h-row returns that end after row p.
    unrealized = slice(_REBALANCE_ROW - _HORIZON + 1, _REBALANCE_ROW)
    altered = _with_b_perfect(panels, forward, unrealized)

    before = _weights_at_rebalance(panels, forward, horizon=_HORIZON)
    after = _weights_at_rebalance(panels, altered, horizon=_HORIZON)

    pd.testing.assert_series_equal(before, after)


def test_weights_still_use_returns_that_are_realized():
    panels, forward = _panels(), _forward()
    realized = slice(_REBALANCE_ROW - 2 * _HORIZON + 1, _REBALANCE_ROW - _HORIZON + 1)
    altered = _with_b_perfect(panels, forward, realized)

    before = _weights_at_rebalance(panels, forward, horizon=_HORIZON)
    after = _weights_at_rebalance(panels, altered, horizon=_HORIZON)

    assert after["b"] > before["b"]


def test_default_horizon_keeps_one_row_returns_unchanged():
    panels, forward = _panels(), _forward()
    default = combine_factors(
        panels, forward, method="ic", min_periods=10, diagnostics=False
    )
    explicit = combine_factors(
        panels, forward, method="ic", min_periods=10, diagnostics=False, horizon=1
    )

    pd.testing.assert_frame_equal(default.weights, explicit.weights)
