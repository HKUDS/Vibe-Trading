"""The fetch span of /correlation is sized from bars, not calendar days (#2505)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import backtest.correlation as correlation
import backtest.regime as regime


def _china_like_calendar(start: str, end: str) -> pd.DatetimeIndex:
    """Weekdays minus about 10 holidays a year, with Golden Week as a block."""
    days = pd.bdate_range(start, end)
    golden_week = (days.month == 10) & (days.day <= 7)
    lunar_new_year = (days.month == 2) & (days.day >= 10) & (days.day <= 14)
    return days[~(golden_week | lunar_new_year)]


def _fetcher(seen: list[tuple[str, str]]):
    def fetch(codes, start_date, end_date, diagnostics=None):
        seen.append((start_date, end_date))
        idx = _china_like_calendar(start_date, end_date)
        rng = np.random.default_rng(0)
        common = rng.standard_normal(len(idx))
        return {
            code: pd.DataFrame(
                {"close": 100 * np.exp(np.cumsum(0.01 * (common + rng.standard_normal(len(idx)))))},
                index=idx,
            )
            for code in codes
        }

    return fetch


@pytest.mark.parametrize("days", [90, 252, 365])
def test_every_returned_regime_bar_has_a_full_correlation_window(monkeypatch, days):
    seen: list = []
    monkeypatch.setattr(regime, "_fetch_price_series", _fetcher(seen))
    out = regime.compute_regime_timeline(["A.SH", "B.SH", "C.SH"], days=days)
    assert len(out["dates"]) == days
    assert all(value is not None for value in out["density"])


@pytest.mark.parametrize("days", [90, 365])
def test_correlation_with_regime_returns_the_requested_observations(monkeypatch, days):
    seen: list = []
    monkeypatch.setattr(correlation, "_fetch_price_series", _fetcher(seen))
    out = correlation.compute_correlation_analysis(["A.SH", "B.SH", "C.SH"], days=days, include_regime=True)
    assert out["coverage"]["observations"] == days
    assert all(value is not None for value in out["regime"]["density"])


def test_calendar_span_covers_a_slow_calendar_year():
    span = correlation.calendar_days_for_bars(242)
    assert len(_china_like_calendar("2024-01-01", str((pd.Timestamp("2024-01-01") + pd.Timedelta(days=span)).date()))) >= 242
