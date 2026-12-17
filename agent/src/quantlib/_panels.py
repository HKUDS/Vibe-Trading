"""Common panel validation and finite numeric conversion."""

from numbers import Integral
from typing import Any

import numpy as np
import pandas as pd


def _check_panel(panel: pd.DataFrame, name: str) -> None:
    if not isinstance(panel, pd.DataFrame):
        raise ValueError(f"{name} must be an indexed DataFrame (time x asset)")
    if panel.empty or not panel.index.is_unique or not panel.columns.is_unique:
        raise ValueError(f"{name} must be nonempty with unique time/asset labels")


def _numeric(panel: pd.DataFrame, name: str) -> pd.DataFrame:
    _check_panel(panel, name)
    try:
        values = panel.to_numpy(dtype=float, na_value=np.nan)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain numeric values") from exc
    values = np.where(np.isfinite(values), values, np.nan)
    return pd.DataFrame(values, index=panel.index, columns=panel.columns)


def _positive_int(value: Any, name: str, minimum: int = 1) -> None:
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
