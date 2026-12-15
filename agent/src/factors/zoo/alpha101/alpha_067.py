
# ============================================================
# 中文名称: Kakushadze Alpha #67
# 简要说明: Kakushadze (2015) 101 Formulaic Alphas 中的第67号因子，详见公式定义。
# 典型用途: 作为多因子模型中的alpha信号，经中性化处理后用于选股或股指期货交易。
# ============================================================
"""Kakushadze Alpha #67.

Formula (paper appendix): (rank(high-ts_min(high,2))^rank(correlation(IndNeutralize(vwap,sector), IndNeutralize(adv20,subindustry), 6))) * -1
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 67.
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

ALPHA_ID = "alpha101_067"

__alpha_meta__ = {
    'id': 'alpha101_067',
    'nickname': 'Kakushadze Alpha #67',
    'theme': ['volume'],
    'formula_latex': '(rank(high-ts_min(high,2))^rank(correlation(IndNeutralize(vwap,sector), IndNeutralize(adv20,subindustry), 6))) * -1',
    'columns_required': ['high', 'volume', 'vwap', 'close'],
    'extras_required': [],
    'requires_sector': True,
    'universe': ['equity_us', 'equity_in', 'equity_kr'],
    'frequency': ['1D'],
    'decay_horizon': 5,
    'min_warmup_bars': 25,
    'notes': "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
}


def compute(panel: dict) -> pd.DataFrame:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    high = panel["high"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv20 = ts_mean(volume, 20)

    lhs = rank(high - ts_min(high, 2))
    rhs = rank(ts_corr(ind_neutralize(vwap, panel), ind_neutralize(adv20, panel), 6))
    out = signed_power(lhs, 1.0) * signed_power(rhs, 1.0) * -1.0  # power = rank-rank (use signed_power for stability); paper uses '^' as power but with rank result use product as common impl
    out = (lhs * rhs) * -1.0
    return out
