"""Causal indicators shared by research, trading tools and strategies."""

import numpy as np
import pandas as pd

__all__ = ["compute_rsi", "compute_bollinger", "compute_adx", "compute_obv"]

RSI_PERIOD = 14


def _wilder_average(values: pd.Series, period: int) -> pd.Series:
    """Seed with a simple mean, then recurse over observed values.

    Args:
        values: Gains or losses, possibly containing missing observations.
        period: Number of observations in the initial seed.

    Returns:
        Aligned averages, with warmup and missing observations left as NaN.
        Missing observations do not update the recursive state.
    """
    result = pd.Series(np.nan, index=values.index, dtype=float)
    positions = np.flatnonzero(values.notna().to_numpy())
    if len(positions) < period:
        return result
    # Advanced indexing creates a private buffer. Seed it in place, then
    # use pandas' native recursion on observations only, skipping gaps.
    tail = values.to_numpy(dtype=float, na_value=np.nan)[positions[period - 1 :]]
    # Keep the original seed precision, including float32 and nullable inputs.
    tail[0] = values.iloc[positions[:period]].mean()
    result.iloc[positions[period - 1 :]] = pd.Series(tail).ewm(alpha=1 / period, adjust=False).mean().to_numpy()
    return result


def compute_rsi(
    close: pd.Series,
    period: int = RSI_PERIOD,
    *,
    flat_value: float = np.nan,
) -> pd.Series:
    """Calculate SMA-seeded Wilder RSI without future bars.

    Args:
        close: Close prices in chronological order.
        period: Positive number of observed deltas used for warmup.
        flat_value: Value returned when both average gain and average loss are zero
            after warmup (defaults to NaN to preserve shadow-account conventions).

    Returns:
        RSI aligned with close, NaN during warmup or at a missing delta.
        Zero-loss uptrends evaluate to 100.0.

    Raises:
        ValueError: If period is not a positive integer.
    """
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    # Pandas differences on unsigned prices wrap a down move into a gain.
    if pd.api.types.is_unsigned_integer_dtype(close.dtype):
        close = close.astype(float)
    delta = close.diff()
    avg_gain = _wilder_average(delta.clip(lower=0), period)
    avg_loss = _wilder_average((-delta).clip(lower=0), period)
    rsi = 100 - 100 / (1 + avg_gain / avg_loss)
    if not np.isnan(flat_value):
        flat_mask = (avg_gain == 0) & (avg_loss == 0)
        rsi = rsi.where(~flat_mask, flat_value)
    return rsi


def compute_adx(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14
) -> pd.DataFrame:
    """Calculate directional movement using the skill’s adjusted EWM convention.

    Args:
        high: High prices.
        low: Low prices.
        close: Closing prices.
        period: Positive smoothing period.

    Returns:
        Aligned plus_di, minus_di and adx columns.

    Raises:
        ValueError: For invalid periods or mismatched indexes.
    """
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    if not (high.index.equals(close.index) and low.index.equals(close.index)):
        raise ValueError("high, low and close must share the same index")
    high, low, close = high.astype(float), low.astype(float), close.astype(float)
    prev_high = high.shift(1)
    prev_low = low.shift(1)
    prev_close = close.shift(1)

    # +DM / -DM
    up_move = high - prev_high
    down_move = prev_low - low

    plus_dm = pd.Series(0.0, index=high.index)
    minus_dm = pd.Series(0.0, index=high.index)
    plus_dm[(up_move > down_move) & (up_move > 0)] = up_move
    minus_dm[(down_move > up_move) & (down_move > 0)] = down_move

    # True Range
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    observed = high.notna() & low.notna() & close.notna()
    plus_dm, minus_dm, tr = (values.where(observed) for values in (plus_dm, minus_dm, tr))
    # Wilder 平滑
    alpha = 1 / period
    smoothed_tr = tr.ewm(alpha=alpha, min_periods=period).mean()
    smoothed_plus_dm = plus_dm.ewm(alpha=alpha, min_periods=period).mean()
    smoothed_minus_dm = minus_dm.ewm(alpha=alpha, min_periods=period).mean()

    # +DI / -DI
    plus_di = 100 * smoothed_plus_dm / smoothed_tr
    minus_di = 100 * smoothed_minus_dm / smoothed_tr

    # DX → ADX
    di_sum = plus_di + minus_di
    di_sum = di_sum.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / di_sum
    adx = dx.ewm(alpha=alpha, min_periods=period).mean()

    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": adx}).where(observed)


def compute_bollinger(
    close: pd.Series, window: int = 20, num_std: float = 2.0
) -> pd.DataFrame:
    """Calculate Bollinger bands with population standard deviation.

    Args:
        close: Closing prices.
        window: Rolling window length.
        num_std: Nonnegative band multiplier.

    Returns:
        Aligned bb_mid, bb_upper and bb_lower columns.

    Raises:
        ValueError: For invalid windows or multipliers.
    """
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise ValueError("window must be a positive integer")
    if isinstance(num_std, bool) or not np.isfinite(num_std) or num_std < 0:
        raise ValueError("num_std must be finite and nonnegative")
    mid = close.rolling(window).mean()
    std = close.rolling(window).std(ddof=0)
    return pd.DataFrame({
        "bb_mid": mid,
        "bb_upper": mid + num_std * std,
        "bb_lower": mid - num_std * std,
    })


def compute_obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Calculate on-balance volume from a zero starting value.

    Args:
        close: Closing prices.
        volume: Observed volume.

    Returns:
        Cumulative signed volume.

    Raises:
        ValueError: For mismatched indexes.
    """
    if not close.index.equals(volume.index):
        raise ValueError("close and volume must share the same index")
    close = close.astype(float)
    # Compare against the last observed close so a missing bar does not
    # swallow the next bar's signed volume. Missing bars stay NaN.
    sign = np.sign(close.ffill().diff()).where(close.notna() & volume.notna())
    observed_positions = np.flatnonzero(close.notna().to_numpy())
    if len(observed_positions):
        sign.iloc[observed_positions[0]] = 0.0
    signed = volume * sign
    return signed.cumsum().where(signed.notna())
