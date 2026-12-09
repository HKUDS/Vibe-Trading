"""Shared decay metrics computation for bench history.

The decay scan and ``project`` action ``decay_check`` call this to compute
baseline/rolling IC and Sharpe metrics from a chronologically ordered
bench-history list.
"""

from __future__ import annotations

from math import isfinite
from typing import Any

_DECAY_INPUT_KEYS = (
    "ic_ratio",
    "rolling_ir",
    "ic_positive_ratio",
    "sharpe_ratio",
    "rolling_sharpe",
)

#: Bench types that measure an artifact over time. ``manual`` rows record
#: ad-hoc reruns and are kept out of decay so they cannot shift the baseline.
DECAY_BENCH_TYPES = ("initial", "periodic")


def has_decay_inputs(metrics: dict[str, float | None]) -> bool:
    """Return True if at least one evaluate_decay input metric is available.

    With all inputs ``None``, ``DecayEvaluator.evaluate_decay`` defaults to
    HEALTHY — callers should report ``insufficient_data`` instead.

    Args:
        metrics: Output of :func:`compute_decay_metrics`.

    Returns:
        True when any of the decay input keys holds a non-``None`` value.
    """
    return any(metrics.get(key) is not None for key in _DECAY_INPUT_KEYS)


def decay_inputs(metrics: dict[str, float | None]) -> dict[str, float | None]:
    """Build ``DecayEvaluator.evaluate_decay`` arguments from decay metrics.

    A strategy is judged against its own baseline (``sharpe_ratio``) when the
    two windows are disjoint and the baseline is positive, like a factor's
    ``ic_ratio``. Otherwise the absolute rolling Sharpe is used, so a
    strategy that has always lost money still reads CRITICAL.

    Args:
        metrics: Output of :func:`compute_decay_metrics`.

    Returns:
        Keyword arguments for ``evaluate_decay`` / ``evaluate_and_transition``.
    """
    sharpe_ratio = metrics.get("sharpe_ratio")
    return {
        "ic_ratio": metrics.get("ic_ratio"),
        "ir": metrics.get("rolling_ir"),
        "ic_positive_ratio": metrics.get("ic_positive_ratio"),
        "sharpe_ratio": sharpe_ratio,
        "sharpe": None if sharpe_ratio is not None else metrics.get("rolling_sharpe"),
    }


def compute_decay_metrics(
    bench_history: list[Any],
) -> dict[str, float | None]:
    """Compute baseline and rolling metrics from bench history.

    For factor artifacts: uses ``ic_mean`` to compute baseline/rolling IC metrics.
    For strategy artifacts: uses ``sharpe`` to compute rolling Sharpe.

    ``bench_history`` is expected to be newest-first (as returned by the store);
    it is reversed internally to chronological order before computation.

    Args:
        bench_history: Bench records, newest first, exposing ``ic_mean`` and ``sharpe``.

    Returns:
        Dict with keys: ``baseline_ic_mean``, ``rolling_ic_mean``, ``ic_ratio``,
        ``rolling_ir``, ``ic_positive_ratio``, ``rolling_sharpe``, ``baseline_sharpe``,
        ``sharpe_ratio``.
        Values are ``None`` when insufficient data (< 3 finite entries).
        NaN and infinities are treated as missing observations, like ``None``.
    """
    result: dict[str, float | None] = {
        "baseline_ic_mean": None,
        "rolling_ic_mean": None,
        "ic_ratio": None,
        "rolling_ir": None,
        "ic_positive_ratio": None,
        "rolling_sharpe": None,
        "baseline_sharpe": None,
        "sharpe_ratio": None,
    }

    chronological = list(reversed(bench_history))

    ic_values = [
        r.ic_mean
        for r in chronological
        if r.ic_mean is not None and isfinite(r.ic_mean)
    ]
    sharpe_values = [
        r.sharpe for r in chronological if r.sharpe is not None and isfinite(r.sharpe)
    ]

    has_ic = len(ic_values) >= 3
    has_sharpe = len(sharpe_values) >= 3

    if has_ic:
        baseline_ics = ic_values[:5]
        rolling_ics = ic_values[-5:]

        baseline_mean = sum(baseline_ics) / len(baseline_ics)
        rolling_mean = sum(rolling_ics) / len(rolling_ics)

        result["baseline_ic_mean"] = round(baseline_mean, 6)
        result["rolling_ic_mean"] = round(rolling_mean, 6)

        # baseline_ics and rolling_ics are the oldest/newest 5 entries, so
        # with fewer than 10 they share observations. At 3-5 entries they
        # are identical; at 6-9 the overlap dilutes the measured change.
        # Require disjoint windows before comparing baseline and recent IC.
        # baseline_mean > 0, not != 0: with a negative baseline, dividing
        # two negatives gives a positive ratio, so a rolling IC that got
        # much MORE negative (real decay) produces a large ic_ratio that
        # the healthy/warning/decayed thresholds read as improvement.
        if baseline_mean > 0 and len(ic_values) >= len(baseline_ics) + len(rolling_ics):
            result["ic_ratio"] = round(rolling_mean / baseline_mean, 4)

        if len(rolling_ics) > 1:
            mean_r = sum(rolling_ics) / len(rolling_ics)
            var_r = sum((x - mean_r) ** 2 for x in rolling_ics) / (len(rolling_ics) - 1)
            std_r = var_r**0.5
            if std_r > 0:
                result["rolling_ir"] = round(mean_r / std_r, 4)

        positive_count = sum(1 for v in ic_values if v > 0)
        result["ic_positive_ratio"] = round(positive_count / len(ic_values), 4)

    if has_sharpe:
        baseline_sharpes = sharpe_values[:5]
        rolling_sharpes = sharpe_values[-5:]
        baseline_sharpe = sum(baseline_sharpes) / len(baseline_sharpes)
        rolling_sharpe = sum(rolling_sharpes) / len(rolling_sharpes)
        result["baseline_sharpe"] = round(baseline_sharpe, 6)
        result["rolling_sharpe"] = round(rolling_sharpe, 6)
        # Same guards as ic_ratio: disjoint windows and a positive baseline.
        if baseline_sharpe > 0 and len(sharpe_values) >= len(baseline_sharpes) + len(
            rolling_sharpes
        ):
            result["sharpe_ratio"] = round(rolling_sharpe / baseline_sharpe, 4)

    return result
