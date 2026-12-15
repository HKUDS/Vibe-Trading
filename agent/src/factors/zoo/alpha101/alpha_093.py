
# ============================================================
# 中文名称: Kakushadze Alpha #93
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第93号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #93.

Formula (paper appendix): Ts_Rank(decay_linear(correlation(IndNeutralize(vwap, industry), adv81, 17), 20), 8) / rank(decay_linear(delta(0.524*close+0.476*vwap, 3), 16))
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 93.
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

ALPHA_ID = "alpha101_093"

__alpha_meta__ = {
    'id': 'alpha101_093',
    'nickname': 'Kakushadze Alpha #93',
    'theme': ['volume'],
    'formula_latex': 'Ts_Rank(decay_linear(correlation(IndNeutralize(vwap, industry), adv81, 17), 20), 8) / rank(decay_linear(delta(0.524*close+0.476*vwap, 3), 16))',
    'columns_required': ['close', 'volume', 'vwap'],
    'extras_required': [],
    'requires_sector': True,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 123,
    'notes': "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv81 = ts_mean(volume, 81)

    a = ts_rank(decay_linear(ts_corr(ind_neutralize(vwap, panel), adv81, 17), 20), 8)
    mix = close * 0.524434 + vwap * (1.0 - 0.524434)
    b = rank(decay_linear(delta(mix, 3), 16))
    out = safe_div(a, b)
    return out
