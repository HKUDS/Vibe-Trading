
# ============================================================
# 中文名称: Kakushadze Alpha #79
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第79号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #79.

Formula (paper appendix): rank(delta(IndNeutralize(0.607*close+0.393*open, sector), 1)) < rank(correlation(Ts_Rank(vwap,4), Ts_Rank(adv150,9), 15))
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 79.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.base import (
    decay_linear,
    delta,
    ind_neutralize,
    observed_over,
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

ALPHA_ID = "alpha101_079"

__alpha_meta__ = {
    'id': 'alpha101_079',
    'nickname': 'Kakushadze Alpha #79',
    'theme': ['volume', 'momentum'],
    'formula_latex': 'rank(delta(IndNeutralize(0.607*close+0.393*open, sector), 1)) < rank(correlation(Ts_Rank(vwap,4), Ts_Rank(adv150,9), 15))',
    'columns_required': ['open', 'close', 'volume', 'vwap'],
    'extras_required': [],
    'requires_sector': True,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 172,
    'notes': "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    open_ = panel["open"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv150 = ts_mean(volume, 150)

    mix = close * 0.60733 + open_ * (1.0 - 0.60733)
    lhs = rank(delta(ind_neutralize(mix, panel), 1))
    rhs = rank(ts_corr(ts_rank(vwap, 4), ts_rank(adv150, 9), 15))
    out = (lhs < rhs).astype(float)
    # Reach of each input through the nested windows; a gap inside it is not a verdict (#1463).
    # volume: adv150 + ts_rank 9 + corr 15; vwap: ts_rank 4 + corr 15; close/open: delta 1.
    return out.where(observed_over((volume, 172), (vwap, 18), (close, 2), (open_, 2)))
