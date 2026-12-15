
# ============================================================
# 中文名称: Alpha #7 - VWAP动量
# 简要说明: ((adv20 < volume) ? ((-1 * ts_rank(abs(delta(close, 7)), 60)) * sign(delta(close, 7))) : (-1 * volume))，条件量价动量。
# 典型用途: 放量条件下跟踪趋势方向，缩量条件下做空成交量本身。
# ============================================================
"""Kakushadze Alpha #7.

Formula (paper appendix): (adv20<volume)?((-1*ts_rank(abs(delta(close,7)),60))*sign(delta(close,7))):(-1)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 7.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    make_one,
    rank,
    safe_div,
    scale,
    signed_power,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_max,
    ts_mean,
    ts_min,
    ts_rank,
    ts_std,
    where_ternary,
)

ALPHA_ID = "alpha101_007"

__alpha_meta__ = {
    'id': 'alpha101_007',
    'nickname': 'Kakushadze Alpha #7',
    'theme': ['momentum', 'volume'],
    'formula_latex': '(adv20<volume)?((-1*ts_rank(abs(delta(close,7)),60))*sign(delta(close,7))):(-1)',
    'columns_required': ['close', 'volume'],
    'extras_required': [],
    'requires_sector': False,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 67,
    'notes': '',
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    volume = panel["volume"]
    adv20 = ts_mean(volume, 20)

    d7 = delta(close, 7)
    expr = (-1.0 * ts_rank(d7.abs(), 60)) * np.sign(d7)
    out = where_ternary(adv20 < volume, expr, -1.0 * make_one(close))
    # A NaN comparison is False, not NaN, so where_ternary's own
    # np.isfinite safety net never fires here: the else branch is a
    # constant with no NaN dependency, so it stays finite well before
    # adv20's 20-day lookback is available, fabricating a signal during
    # the declared warmup instead of NaN.
    return out.where(adv20.notna())
