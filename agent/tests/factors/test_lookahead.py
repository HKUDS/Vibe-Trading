"""Corrupt the future and compare every pre-cutoff factor value and NaN mask."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.factors.registry import get_default_registry


# ---------------------------------------------------------------- constants


N_ROWS = 300
N_SYMS = 10
PROBE_T = 260  # row whose value must be invariant under future edits
PERTURB_FROM = PROBE_T + 1
PERTURB_VALUE = 1e10  # sentinel; alternates with NaN per column


# ---------------------------------------------------------------- fixtures


def _baseline_panel(seed: int = 0) -> dict[str, pd.DataFrame]:
    """Synthetic, reproducible OHLCV+amount+sector panel.

    Returns wide DataFrames with ``index = DatetimeIndex`` and
    ``columns = [SYM0..SYM9]`` so each registered alpha receives the
    shape it expects.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=N_ROWS, freq="D")
    cols = [f"SYM{i}" for i in range(N_SYMS)]

    # Random walk close, derive others to keep them positive and sensible.
    close = (
        pd.DataFrame(
            100.0 + np.cumsum(rng.normal(0.0, 1.0, size=(N_ROWS, N_SYMS)), axis=0),
            index=idx,
            columns=cols,
        ).abs()
        + 1.0
    )
    open_ = close.shift(1).fillna(close.iloc[0])
    high = pd.DataFrame(
        np.maximum(close.to_numpy(), open_.to_numpy()) + rng.uniform(0.0, 1.0, size=(N_ROWS, N_SYMS)),
        index=idx,
        columns=cols,
    )
    low = (
        pd.DataFrame(
            np.minimum(close.to_numpy(), open_.to_numpy()) - rng.uniform(0.0, 1.0, size=(N_ROWS, N_SYMS)),
            index=idx,
            columns=cols,
        ).abs()
        + 0.01
    )
    volume = pd.DataFrame(
        rng.integers(1_000, 100_000, size=(N_ROWS, N_SYMS)).astype(float),
        index=idx,
        columns=cols,
    )
    amount = volume * close
    vwap = (high + low + close + open_) / 4.0

    return {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "amount": amount,
        "vwap": vwap,
    }


def _attach_sector(panel: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Add a synthetic sector tag DataFrame in-place (returns new dict)."""
    close = panel["close"]
    sectors = ["A", "B", "C"]
    sector_grid = np.array(
        [sectors[i % len(sectors)] for i in range(close.shape[1])],
        dtype=object,
    )
    sector_df = pd.DataFrame(
        np.broadcast_to(sector_grid, close.shape).copy(),
        index=close.index,
        columns=close.columns,
    )
    out = dict(panel)
    out["sector"] = sector_df
    return out


def _corrupt_future(panel: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Return a deep copy where rows ``>= PERTURB_FROM`` are sentinel-poisoned."""
    out: dict[str, pd.DataFrame] = {}
    for key, df in panel.items():
        if key == "sector":
            # leave categorical tags alone — they never have a forward leak
            out[key] = df.copy()
            continue
        clone = df.copy()
        # Alternate NaN and absurd-value columns so both representations get coverage.
        for j, col in enumerate(clone.columns):
            if j % 2 == 0:
                clone.iloc[PERTURB_FROM:, j] = np.nan
            else:
                # Distinct declining paths keep cross-sectional 52-week-high
                # scores defined after the initial extreme, even with NaN peers.
                times = np.arange(len(clone) - PERTURB_FROM)
                clone.iloc[PERTURB_FROM:, j] = PERTURB_VALUE / (1 + times * (j + 1))
        out[key] = clone
    return out


# ---------------------------------------------------------------- parametrize


def _inputs(alpha_id, meta):
    panel = _baseline_panel()
    close = panel["close"]
    rng = np.random.default_rng(42)
    for field in meta["columns_required"]:
        if field.startswith(("fund:", "val:")):
            panel[field] = pd.DataFrame(rng.uniform(1, 100, close.shape), index=close.index, columns=close.columns)
    for field in meta.get("extras_required", []):
        if field in {"mkt_ret", "smb", "hml"}:
            daily = rng.normal(0, 0.01, (len(close), 1))
            panel[field] = pd.DataFrame(np.tile(daily, (1, close.shape[1])), index=close.index, columns=close.columns)
    if alpha_id == "gtja191_149":
        # Downside beta needs 252 declines, not just 252 calendar rows.
        declines = rng.uniform(-0.005, -0.001, (len(close), 1))
        index = np.cumprod(1 + declines, axis=0)
        panel["benchmark_close"] = pd.DataFrame(
            np.tile(index, (1, close.shape[1])), index=close.index, columns=close.columns
        )
    if alpha_id == "alpha101_096":
        # A trending cross-sectional rank can make every short correlation undefined.
        panel["vwap"] = close * rng.uniform(0.75, 1.25, close.shape)
        panel["high"] = np.maximum(panel["high"], panel["vwap"])
        panel["low"] = np.minimum(panel["low"], panel["vwap"])
    return _attach_sector(panel) if meta.get("requires_sector") else panel


@pytest.mark.parametrize("alpha_id", get_default_registry().list())
def test_alpha_has_no_lookahead(alpha_id: str) -> None:
    """Verify that future inputs cannot change any historical factor value."""
    registry = get_default_registry()
    baseline = _inputs(alpha_id, registry.get(alpha_id).meta)
    reference = registry.compute(alpha_id, baseline).iloc[:PERTURB_FROM]
    corrupted = registry.compute(alpha_id, _corrupt_future(baseline)).iloc[:PERTURB_FROM]
    assert np.isfinite(reference.to_numpy(dtype=float)).any(), f"{alpha_id}: no usable pre-cutoff observations"
    pd.testing.assert_frame_equal(reference, corrupted, rtol=1e-9, atol=1e-9, obj=alpha_id)
