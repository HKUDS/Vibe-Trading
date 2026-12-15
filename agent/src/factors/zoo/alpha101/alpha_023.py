
# ============================================================
# 中文名称: Kakushadze Alpha #23
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第23号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #23.

Formula (paper appendix): ((sum(high,20)/20) < high) ? (-1*delta(high,2)) : 0
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 23.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    rank,
    rolling_sum,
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

ALPHA_ID = "alpha101_023"

__alpha_meta__ = {
    'id': 'alpha101_023',
    'nickname': 'Kakushadze Alpha #23',
    'theme': ['momentum'],
    'formula_latex': '((sum(high,20)/20) < high) ? (-1*delta(high,2)) : 0',
    'columns_required': ['high', 'close'],
    'extras_required': [],
    'requires_sector': False,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 20,
    'notes': '',
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    high = panel["high"]


    mh = rolling_sum(high, 20) / 20.0
    out = where_ternary(mh < high, -1.0 * delta(high, 2), 0.0 * close)
    # A NaN comparison is False, not NaN, so where_ternary's own
    # np.isfinite safety net never fires here: the else branch is 0.0
    # times a finite close, so it stays finite well before mh's 20-day
    # lookback is available, fabricating a signal during warmup instead
    # of NaN.
    return out.where(mh.notna())
