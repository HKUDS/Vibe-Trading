"""Shared backtest metrics, extracted from daily_portfolio.py for reuse.

Provides annualisation helpers, trade statistics, and full metric calculation.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backtest.metric_keys import DAILY_METRIC_DEFAULTS
from backtest.models import FillRecord, TradeRecord

# Return dispersion at or below this is float-error dust, not signal. It is the
# same practical-zero threshold the options engine already uses to declare a
# Sharpe ratio undefined; reusing it keeps the sentinel consistent across
# surfaces and tells a constant-return path (std ~1e-16) from a genuinely
# low-volatility one.
_DEGENERATE_DISPERSION_ATOL = 1e-12

# ─── Annualisation factor mapping ───

# Compatibility for callers with only a provider name. Instrument-aware paths
# use _market_bars_per_year directly. No independent source-specific bar table.
_SOURCE_MARKETS = {
    **dict.fromkeys(("tushare", "akshare", "futu", "baostock", "tencent", "eastmoney", "sina", "gildata"), "a_share"),
    **dict.fromkeys(("yfinance", "yahoo", "finnhub", "alphavantage", "tiingo", "fmp", "longbridge", "local"), "us_equity"),
    **dict.fromkeys(("okx", "ccxt", "binance", "nobitex", "wallex"), "crypto"),
    "mt5": "forex", "india_broker": "india_equity", "pykrx": "kr_equity", "b3_cotahist": "br_equity",
}

# Weekly and monthly bars count calendar periods, whatever the market's
# trading days: every week and every month holds one bar (#1479).
_CALENDAR_BARS_PER_YEAR = {"1W": 52, "1M": 12}


def _normalize_interval(interval: str) -> str:
    """Normalize project interval tokens for annualisation.

    Minute bars stay lowercase (``1m``); hour/day use the uppercase keys the
    table already stores (``1H`` / ``4H`` / ``1D``). Loaders accept both cases
    after the interval-map fixes; annualisation must too. ``1M`` is a month and
    is matched before the case fold, which would read it as a minute (#1479).
    """
    token = str(interval or "1D").strip()
    if token == "1M":
        return token
    lower = token.lower()
    if lower == "1w":
        return "1W"
    if lower in ("1m", "5m", "15m", "30m"):
        return lower
    if lower in ("1h", "4h", "1d"):
        return lower.upper()
    return token


def _market_bars_per_year(interval: str, market: str) -> int:
    """Count bars using market sessions, including a partial final intraday bar."""
    from src.data_gateway.calendars import _annual_sessions

    token = _normalize_interval(interval)
    if token in _CALENDAR_BARS_PER_YEAR:
        return _CALENDAR_BARS_PER_YEAR[token]
    days, minutes = _annual_sessions(market)
    width = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1H": 60, "4H": 240}.get(token)
    return days if width is None else days * ((minutes + width - 1) // width)


def calc_bars_per_year(interval: str = "1D", source: str = "tushare") -> int:
    """Number of bars per year for annualisation.

    Args:
        interval: Bar size (1m / 5m / 15m / 30m / 1H / 4H / 1D / 1W / 1M),
            case-insensitive like loaders accept (``1h`` → ``1H``, ``4h`` →
            ``4H``, ``1d`` → ``1D``) except ``1M``, which is a month.
        source: Data source (any VALID_SOURCES entry). Defaults to 252 days, 1 bar/day
            when source is missing from the table.

    Returns:
        Bars per year.
    """
    market = _SOURCE_MARKETS.get(str(source or "").strip().lower())
    if market is None:
        return _CALENDAR_BARS_PER_YEAR.get(_normalize_interval(interval), 252)
    return _market_bars_per_year(interval, market)


def trading_days_per_year(source: str | None) -> int:
    """Trading days a year for a data source, 252 when the source is unknown.

    Args:
        source: Data source name; aliases resolve like ``calc_bars_per_year``.

    Returns:
        Trading days per year.
    """
    return calc_bars_per_year("1D", source or "")


def effective_bars_per_year(index: Any, default: int = 252) -> int:
    """Bars per elapsed calendar year observed on ``index``.

    The cross-market annualisation convention. A basket that spans markets has
    no single per-market bar count — the runner signals that by passing
    ``bars_per_year=None`` — so the factor is measured from the series itself
    instead of assumed: bars observed divided by calendar years elapsed. Every
    consumer of ``bars_per_year=None`` (portfolio metrics, risk x-ray, options
    metrics, validation) resolves it through this one function, so the Sharpe,
    the annualised volatility, and the validation Sharpe in a single run card
    are annualised identically.

    Args:
        index: Datetime-like index of the series being annualised.
        default: Returned when the span cannot be measured (empty index, or an
            index whose difference carries no ``days``).

    Returns:
        Effective bars per year. A span shorter than one calendar day counts as
        one year, matching how a single-bar curve annualises to its own return.
    """
    n = len(index)
    if n == 0:
        return default
    try:
        diff = index[-1] - index[0]
    except (IndexError, TypeError):
        return default
    # ``diff.days`` truncates the fractional day off the span, which turns the
    # denominator into whole calendar days elapsed rather than the calendar
    # years this function's contract names — on an intraday series that
    # inflates the factor (72 hourly bars span 2d23h, not 2d).
    calendar_days = (
        diff.total_seconds() / 86400.0 if hasattr(diff, "total_seconds") else 0.0
    )
    years = calendar_days / 365.25 if calendar_days >= 1.0 else 1.0
    return int(n / years) if years > 0 else default


# ─── Sign-safe returns ───

_log = logging.getLogger(__name__)


def bar_returns(close: Any, *, label: str = "") -> Any:
    """Per-bar simple returns, defined only where the prior price is positive.

    ``close.pct_change()`` silently assumes ``price[t-1] > 0``. That holds for
    equities but not for instruments that can print zero or negative prices,
    such as European day-ahead power. As the divisor approaches zero an
    ordinary absolute move reads as an enormous *percentage* move, so a
    compounded aggregate explodes; at exactly zero the next bar is ``inf``,
    which ``fillna`` does not neutralise (it fills ``NaN``) and which collapses
    ``(1 + r).prod()`` to ``nan`` (#872).

    A return is therefore defined only when the previous price is finite and
    strictly positive. Otherwise it is undefined and reported as ``0.0``,
    never ``inf`` or ``nan``. For an all-positive series this is identical to
    ``pct_change().fillna(0.0)``, so ordinary equity/crypto runs are unchanged.

    The prior price is carried forward across gaps. ``pct_change`` did this
    implicitly via ``fill_method='pad'`` — its default on pandas < 3, removed
    in 3.0 — so *not* forwarding it would silently change every gapped series
    (a halt longer than ``_align``'s ``ffill_limit``, a thinly-traded symbol)
    and would make the bit-identity claim above false on the pinned pandas.
    Doing it here explicitly keeps that promise and, unlike the old default,
    gives the same answer on every supported pandas version. Note the effect
    is to attribute the whole across-gap move to the resumed bar; that is what
    a position held through the halt actually earned. Whether that is the right
    convention for *statistics* (it is not, for correlation — see
    ``correlation.py``, which drops the observation instead) is a separate
    question from whether this function may change it as a side effect.

    Args:
        close: Raw price ``Series`` or per-symbol ``DataFrame``.
        label: Optional name used when warning about undefined bars.

    Returns:
        Returns aligned to ``close``, with the first bar ``0.0``.
    """
    # ffill *then* shift: the divisor is the last known price, not NaN.
    prev = close.ffill().shift(1)
    # ``inf > 0`` is True, so finiteness has to be asserted, not assumed.
    usable_prev = np.isfinite(prev) & (prev > 0)
    positive_prev = prev.where(usable_prev)

    undefined = int((prev.notna() & ~usable_prev).to_numpy().sum())
    if undefined:
        # Silence is the actual hazard here: a wrong return is a wrong reported
        # number, not a crash, so the run has to say it defaulted.
        _log.warning(
            "%s: %d bar(s) follow a non-positive or non-finite prior price; "
            "their return is undefined and reported as 0.0 (issue #872)",
            label or "returns",
            undefined,
        )

    # ``close / prev - 1`` is exactly the expression ``pct_change`` uses, kept
    # verbatim so results for positive series are bit-identical, not merely
    # equal to within floating-point error.
    ret = close / positive_prev - 1
    return ret.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def entry_returns(
    close: pd.Series,
    open_: Optional[pd.Series] = None,
    traded: Optional[pd.Series] = None,
    *,
    label: str = "",
) -> pd.Series:
    """Per-bar returns of a position bought at the first traded bar's open.

    A benchmark starts from cash at the same moment the strategy does, before
    the first evaluated bar opens, and the earliest price it can buy at is that
    bar's open -- the price the engine itself fills the strategy at. Grading it
    from the previous close credits it with a move it could not have held
    (with a warm-up boundary that close is a warm-up bar), and grading it from
    the first close drops a move the strategy did hold.

    Args:
        close: Closes over the evaluated window; may carry a price through a
            short gap.
        open_: Opens on the same index. ``None``, NaN or a non-positive open
            means the position is bought at that bar's close instead.
        traded: Bars on which the instrument actually traded; defaults to
            ``close.notna()``. The first of them is the entry bar.
        label: Name for the non-positive-price warning in ``bar_returns``.

    Returns:
        Returns on ``close``'s index: 0.0 before the entry bar,
        ``close / open - 1`` on it, then ``bar_returns`` from its close on.
    """
    ret = bar_returns(close, label=label)
    traded = close.notna() if traded is None else traded.reindex(close.index).fillna(False).astype(bool)
    if not traded.any():
        return ret * 0.0
    entry = int(np.argmax(traded.to_numpy()))
    ret.iloc[:entry + 1] = 0.0
    if open_ is not None:
        entry_open = float(open_.reindex(close.index).iloc[entry])
        entry_close = float(close.iloc[entry])
        if np.isfinite(entry_open) and entry_open > 0 and np.isfinite(entry_close):
            ret.iloc[entry] = entry_close / entry_open - 1.0
    return ret


def buy_and_hold_return(close: Any) -> Optional[float]:
    """Total buy-and-hold return as a price relative, not a compounded product.

    ``(1 + close.pct_change()).prod() - 1`` telescopes to ``P_end / P_start - 1``
    only while every price is positive; once a near-zero price enters the
    series the product diverges from what a held position actually earned. On
    the reproduction in #872 it reported ``+39,560%`` where the price relative
    gives ``-42.7%``. This computes the price relative directly, so the two
    agree exactly for ordinary series and it stays honest for the rest.

    Args:
        close: Raw price series, already ``dropna()``-ed.

    Returns:
        Total return, or ``None`` when the entry price is not strictly
        positive and no honest percentage exists.
    """
    if len(close) < 2:
        return None
    first = float(close.iloc[0])
    last = float(close.iloc[-1])
    # ``inf > 0`` is True, so an infinite entry price would otherwise yield a
    # clean-looking -100% instead of "no honest percentage exists".
    if not (np.isfinite(first) and first > 0) or not np.isfinite(last):
        return None
    return last / first - 1.0


def win_rate_and_stats(trades: List[TradeRecord]) -> Dict[str, Optional[float]]:
    """Win rate and P&L statistics from completed trades.

    Args:
        trades: Completed round-trip trades.

    Returns:
        Dict with win_rate, profit_loss_ratio, max_consecutive_loss,
        avg_holding_bars, profit_factor. profit_loss_ratio and profit_factor
        are ``None`` when no trade lost, since both divide by the losses.
        Average holding bars includes valid zero-duration completed trades.
    """
    if not trades:
        return {
            "win_rate": 0.0,
            "profit_loss_ratio": 0.0,
            "max_consecutive_loss": 0,
            "avg_holding_bars": 0.0,
            "profit_factor": 0.0,
        }

    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl < 0]

    win_rate = len(wins) / len(trades)

    # With no losing trade both ratios have no denominator. 0.0 would read as
    # "no profit at all" and rank a run that never lost below every other run,
    # so they are None: an empty metrics.csv cell and null in JSON.
    avg_win = float(np.mean(wins)) if wins else 0.0
    avg_loss = abs(float(np.mean(losses))) if losses else 0.0
    profit_loss_ratio = avg_win / avg_loss if avg_loss > 1e-10 else None

    gross_profit = sum(wins) if wins else 0.0
    gross_loss = abs(sum(losses)) if losses else 0.0
    profit_factor = gross_profit / gross_loss if gross_loss > 1e-10 else None

    max_consec = 0
    cur_consec = 0
    for t in trades:
        if t.pnl < 0:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0

    # A completed same-bar trade has a valid zero duration and still counts
    # in the per-trade average. Keep excluding invalid negative durations.
    hold_bars = [t.holding_bars for t in trades if t.holding_bars >= 0]
    avg_holding = float(np.mean(hold_bars)) if hold_bars else 0.0

    return {
        "win_rate": win_rate,
        "profit_loss_ratio": (
            round(profit_loss_ratio, 4) if profit_loss_ratio is not None else None
        ),
        "max_consecutive_loss": max_consec,
        "avg_holding_bars": round(avg_holding, 1),
        "profit_factor": round(profit_factor, 4) if profit_factor is not None else None,
    }


def by_symbol_stats(trades: List[TradeRecord]) -> Dict[str, Dict[str, Any]]:
    """Per-symbol trade statistics.

    Args:
        trades: Completed round-trip trades.

    Returns:
        {symbol: {count, win_rate, total_pnl, avg_pnl}}.
    """
    groups: Dict[str, list] = {}
    for t in trades:
        groups.setdefault(t.symbol, []).append(t)

    result = {}
    for sym, sym_trades in groups.items():
        pnls = [t.pnl for t in sym_trades]
        wins = [p for p in pnls if p > 0]
        result[sym] = {
            "count": len(sym_trades),
            "win_rate": round(len(wins) / len(sym_trades), 4) if sym_trades else 0.0,
            "total_pnl": round(sum(pnls), 2),
            "avg_pnl": round(float(np.mean(pnls)), 2) if pnls else 0.0,
        }
    return result


def by_exit_reason_stats(trades: List[TradeRecord]) -> Dict[str, Dict[str, Any]]:
    """Per-exit-reason trade statistics.

    Args:
        trades: Completed round-trip trades.

    Returns:
        {reason: {count, total_pnl}}.
    """
    groups: Dict[str, list] = {}
    for t in trades:
        groups.setdefault(t.exit_reason, []).append(t)

    result = {}
    for reason, reason_trades in groups.items():
        pnls = [t.pnl for t in reason_trades]
        result[reason] = {
            "count": len(reason_trades),
            "total_pnl": round(sum(pnls), 2),
        }
    return result


def calc_turnover_series(positions: pd.DataFrame) -> pd.Series:
    """Per-bar weight-implied portfolio turnover from a position frame.

    Turnover for a bar is ``0.5 * sum_i |w_{t,i} - w_{t-1,i}|``, so a full
    rotation from one asset to another counts as 1.0 (matching the
    ``turnover_aware`` optimizer's convention). The first bar's turnover is
    ``0.5 * sum_i |w_{0,i}|``, treating the initial allocation as entry from
    cash. Turnover is measured on the weight frame the caller supplies. It
    does not know whether the execution engine filled, rounded, or rejected
    those target positions.

    Args:
        positions: Position-weight matrix (index=timestamp, columns=codes).

    Returns:
        Per-bar turnover series indexed like ``positions``; empty when the
        input is empty.
    """
    if positions is None or positions.empty:
        return pd.Series(dtype=float)
    filled = positions.fillna(0.0)
    prev = filled.shift(1).fillna(0.0)
    return 0.5 * (filled - prev).abs().sum(axis=1)


def calc_fill_turnover_series(
    fills: List[FillRecord],
    equity_curve: pd.Series,
) -> pd.Series:
    """Per-bar turnover from immutable execution-fill evidence."""
    if equity_curve is None or equity_curve.empty:
        return pd.Series(dtype=float)

    traded_margin = pd.Series(0.0, index=equity_curve.index, dtype=float)
    for fill in fills:
        try:
            margin_value = float(fill.margin)
        except (TypeError, ValueError):
            continue
        if (
            fill.timestamp in traded_margin.index
            and np.isfinite(margin_value)
            and margin_value > 0
        ):
            traded_margin.loc[fill.timestamp] += margin_value

    denominator = 2.0 * equity_curve.abs().replace(0.0, np.nan)
    return (traded_margin / denominator).replace([np.inf, -np.inf], np.nan).fillna(0.0)


def period_returns(equity_curve: pd.Series, initial_cash: float) -> pd.Series:
    """Per-bar returns seeded with the pre-first-bar cash mark.

    The account holds ``initial_cash`` before the first recorded bar, so the
    first return measures that bar's fill from cash rather than starting the
    series at a hard zero. ``prod(1 + r) - 1`` then reproduces
    ``equity[-1] / initial_cash - 1`` exactly, which is what ``total_return``
    and the drawdown path already assume. When the first bar carries no fill
    (equity == cash) the seed is 0 and the series matches a plain pct_change.
    """
    ret = equity_curve.pct_change(fill_method=None)
    if len(ret) and np.isfinite(initial_cash) and initial_cash > 0:
        ret.iloc[0] = equity_curve.iloc[0] / float(initial_cash) - 1.0
    return ret


def _tail_shape_metrics(
    port_ret: pd.Series, *, returns_finite: bool, threshold: float = 0.0
) -> Dict[str, Any]:
    """Omega ratio, tail ratio and return-distribution moments.

    Options and tail-sensitive research read the shape of the return
    distribution, not just its mean and variance. The Omega ratio is the gain
    mass above ``threshold`` over the loss mass below it; the tail ratio is the
    right-tail magnitude over the left-tail magnitude. Skew and excess kurtosis
    describe the asymmetry and tail weight that govern option-seller risk.

    Ratios that need a positive denominator (Omega's loss mass, the tail
    ratio's left tail) report ``None`` when that side is empty, matching the
    profit-factor convention. The sample moments report ``0.0`` when the sample
    is degenerate or too small, matching Sharpe/Sortino's non-finite handling.
    """
    if not returns_finite:
        return {
            "omega_ratio": None,
            "tail_ratio": None,
            "return_skew": 0.0,
            "return_kurtosis": 0.0,
        }

    ret = port_ret.to_numpy(dtype=float, copy=False)
    excess = ret - threshold
    gain_mass = float(excess[excess > 0].sum())
    loss_mass = float(-excess[excess < 0].sum())
    omega = gain_mass / loss_mass if loss_mass > 1e-12 else None

    if len(ret) >= 2:
        right_tail = abs(float(np.percentile(ret, 95)))
        left_tail = abs(float(np.percentile(ret, 5)))
        tail_ratio = right_tail / left_tail if left_tail > 1e-12 else None
    else:
        tail_ratio = None

    spread = float(np.std(ret))
    if len(ret) >= 3 and spread > 0:
        skew = float(pd.Series(ret).skew())
    else:
        skew = 0.0
    if len(ret) >= 4 and spread > 0:
        kurt = float(pd.Series(ret).kurt())
    else:
        kurt = 0.0
    if not np.isfinite(skew):
        skew = 0.0
    if not np.isfinite(kurt):
        kurt = 0.0

    return {
        "omega_ratio": omega,
        "tail_ratio": tail_ratio,
        "return_skew": skew,
        "return_kurtosis": kurt,
    }


def calc_metrics(
    equity_curve: pd.Series,
    trades: List[TradeRecord],
    initial_cash: float,
    bars_per_year: Optional[int] = 252,
    bench_ret: Optional[pd.Series] = None,
    positions: Optional[pd.DataFrame] = None,
    turnover_series: Optional[pd.Series] = None,
    bars_per_day: float = 1.0,
) -> Dict[str, Any]:
    """Full set of performance metrics.

    Args:
        equity_curve: Equity time series (index=timestamp, values=equity).
        trades: Completed round-trip trades.
        initial_cash: Starting capital.
        bars_per_year: Bars per year for annualisation. None = auto-detect
            from equity curve dates (calendar-day method, for cross-market).
        bench_ret: Benchmark per-bar return series (optional).
        positions: Position-weight frame used as a backward-compatible
            turnover fallback when ``turnover_series`` is not supplied.
        turnover_series: Actual per-bar execution turnover (optional). When
            supplied, it takes precedence over position-implied turnover.
        bars_per_day: Bars per trading day, to report ``avg_holding_days`` in
            days (24 for 1H crypto, 1/5 for weekly equity bars). The default
            1.0 leaves it in bars, which is days for daily bars.

    Returns:
        Metrics dictionary (compatible with daily_portfolio format).
    """
    if len(equity_curve) == 0:
        return _empty_metrics(initial_cash)

    n = len(equity_curve)

    # Calendar-day annualization for cross-market (bars_per_year=None)
    if bars_per_year is None:
        bpy = effective_bars_per_year(equity_curve.index)
    else:
        bpy = bars_per_year

    port_ret = period_returns(equity_curve, initial_cash).fillna(0.0)
    # Equity that touches zero then recovers (100 → 0 → 50) yields non-finite
    # pct_change values; options metrics already skip risk ratios in that case.
    returns_finite = bool(np.isfinite(port_ret.to_numpy(dtype=float, copy=False)).all())

    total_ret = float(equity_curve.iloc[-1] / initial_cash - 1)
    # A leveraged/short book can end at or below zero equity (``total_ret <= -1``).
    # ``(1 + total_ret) ** fractional`` would then raise a negative base to a
    # fractional power, which Python evaluates to a ``complex`` and crashes the
    # subsequent ``float(...)``. A total wipeout annualises to -100%.
    growth = 1 + total_ret
    if growth <= 0:
        ann_ret = -1.0
    else:
        # Explosive equity paths (e.g. 1 → 1e6 in a few bars) overflow
        # ``float(growth ** …)`` on CPython; treat as non-finite annualisation.
        try:
            ann_ret = float(growth ** (bpy / max(n, 1)) - 1)
        except OverflowError:
            ann_ret = float("inf")
        if not np.isfinite(ann_ret):
            ann_ret = float("inf")
    # ``Series.std()`` uses ddof=1, so a single-observation return series
    # (e.g. a one-bar backtest) yields NaN and poisons the Sharpe ratio.
    # Guard the small sample before calculating volatility.
    port_mean = float(port_ret.mean())
    vol = float(port_ret.std()) if len(port_ret) > 1 and returns_finite else 0.0
    # A one-bar series (n<2) or a constant-return path has no dispersion to
    # annualise; its std is zero, or float-error dust (~1e-16). Dividing by
    # that with the old ``vol + 1e-10`` guard reported a ~1.6-billion Sharpe
    # instead of the undefined sentinel. Only a denominator that is genuinely
    # non-zero earns a ratio; degenerate dispersion reports 0.0.
    dispersion_defined = vol > _DEGENERATE_DISPERSION_ATOL
    sharpe = (
        float(port_mean / vol * np.sqrt(bpy))
        if returns_finite and dispersion_defined
        else 0.0
    )
    if not np.isfinite(sharpe):
        sharpe = 0.0

    # Drawdown
    # The account starts at ``initial_cash`` before the first recorded bar, so
    # that value is the initial high-water mark.  Using only observed equity
    # understates a first-bar loss and makes drawdown nonsensical after equity
    # crosses zero.
    peak = equity_curve.cummax().clip(lower=float(initial_cash))
    dd = (equity_curve - peak) / peak.replace(0, 1)
    max_dd = float(dd.min())

    calmar = ann_ret / abs(max_dd) if abs(max_dd) > 1e-10 else 0.0
    if not np.isfinite(calmar):
        calmar = 0.0

    # Sortino: zero-target downside RMS, with all return periods in the divisor.
    if returns_finite:
        downside = port_ret[port_ret < 0]
        downside_deviation = (
            float(np.sqrt((downside**2).sum() / len(port_ret)))
            if len(downside) > 0
            else 1e-10  # Preserve the existing no-downside fallback.
        )
        sortino = float(port_ret.mean() / (downside_deviation + 1e-10) * np.sqrt(bpy))
    else:
        sortino = 0.0
    if not np.isfinite(sortino):
        sortino = 0.0

    trade_stats = win_rate_and_stats(trades)

    # Prefer execution-derived turnover; retain the position-frame fallback
    # for external callers of calc_metrics that do not have fill records.
    turnover_values = (
        turnover_series.reindex(equity_curve.index).fillna(0.0).clip(lower=0.0)
        if turnover_series is not None
        else calc_turnover_series(positions)
        if positions is not None
        else pd.Series(dtype=float)
    )
    avg_turnover = float(turnover_values.mean()) if len(turnover_values) > 0 else 0.0
    total_turnover = float(turnover_values.sum()) if len(turnover_values) > 0 else 0.0

    # Benchmark comparison
    bench_return = 0.0
    excess = 0.0
    ir = 0.0
    tracking_error = 0.0
    bench_beta = 0.0
    if bench_ret is not None and len(bench_ret) > 0:
        bench_return = float((1 + bench_ret).prod() - 1)
        excess = total_ret - bench_return
        aligned_bench = bench_ret.reindex(port_ret.index).fillna(0.0)
        active_ret = port_ret - aligned_bench
        active_mean = float(active_ret.mean())
        # Same ddof=1 small-sample guard as ``vol`` so the
        # information ratio stays finite for a single-observation series.
        active_std = float(active_ret.std()) if len(active_ret) > 1 and returns_finite else 0.0
        # Mirror Sharpe's degenerate-dispersion sentinel: a constant active
        # return path has nothing to annualise, so do not fabricate a ratio.
        active_dispersion_defined = active_std > _DEGENERATE_DISPERSION_ATOL
        ir = (
            float(active_mean / active_std * np.sqrt(bpy))
            if returns_finite and active_dispersion_defined
            else 0.0
        )
        if not np.isfinite(ir):
            ir = 0.0
        # The information ratio's own denominator, annualised. A
        # benchmark-relative mandate is written around this number, and it was
        # being computed and thrown away.
        tracking_error = active_std * np.sqrt(bpy) if returns_finite else 0.0
        if not np.isfinite(tracking_error):
            tracking_error = 0.0
        bench_var = float(aligned_bench.var()) if len(aligned_bench) > 1 else 0.0
        if returns_finite and bench_var > 0:
            covariance = float(port_ret.cov(aligned_bench))
            bench_beta = covariance / bench_var
            if not np.isfinite(bench_beta):
                bench_beta = 0.0

    tail_shape = _tail_shape_metrics(port_ret, returns_finite=returns_finite)

    return {
        "final_value": float(equity_curve.iloc[-1]),
        "total_return": total_ret,
        "annual_return": ann_ret,
        "max_drawdown": max_dd,
        "sharpe": sharpe,
        "calmar": round(calmar, 4),
        "sortino": round(sortino, 4),
        "win_rate": trade_stats["win_rate"],
        "profit_loss_ratio": trade_stats["profit_loss_ratio"],
        "profit_factor": trade_stats["profit_factor"],
        "max_consecutive_loss": trade_stats["max_consecutive_loss"],
        "avg_holding_days": (
            round(trade_stats["avg_holding_bars"] / bars_per_day, 2)
            if bars_per_day > 0 and bars_per_day != 1.0
            else trade_stats["avg_holding_bars"]
        ),
        "trade_count": len(trades),
        "benchmark_return": round(bench_return, 6),
        "excess_return": round(excess, 6),
        "information_ratio": round(ir, 4),
        "tracking_error": round(float(tracking_error), 6),
        "benchmark_beta": round(float(bench_beta), 4),
        "avg_turnover": round(avg_turnover, 6),
        "total_turnover": round(total_turnover, 6),
        "omega_ratio": tail_shape["omega_ratio"],
        "tail_ratio": tail_shape["tail_ratio"],
        "return_skew": tail_shape["return_skew"],
        "return_kurtosis": tail_shape["return_kurtosis"],
    }


def _empty_metrics(initial_cash: float) -> Dict[str, Any]:
    """Return zero-valued metrics when no data is available."""
    return {**DAILY_METRIC_DEFAULTS, "final_value": initial_cash}
