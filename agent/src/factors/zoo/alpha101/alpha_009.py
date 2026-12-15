
# ============================================================
# 中文名称: Alpha #9 - 量价平滑差
# 简要说明: ((0 < ts_min(delta(close, 1), 5)) ? delta(close, 1) : ((ts_max(delta(close, 1), 5) < 0) ? delta(close, 1) : (-1 * delta(close, 1))))，条件方向价格变化。
# 典型用途: 在连续上涨或下跌趋势中跟随趋势，震荡市中反向操作。
# ============================================================
"""Kakushadze Alpha #9.

Formula (paper appendix): (0<ts_min(delta(close,1),5))?delta(close,1):((ts_max(delta(close,1),5)<0)?delta(close,1):(-1*delta(close,1)))
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 9.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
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

ALPHA_ID = "alpha101_009"

__alpha_meta__ = {
    'id': 'alpha101_009',
    'nickname': 'Kakushadze Alpha #9',
    'theme': ['momentum'],
    'formula_latex': '(0<ts_min(delta(close,1),5))?delta(close,1):((ts_max(delta(close,1),5)<0)?delta(close,1):(-1*delta(close,1)))',
    'columns_required': ['close'],
    'extras_required': [],
    'requires_sector': False,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 6,
    'notes': '',
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]


    d1 = delta(close, 1)
    min5 = ts_min(d1, 5)
    max5 = ts_max(d1, 5)
    cond1 = min5 > 0
    cond2 = max5 < 0
    out = where_ternary(cond1, d1, where_ternary(cond2, d1, -1.0 * d1))
    # A NaN comparison is False, not NaN, so where_ternary's own
    # np.isfinite safety net never fires here: the innermost fallback
    # only needs a 1-day delta and stays finite well before the 5-day
    # lookback is available, fabricating a signal during warmup instead
    # of NaN.
    return out.where(min5.notna() & max5.notna())
