"""Allowlisted factor transforms. Compare only training and validation ranks."""

from typing import Literal
from pydantic import Field
from .thesis_case import _Model
from .trained import digest


class Formula(_Model):
    field: Literal["open", "high", "low", "close", "volume"]
    operator: Literal["delta", "ts_mean", "ts_std", "ts_rank", "rank"]
    window: int = Field(ge=1, le=120)
    scale: float = Field(gt=0, le=10000)


def compute(f, bars):
    import pandas as pd
    from src.factors import base

    frame = pd.DataFrame(bars).pivot(index="day", columns="symbol", values=f.field).sort_index()
    values = base.rank(frame) if f.operator == "rank" else getattr(base, f.operator)(frame, f.window)
    return values * f.scale


def similarity(f, prior, bars):
    import numpy as np

    a = compute(f, bars)
    result = []
    for spec in prior:
        other = Formula.model_validate(spec)
        b = compute(other, bars)
        paired = a.notna() & b.notna()
        x, y = a.where(paired).rank(axis=1), b.where(paired).rank(axis=1)
        score = x.corrwith(y, axis=1).dropna()
        held = x.rank(axis=1, ascending=False, method="first").le(1)
        alt = y.rank(axis=1, ascending=False, method="first").le(1)
        result.append(
            dict(
                fingerprint=digest(spec),
                same=other.operator == f.operator
                and other.field == f.field
                and (other.window == f.window or f.operator == "rank"),
                rank_correlation=float(score.mean()) if len(score) and np.isfinite(score.mean()) else None,
                overlap=float((held & alt).sum().sum() / max(1, held.sum().sum())),
            )
        )
    return result


def materialize(f, bars, name):
    scores = compute(f, bars)
    return [
        dict(b, **{name: float(scores.at[b["day"], b["symbol"]])}) for b in bars if scores.loc[b["day"]].notna().all()
    ]
