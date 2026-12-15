
# ============================================================
# 中文名称: Kakushadze Alpha #21
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第21号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #21.

Formula (paper appendix): complex piecewise; see paper
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 21.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    make_one,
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

ALPHA_ID = "alpha101_021"

__alpha_meta__ = {
    'id': 'alpha101_021',
    'nickname': 'Kakushadze Alpha #21',
    'theme': ['momentum', 'volatility'],
    'formula_latex': 'complex piecewise; see paper',
    'columns_required': ['close', 'volume'],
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
    volume = panel["volume"]
    adv20 = ts_mean(volume, 20)

    m8 = rolling_sum(close, 8) / 8.0
    s8 = ts_std(close, 8)
    m2 = rolling_sum(close, 2) / 2.0
    v_adv = safe_div(volume, adv20)
    cond_a = (m8 + s8) < m2
    cond_b = m2 < (m8 - s8)
    cond_c = (v_adv >= 1.0)
    one = make_one(close)
    out = where_ternary(cond_a, -1.0 * one, where_ternary(cond_b, one, where_ternary(cond_c, one, -1.0 * one)))
    # A NaN comparison is False, not NaN, so where_ternary's own
    # np.isfinite safety net never fires here: every branch is a pure
    # constant with no NaN dependency at all, so the whole chain stays
    # finite through warmup instead of NaN.
    return out.where(m8.notna() & s8.notna() & m2.notna() & v_adv.notna())
