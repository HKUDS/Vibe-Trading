
# ============================================================
# 中文名称: Kakushadze Alpha #97
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第97号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #97.

Formula (paper appendix): (rank(decay_linear(delta(IndNeutralize(0.721*low+0.279*vwap, industry),3),20)) - Ts_Rank(decay_linear(Ts_Rank(correlation(Ts_Rank(low,8), Ts_Rank(adv60,17), 5), 19), 16),7)) * -1
Windows in the paper: delta 3.3705, decay_linear 20.4523, Ts_Rank(low) 7.87871, Ts_Rank(adv60) 17.255,
correlation 4.97547, inner Ts_Rank 18.5925, decay_linear 15.7152, outer Ts_Rank 6.71659.
The paper rounds fractional windows down; this file rounds them to the nearest day.
So the outer Ts_Rank takes 7 days, where rounding down would give 6.
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 97.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    ind_neutralize,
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
)

ALPHA_ID = "alpha101_097"

__alpha_meta__ = {
    'id': 'alpha101_097',
    'nickname': 'Kakushadze Alpha #97',
    'theme': ['volume'],
    'formula_latex': '(rank(decay_linear(delta(IndNeutralize(0.721*low+0.279*vwap, industry),3),20)) - Ts_Rank(decay_linear(Ts_Rank(correlation(Ts_Rank(low,8), Ts_Rank(adv60,17), 5), 19), 16),7)) * -1',
    'columns_required': ['low', 'volume', 'vwap', 'close'],
    'extras_required': [],
    'requires_sector': True,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 119,
    'notes': "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    low = panel["low"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv60 = ts_mean(volume, 60)

    mix = low * 0.721001 + vwap * (1.0 - 0.721001)
    a = rank(decay_linear(delta(ind_neutralize(mix, panel), 3), 20))
    b = ts_rank(decay_linear(ts_rank(ts_corr(ts_rank(low, 8), ts_rank(adv60, 17), 5), 19), 16), 7)
    out = (a - b) * -1.0
    return out
