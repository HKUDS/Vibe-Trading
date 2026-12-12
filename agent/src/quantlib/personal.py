"""Causal inputs and portable execution rules for a personal strategy."""

import numpy as np
import pandas as pd

from .indicators import compute_rsi


def features(frame: pd.DataFrame, benchmark: pd.Series) -> pd.DataFrame:
    """Construct features known at each close, for the following open.

    Args:
        frame: Point-in-time OHLCV history in local session order.
        benchmark: Reference closes on the same market.

    Returns:
        Feature rows indexed by observation date, including missing warmup values.
    """
    c = frame["close"].astype(float)
    v = frame["volume"].astype(float)
    one = c.pct_change(fill_method=None)
    result = pd.DataFrame({
        "r1": one, "r5": c.pct_change(5, fill_method=None), "r20": c.pct_change(20, fill_method=None),
        "rsi14": compute_rsi(c, flat_value=50),
        "ma20": c / c.rolling(20).mean() - 1, "ma60": c / c.rolling(60).mean() - 1,
        "volatility": one.rolling(20).std(), "volume5": v / v.rolling(5).mean(),
        "volume20": v / v.rolling(20).mean(), "gap": frame["open"] / c.shift() - 1,
        "drawdown": c / c.rolling(252).max() - 1,
        "market20": benchmark.astype(float).pct_change(20, fill_method=None).reindex(c.index),
    })
    result.iloc[:259] = np.nan
    return result.replace([np.inf, -np.inf], np.nan)


def score(frame, leaves):
    """Evaluate serialized tree paths without loading a pickled model.

    Args:
        frame: Dated feature rows.
        leaves: Disjoint paths with probability and stable leaf ID.

    Returns:
        A dated rank per qualifying row, NaN on all other rows.
    """
    output = pd.Series(np.nan, index=frame.index)
    valid = frame.notna().all(axis=1)
    for index, leaf in enumerate(leaves):
        mask = valid.copy()
        for feature, left, threshold in leaf["conditions"]:
            values = frame[feature].astype(np.float32).astype(float)
            mask &= values.le(threshold) if left else values.gt(threshold)
        output.loc[mask] = index
    return output


def generate(data_map, model):
    """Produce backtest weights from a portable strategy using only trailing data.

    Args:
        data_map: Symbol keyed OHLCV frames, including the declared market reference.
        model: Frozen rules, risk settings, membership dates and trading frequency.

    Returns:
        Per-symbol close signals for the backtest's next-session open.
    """
    benchmark = data_map[model["benchmark"]]["close"]
    codes = sorted(model["universe"])
    if set(data_map) != set(codes) | {model["benchmark"]}:
        raise ValueError("personal_universe_mismatch")
    ranks = pd.DataFrame({c: score(features(data_map[c], benchmark), model["leaves"]) for c in codes})
    closes = pd.DataFrame({c: data_map[c]["close"] for c in codes}).reindex(ranks.index)
    targets = pd.DataFrame(0.0, columns=list(data_map), index=ranks.index)
    active = {}
    tokens = 0.0
    for i, day in enumerate(ranks.index):
        label = day.date().isoformat()
        if label < model["signal_start"]:
            continue
        pool = [c for c in codes if c not in active and model["universe"][c] <= label]
        tokens += model["rate"] * len(pool)
        for c, (entry, high) in list(active.items()):
            price = closes.at[day, c]
            high = max(high, price)
            active[c] = entry, high
            if i - entry >= model["hold"] or price < high * (1 - model["stop"]):
                del active[c]
        ranked = sorted((ranks.at[day, c], c) for c in pool if pd.notna(ranks.at[day, c]))
        for _, c in ranked[:min(int(tokens), model["cap"])]:
            active[c] = i, 0.0
            tokens -= 1
        for c in active:
            targets.at[day, c] = model["weight"]
    return {c: targets[c].reindex(frame.index, fill_value=0.0) for c, frame in data_map.items()}
