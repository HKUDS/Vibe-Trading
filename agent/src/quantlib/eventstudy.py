"""Event study: abnormal returns around a dated corporate or macro event.

The question this answers is "did the market react to the event, beyond what it
would have done anyway", and the whole method is the *beyond* clause. A raw
return around an earnings date is not evidence of anything: the index moved too.
So a normal-return model is fitted on a window that ends before the event, and
what the model fails to explain during the event window is the abnormal return.

    AR_{i,t}  = R_{i,t} - E[R_{i,t}]          (abnormal return, one day)
    CAR_i     = sum over the event window      (one event's cumulative reaction)
    CAAR      = mean CAR across events         (the sample's average reaction)

THE ESTIMATION WINDOW MUST NOT TOUCH THE EVENT WINDOW
-----------------------------------------------------
If the event's own returns are inside the sample the model was fitted on, the
model has partly learned the event, the residual shrinks toward zero, and the
study under-reports its own finding. :data:`DEFAULT_ESTIMATION_GAP` puts rows
between the two windows, and an overlap is an error rather than a warning.

DAYS ARE ROWS, NOT CALENDAR DAYS
--------------------------------
Relative day ``-1`` means "the row before the event row" in the supplied return
frame. With daily bars that is the previous trading day, which is what event
studies mean by ``t-1``. A frame with gaps, or with a different bar size, shifts
that meaning; the caller owns the frame's spacing.

WHY THREE TEST STATISTICS
-------------------------
``t_statistic``
    Plain cross-sectional t-test on the CARs. Assumes the events are independent
    and equally variable. Fine for a quick read, wrong when a few volatile names
    dominate the sample.

``patell_z``
    Standardises each event's CAR by the standard error the estimation window
    implies for it, including the prediction error of the estimated parameters
    and the covariance that error induces across the window's days.
    Corrects for cross-sectional differences in volatility, but still assumes
    event-window variance equals estimation-window variance.

``bmp_z``
    Boehmer-Musumeci-Poulsen. Standardises like Patell, then takes the
    cross-sectional variance *of the standardised values*. This is the one that
    survives event-induced variance -- events routinely raise volatility, which
    inflates Patell's rejection rate. When the three disagree, BMP is the one to
    report.

None of the three fixes cross-sectional correlation from events that share a
date; clustered event dates need a calendar-time portfolio instead, and this
module says so via :attr:`EventStudyResult.shared_event_dates` rather than
silently reporting an over-confident z.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata, t as student_t

__all__ = [
    "DEFAULT_ESTIMATION_GAP",
    "DEFAULT_ESTIMATION_WINDOW",
    "DEFAULT_EVENT_WINDOW",
    "MIN_ESTIMATION_OBSERVATIONS",
    "NORMAL_RETURN_MODELS",
    "EventOutcome",
    "EventStudyResult",
    "MarketModelFit",
    "estimate_market_model",
    "event_study",
]

#: Rows placed between the end of the estimation window and the start of the
#: event window, so no event-window return can inform the model fitted on it.
DEFAULT_ESTIMATION_GAP: int = 10

#: Rows used to fit the normal-return model.
DEFAULT_ESTIMATION_WINDOW: int = 120

#: Event window in relative rows, inclusive on both ends.
DEFAULT_EVENT_WINDOW: tuple[int, int] = (-5, 5)

#: Fewest estimation observations that still leave the residual variance and the
#: Patell correction meaningful. Below this an event is dropped, not fitted.
MIN_ESTIMATION_OBSERVATIONS: int = 30

#: Normal-return models understood by :func:`event_study`.
#:
#: ``market``          OLS of asset on market: E[R] = alpha + beta * R_m.
#: ``market_adjusted`` beta fixed at 1, alpha at 0: E[R] = R_m. No estimation
#:                     window is needed for the mean, but one is still required
#:                     for the residual variance the tests are scaled by.
#: ``mean_adjusted``   E[R] = mean of the estimation window. Ignores the market.
NORMAL_RETURN_MODELS: tuple[str, ...] = ("market", "market_adjusted", "mean_adjusted")

#: Parameters estimated by each normal-return model: the ``k`` in the residual
#: degrees of freedom ``n - k`` that :func:`estimate_market_model` divides by and
#: the Patell correction ``df / (df - 2)`` reads back. One table, both uses.
_MODEL_PARAMETER_COUNT: dict[str, int] = {
    "market": 2,
    "market_adjusted": 0,
    "mean_adjusted": 1,
}


@dataclass(frozen=True)
class MarketModelFit:
    """Normal-return model fitted on one asset's estimation window.

    Attributes:
        alpha: Intercept. Zero by construction for the non-OLS models.
        beta: Market sensitivity. One for ``market_adjusted``, zero for
            ``mean_adjusted``.
        residual_std: Standard deviation of the estimation-window residuals,
            with the model's degrees of freedom removed.
        observations: Estimation-window rows actually used.
        market_mean: Mean market return over the estimation window, needed by
            the Patell prediction-error correction.
        market_sum_squares: Sum of squared market deviations over the estimation
            window, likewise.
        model: Which entry of :data:`NORMAL_RETURN_MODELS` was fitted.
    """

    alpha: float
    beta: float
    residual_std: float
    observations: int
    market_mean: float
    market_sum_squares: float
    model: str


@dataclass(frozen=True)
class EventOutcome:
    """One event's abnormal returns and cumulative reaction.

    Attributes:
        symbol: Asset the event belongs to.
        event_date: Index label the event was anchored on.
        abnormal_returns: Abnormal return per relative day, indexed by relative
            day, ordered from the window's first day to its last.
        car: Cumulative abnormal return over the whole event window.
        car_std_error: Standard error of ``car`` implied by the estimation
            window, including the prediction error of the estimated parameters
            and its covariance across the window's days.
        standardised_car: ``car / car_std_error``. This is the quantity BMP
            takes a cross-sectional variance of.
        fit: The normal-return model behind these numbers.
    """

    symbol: str
    event_date: object
    abnormal_returns: pd.Series
    car: float
    car_std_error: float
    standardised_car: float
    fit: MarketModelFit


@dataclass(frozen=True)
class EventStudyResult:
    """Aggregate reaction across every event that could be measured.

    Attributes:
        event_window: The ``(start, end)`` relative-row window, inclusive.
        events: Per-event outcomes, in input order, for events that survived.
        dropped: ``(symbol, event_date, reason)`` for each event that could not
            be measured. Never silently omitted -- a study over 40 events of
            which 18 were dropped is a different study.
        aar: Average abnormal return per relative day.
        caar: Cumulative average abnormal return per relative day, the running
            sum of ``aar`` across the window.
        caar_total: ``caar`` at the window's last day, the headline number.
        t_statistic: Cross-sectional t-test on the CARs.
        t_p_value: Two-sided p-value of ``t_statistic``.
        patell_z: Patell standardised-residual z.
        patell_p_value: Two-sided p-value of ``patell_z``.
        bmp_z: Boehmer-Musumeci-Poulsen standardised cross-sectional z.
        bmp_p_value: Two-sided p-value of ``bmp_z``.
        shared_event_dates: Event dates carried by more than one event. Non-empty
            means the events overlap in calendar time, the independence every
            statistic here assumes is violated, and the p-values are optimistic.
        corrado_rank_z: Corrado non-parametric rank test z-statistic.
        corrado_rank_p_value: Two-sided p-value of ``corrado_rank_z``.
        cowan_sign_z: Cowan generalized sign test z-statistic.
        cowan_sign_p_value: Two-sided p-value of ``cowan_sign_z``.
        positive_car_fraction: Fraction of events with positive cumulative abnormal return.
    """

    event_window: tuple[int, int]
    events: tuple[EventOutcome, ...]
    dropped: tuple[tuple[str, object, str], ...]
    aar: pd.Series
    caar: pd.Series
    caar_total: float
    t_statistic: float
    t_p_value: float
    patell_z: float
    patell_p_value: float
    bmp_z: float
    bmp_p_value: float
    shared_event_dates: tuple[object, ...]
    corrado_rank_z: float
    corrado_rank_p_value: float
    cowan_sign_z: float
    cowan_sign_p_value: float
    positive_car_fraction: float


def estimate_market_model(
    asset_returns: pd.Series | np.ndarray | Sequence[float],
    market_returns: pd.Series | np.ndarray | Sequence[float],
    model: str = "market",
) -> MarketModelFit:
    """Fit a normal-return model on an estimation window.

    Args:
        asset_returns: Asset returns over the estimation window.
        market_returns: Market returns over the same window, same length and
            same order.
        model: One of :data:`NORMAL_RETURN_MODELS`.

    Returns:
        A :class:`MarketModelFit`.

    Raises:
        ValueError: If ``model`` is unknown, the two series differ in length,
            fewer than :data:`MIN_ESTIMATION_OBSERVATIONS` finite pairs survive,
            or the market series has no variation at all under the ``market``
            model (beta would be undefined).
    """
    if model not in NORMAL_RETURN_MODELS:
        raise ValueError(
            f"model must be one of {NORMAL_RETURN_MODELS}, got {model!r}"
        )

    asset = np.asarray(asset_returns, dtype=float).ravel()
    market = np.asarray(market_returns, dtype=float).ravel()
    if asset.size != market.size:
        raise ValueError(
            f"asset and market must be the same length, got {asset.size} and {market.size}"
        )

    keep = np.isfinite(asset) & np.isfinite(market)
    asset, market = asset[keep], market[keep]
    n = asset.size
    if n < MIN_ESTIMATION_OBSERVATIONS:
        raise ValueError(
            f"estimation window needs at least {MIN_ESTIMATION_OBSERVATIONS} "
            f"finite observations, got {n}"
        )

    market_mean = float(market.mean())
    market_sum_squares = float(np.sum((market - market_mean) ** 2))

    if model == "market":
        if market_sum_squares <= 0.0:
            raise ValueError(
                "market returns are constant over the estimation window, so beta "
                "is not identified; use model='mean_adjusted'"
            )
        beta = float(np.sum((market - market_mean) * (asset - asset.mean())) / market_sum_squares)
        alpha = float(asset.mean() - beta * market_mean)
        residuals = asset - (alpha + beta * market)
    elif model == "market_adjusted":
        alpha, beta = 0.0, 1.0
        residuals = asset - market
    else:  # mean_adjusted
        alpha, beta = float(asset.mean()), 0.0
        residuals = asset - alpha

    dof = n - _MODEL_PARAMETER_COUNT[model]
    residual_std = float(np.sqrt(np.sum(residuals**2) / dof)) if dof > 0 else float("nan")

    return MarketModelFit(
        alpha=alpha,
        beta=beta,
        residual_std=residual_std,
        observations=n,
        market_mean=market_mean,
        market_sum_squares=market_sum_squares,
        model=model,
    )


def _car_std_error(fit: MarketModelFit, market_window: np.ndarray) -> float:
    """Standard error of a CAR, prediction error and its covariance included.

    Every day in the window is forecast with the same estimated parameters, so
    one estimation error moves all of them the same way: the daily abnormal
    returns are positively correlated, and a CAR's variance is not the sum of
    the daily ones. With ``L`` window days, ``n`` estimation observations and
    ``d_t`` the window market return minus its estimation mean, the variance
    in units of the residual variance is ``L + L**2 / n + (sum d_t)**2 / S_mm``
    for the market model and ``L + L**2 / n`` for the mean-adjusted model.
    Summing daily variances gives ``L + L / n + sum(d_t**2) / S_mm``, which
    left z-statistics about 8% too wide at ``n=120`` and 36% at ``n=30`` under
    the null (#1466). The market-adjusted model estimates nothing, so its
    variance is ``L``.

    Args:
        fit: The fitted normal-return model.
        market_window: Market returns over the event window.

    Returns:
        The standard error of the event's CAR.
    """
    days = market_window.size
    if fit.model == "market" and fit.market_sum_squares > 0.0:
        units = (
            days
            + days**2 / fit.observations
            + float(np.sum(market_window - fit.market_mean)) ** 2 / fit.market_sum_squares
        )
    elif fit.model == "mean_adjusted":
        units = days + days**2 / fit.observations
    else:  # market_adjusted has no estimated parameter to project
        units = float(days)
    return float(fit.residual_std * np.sqrt(units))


def event_study(
    returns: pd.DataFrame,
    market_returns: pd.Series,
    events: Sequence[tuple[str, object]],
    event_window: tuple[int, int] = DEFAULT_EVENT_WINDOW,
    estimation_window: int = DEFAULT_ESTIMATION_WINDOW,
    estimation_gap: int = DEFAULT_ESTIMATION_GAP,
    model: str = "market",
) -> EventStudyResult:
    """Measure the abnormal return around a set of dated events.

    Args:
        returns: Simple returns, rows indexed by parseable dates, one column per
            symbol. Rows are stably ordered by observation time before analysis.
        market_returns: Market returns on the same index. Extra index labels are
            allowed; missing ones are not.
        events: ``(symbol, event_date)`` pairs. ``event_date`` must be present in
            the frame's index, or the nearest earlier row is used and the event
            is reported with the row it snapped to. A timezone-free event uses
            the timezone of the observations when one is available.
        event_window: Inclusive ``(start, end)`` in relative rows, e.g.
            ``(-5, 5)``. ``start`` may be positive if the window opens after the
            event, but must not exceed ``end``.
        estimation_window: Rows used to fit the normal-return model.
        estimation_gap: Rows left between the estimation window and the event
            window (or the event row, when the window opens after it) so the
            model cannot see the event.
        model: One of :data:`NORMAL_RETURN_MODELS`.

    Returns:
        An :class:`EventStudyResult`. Events that cannot be measured -- unknown
        symbol, event date before the frame starts, not enough estimation rows,
        an all-NaN window -- appear in ``dropped`` with a reason instead of
        being silently skipped.

    Raises:
        ValueError: If the window bounds are inconsistent, ``estimation_gap`` is
            negative, ``model`` is unknown, the market series does not cover the
            frame's index, or no event at all could be measured.
    """
    if not isinstance(returns, pd.DataFrame):
        raise ValueError(
            "returns must be a DataFrame with a date index and one column per security. "
            "For quantlib_call use __dataframe__ with index, columns and row-wise data; "
            "a __series__ or a plain dict is not a return panel."
        )
    if not isinstance(market_returns, pd.Series):
        raise ValueError(
            "market_returns must be an indexed Series. For quantlib_call use "
            "__series__ with the same index and values."
        )
    start, end = event_window
    if start > end:
        raise ValueError(f"event_window start must be <= end, got {event_window}")
    if estimation_gap < 0:
        raise ValueError(f"estimation_gap must be >= 0, got {estimation_gap}")
    if estimation_window < MIN_ESTIMATION_OBSERVATIONS:
        raise ValueError(
            f"estimation_window must be at least {MIN_ESTIMATION_OBSERVATIONS}, "
            f"got {estimation_window}"
        )
    if model not in NORMAL_RETURN_MODELS:
        raise ValueError(f"model must be one of {NORMAL_RETURN_MODELS}, got {model!r}")
    if not events:
        raise ValueError("events is empty")

    index = returns.index
    try:
        observation_dates = pd.DatetimeIndex(pd.to_datetime(index, format="mixed", errors="raise"))
    except (TypeError, ValueError) as exc:
        raise ValueError("returns index must contain parseable dates") from exc
    if observation_dates.hasnans:
        raise ValueError("returns index must not contain missing dates")
    missing_market = index.difference(market_returns.index)
    if len(missing_market):
        raise ValueError(
            f"market_returns is missing {len(missing_market)} label(s) present in "
            "returns; align them before calling"
        )
    market_aligned = market_returns.reindex(index)
    if not observation_dates.is_monotonic_increasing:
        order = np.argsort(observation_dates.asi8, kind="stable")
        returns = returns.iloc[order]
        market_aligned = market_aligned.iloc[order]
        index = returns.index
        observation_dates = observation_dates.take(order)

    relative_days = list(range(start, end + 1))

    outcomes: list[EventOutcome] = []
    dropped: list[tuple[str, object, str]] = []

    for symbol, event_date in events:
        if symbol not in returns.columns:
            dropped.append((symbol, event_date, "symbol not in returns frame"))
            continue

        try:
            event_time = pd.Timestamp(event_date)
        except (TypeError, ValueError):
            dropped.append((symbol, event_date, "event date is not parseable"))
            continue
        if event_time.tzinfo is None and observation_dates.tz is not None:
            event_time = event_time.tz_localize(
                observation_dates.tz, ambiguous="NaT", nonexistent="NaT"
            )
        elif event_time.tzinfo is not None and observation_dates.tz is None:
            dropped.append((symbol, event_date, "event timezone has no observation timezone"))
            continue
        if pd.isna(event_time):
            dropped.append((symbol, event_date, "event date is not parseable"))
            continue
        position = int(observation_dates.searchsorted(event_time, side="right")) - 1
        if position < 0:
            dropped.append((symbol, event_date, "event date is before the frame starts"))
            continue
        if event_time > observation_dates[-1]:
            dropped.append((symbol, event_date, "event date is after the frame ends"))
            continue

        event_start = position + start
        event_end = position + end
        # Anchor the estimation window before the event row as well as the
        # event window: a window opening after the event (start > 0) must not
        # pull the event row, or the rows after it, into the fitting sample.
        estimation_end = position + min(start, 0) - estimation_gap
        estimation_start = estimation_end - estimation_window

        if estimation_start < 0:
            dropped.append(
                (symbol, event_date, "not enough history before the estimation window")
            )
            continue
        if event_end >= len(index):
            dropped.append((symbol, event_date, "event window runs past the frame end"))
            continue

        asset_estimation = returns[symbol].iloc[estimation_start:estimation_end]
        market_estimation = market_aligned.iloc[estimation_start:estimation_end]
        try:
            fit = estimate_market_model(asset_estimation, market_estimation, model=model)
        except ValueError as exc:
            dropped.append((symbol, event_date, str(exc)))
            continue

        asset_window = returns[symbol].iloc[event_start : event_end + 1].to_numpy(dtype=float)
        market_window = market_aligned.iloc[event_start : event_end + 1].to_numpy(dtype=float)
        if not np.isfinite(asset_window).all() or not np.isfinite(market_window).all():
            dropped.append((symbol, event_date, "event window holds a non-finite return"))
            continue

        expected = fit.alpha + fit.beta * market_window
        abnormal = asset_window - expected
        car = float(abnormal.sum())

        car_se = _car_std_error(fit, market_window)
        standardised = car / car_se if car_se > 0 else float("nan")

        asset_est_arr = asset_estimation.to_numpy(dtype=float)
        market_est_arr = market_estimation.to_numpy(dtype=float)
        keep_est = np.isfinite(asset_est_arr) & np.isfinite(market_est_arr)
        est_residuals = asset_est_arr[keep_est] - (
            fit.alpha + fit.beta * market_est_arr[keep_est]
        )

        outcomes.append(
            (
                EventOutcome(
                    symbol=symbol,
                    event_date=index[position],
                    abnormal_returns=pd.Series(abnormal, index=relative_days, name=symbol),
                    car=car,
                    car_std_error=car_se,
                    standardised_car=standardised,
                    fit=fit,
                ),
                est_residuals,
                abnormal,
            )
        )

    if not outcomes:
        raise ValueError(
            "no event could be measured; reasons: "
            + "; ".join(f"{s}@{d}: {r}" for s, d, r in dropped)
        )

    n_events = len(outcomes)
    event_outcomes = [o[0] for o in outcomes]
    ar_matrix = np.vstack([o.abnormal_returns.to_numpy() for o in event_outcomes])
    aar = pd.Series(ar_matrix.mean(axis=0), index=relative_days, name="aar")
    caar = pd.Series(np.cumsum(aar.to_numpy()), index=relative_days, name="caar")

    cars = np.array([o.car for o in event_outcomes])
    if n_events > 1:
        car_sd = float(cars.std(ddof=1))
        t_stat = float(cars.mean() / (car_sd / np.sqrt(n_events))) if car_sd > 0 else float("nan")
        t_p = float(2 * student_t.sf(abs(t_stat), df=n_events - 1)) if np.isfinite(t_stat) else float("nan")
    else:
        t_stat, t_p = float("nan"), float("nan")

    standardised = np.array([o.standardised_car for o in event_outcomes])
    finite_scar = standardised[np.isfinite(standardised)]

    # Patell: the standardised CARs are unit-variance under the null, up to the
    # t-distribution correction for having estimated the residual variance.
    if finite_scar.size:
        corrections = []
        for o in event_outcomes:
            if not np.isfinite(o.standardised_car):
                continue
            k = _MODEL_PARAMETER_COUNT[o.fit.model]
            df = o.fit.observations - k
            corrections.append(df / (df - 2) if df > 2 else np.nan)
        corrections = np.array(corrections)
        variance = float(np.nansum(corrections))
        patell_z = float(finite_scar.sum() / np.sqrt(variance)) if variance > 0 else float("nan")
    else:
        patell_z = float("nan")
    patell_p = float(2 * norm.sf(abs(patell_z))) if np.isfinite(patell_z) else float("nan")

    # BMP: cross-sectional variance OF the standardised values, which is what
    # makes it robust to the event itself having raised volatility.
    if finite_scar.size > 1:
        scar_sd = float(finite_scar.std(ddof=1))
        bmp_z = (
            float(finite_scar.mean() / (scar_sd / np.sqrt(finite_scar.size)))
            if scar_sd > 0
            else float("nan")
        )
    else:
        bmp_z = float("nan")
    bmp_p = float(2 * norm.sf(abs(bmp_z))) if np.isfinite(bmp_z) else float("nan")

    # Cowan Generalized Sign Test: compares the proportion of positive CARs
    # against the baseline proportion of positive abnormal returns in the estimation window.
    est_pos_fractions = [
        float(np.mean(est_res > 0)) for _, est_res, _ in outcomes if len(est_res) > 0
    ]
    base_p = float(np.mean(est_pos_fractions)) if est_pos_fractions else 0.5
    pos_cars_count = int(np.sum(cars > 0))
    pos_car_frac = float(pos_cars_count / n_events) if n_events > 0 else 0.0

    if n_events > 1 and 0.0 < base_p < 1.0:
        denom = np.sqrt(n_events * base_p * (1.0 - base_p))
        cowan_z = float((pos_cars_count - n_events * base_p) / denom)
        cowan_p = float(2 * norm.sf(abs(cowan_z)))
    else:
        cowan_z, cowan_p = float("nan"), float("nan")

    # Corrado Rank Test: non-parametric rank test across combined estimation + event period
    L2 = end - start + 1
    rank_dev_est_list = []
    rank_dev_evt_list = []
    for _, est_res, evt_abn in outcomes:
        combined = np.concatenate([est_res, evt_abn])
        ranks = rankdata(combined)
        M = len(combined)
        mean_rank = (M + 1.0) / 2.0
        ranks_est = ranks[: len(est_res)] - mean_rank
        ranks_evt = ranks[len(est_res) :] - mean_rank
        rank_dev_est_list.append(ranks_est)
        rank_dev_evt_list.append(ranks_evt)

    if (
        n_events > 1
        and rank_dev_est_list
        and len(rank_dev_est_list[0]) > 0
        and all(len(r) == len(rank_dev_est_list[0]) for r in rank_dev_est_list)
    ):
        evt_rank_matrix = np.vstack(rank_dev_evt_list)  # (n_events, L2)
        # Corrado (1989): S(K) averages the squared mean rank deviation over
        # every day of the combined estimation + event period.
        all_rank_matrix = np.hstack([np.vstack(rank_dev_est_list), evt_rank_matrix])
        mean_all_ranks = all_rank_matrix.mean(axis=0)  # mean rank dev per day
        s_k = float(np.sqrt(np.mean(mean_all_ranks**2)))

        mean_evt_ranks = evt_rank_matrix.mean(axis=0)  # mean rank dev per event day
        cum_evt_rank_dev = float(np.sum(mean_evt_ranks))

        if s_k > 0:
            corrado_z = float(cum_evt_rank_dev / (np.sqrt(L2) * s_k))
            corrado_p = float(2 * norm.sf(abs(corrado_z)))
        else:
            corrado_z, corrado_p = float("nan"), float("nan")
    else:
        corrado_z, corrado_p = float("nan"), float("nan")

    seen: dict[object, int] = {}
    for outcome in event_outcomes:
        seen[outcome.event_date] = seen.get(outcome.event_date, 0) + 1
    shared = tuple(sorted((d for d, c in seen.items() if c > 1), key=str))

    return EventStudyResult(
        event_window=(start, end),
        events=tuple(event_outcomes),
        dropped=tuple(dropped),
        aar=aar,
        caar=caar,
        caar_total=float(caar.iloc[-1]),
        t_statistic=t_stat,
        t_p_value=t_p,
        patell_z=patell_z,
        patell_p_value=patell_p,
        bmp_z=bmp_z,
        bmp_p_value=bmp_p,
        corrado_rank_z=corrado_z,
        corrado_rank_p_value=corrado_p,
        cowan_sign_z=cowan_z,
        cowan_sign_p_value=cowan_p,
        positive_car_fraction=pos_car_frac,
        shared_event_dates=shared,
    )

