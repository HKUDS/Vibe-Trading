"""Opt-in NSE sessions, causal INR/USD translation, and native India costs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, time
from typing import Any

import numpy as np
import pandas as pd

from backtest.engines.india_equity import IndiaEquityEngine
from backtest.loaders.yahoo_client import get_chart

_IST = "Asia/Kolkata"
_REGULAR = ((time(9, 15), time(15, 30)),)
# NSE Capital Market circulars CMTR71775 and CMTR72260. For other years
# XBOM is the historical holiday baseline; callers can supply NSE exceptions.
_NSE_2026_CLOSED = frozenset(
    date.fromisoformat("2026-" + day)
    for day in (
        "01-15",
        "01-26",
        "03-03",
        "03-26",
        "03-31",
        "04-03",
        "04-14",
        "05-01",
        "05-28",
        "06-26",
        "09-14",
        "10-02",
        "10-20",
        "11-10",
        "11-24",
        "12-25",
    )
)
_NSE_SPECIAL = {
    date(2026, 2, 1): _REGULAR,  # Union Budget, NSE/CMTR/72349.
    # NSE/CMTR/76941: non-CAS continuous window; CAS continuous trading
    # ends at 15:15. Use an override for a specific security's session.
    date(2026, 11, 8): ((time(14, 20), time(15, 30)),),
}


@dataclass(frozen=True)
class Session:
    """One half-open continuous-trading interval for a local session date."""

    opens_at: pd.Timestamp
    closes_at: pd.Timestamp
    special: bool


def _day(value: str | date) -> date:
    return date.fromisoformat(value) if isinstance(value, str) else value


def _utc(value: Any) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("An explicit timezone-aware timestamp is required")
    return stamp.tz_convert("UTC")


class NSECalendar:
    """Bounded cash-market schedule for the B3 daily-equity contract.

    Regular sessions use the guide's market-wide window. A dated override
    supplies explicit local intervals and marks a special session, or uses
    an empty tuple for a closure. The override may also narrow a window for
    a security subject to a different published continuous-trading cutoff.
    """

    def __init__(
        self,
        start: str | date,
        end: str | date,
        *,
        overrides: Mapping[date, tuple[tuple[time, time], ...]] | None = None,
    ) -> None:
        from exchange_calendars import get_calendar

        lower, upper = _day(start), _day(end)
        if upper < lower:
            raise ValueError("NSE calendar end precedes start")
        days = pd.date_range(lower, upper)
        historical_days = [day for day in days if day.year != 2026]
        baseline = set()
        if historical_days:
            first, last = historical_days[0], historical_days[-1]
            padding = pd.Timedelta(days=7)
            xbom = get_calendar(
                "XBOM",
                start=max(first - padding, pd.Timestamp(first.year, 1, 1)),
                end=min(last + padding, pd.Timestamp(last.year, 12, 31)),
            )
            baseline = set(xbom.schedule.index.date)
        exceptions = {**_NSE_SPECIAL, **(overrides or {})}
        self.sessions: dict[date, tuple[Session, ...]] = {}
        for stamp in days:
            day = stamp.date()
            regular = (
                day.weekday() < 5 and day not in _NSE_2026_CLOSED
                if day.year == 2026
                else day in baseline
            )
            intervals = exceptions.get(day, _REGULAR if regular else ())
            sessions = []
            for start_time, end_time in intervals:
                opened = pd.Timestamp.combine(day, start_time).tz_localize(_IST)
                closed = pd.Timestamp.combine(day, end_time).tz_localize(_IST)
                if closed <= opened or (sessions and opened < sessions[-1].closes_at):
                    raise ValueError(f"Invalid NSE intervals for {day}")
                sessions.append(Session(opened, closed, day in exceptions))
            if sessions:
                self.sessions[day] = tuple(sessions)

    def is_trading_day(self, day: str | date) -> bool:
        return _day(day) in self.sessions

    def can_trade(self, timestamp: pd.Timestamp) -> bool:
        local = _utc(timestamp).tz_convert(_IST)
        return any(
            session.opens_at <= local < session.closes_at
            for session in self.sessions.get(local.date(), ())
        )


def load_inr_fx(
    start: str | date, end: str | date, *, chart: Callable = get_chart
) -> pd.Series:
    """Fetch daily INR-per-USD closes with a conservative availability lag.

    Yahoo exposes a daily bar start, without an actual publication instant.
    Admit the close from the second UTC midnight after the bar's UTC date
    starts. This allows at least 24 hours for the bar to complete and may lag
    more than a timestamped source. Fetch a week of prior bars for holidays.
    """
    lower = pd.Timestamp(_day(start), tz="UTC")
    upper = pd.Timestamp(_day(end), tz="UTC")
    if upper < lower:
        raise ValueError("FX end precedes start")
    rows, currency = chart(
        "INR=X",
        interval="1d",
        period1=int((lower - pd.Timedelta(days=7)).timestamp()),
        period2=int((upper + pd.Timedelta(days=1)).timestamp()),
    )
    if not rows or currency != "INR":
        raise ValueError("Expected INR-per-USD daily quotes")
    opened = pd.to_datetime([row["trade_date"] for row in rows], unit="s", utc=True)
    available = opened.normalize() + pd.Timedelta(days=2)
    rates = pd.Series([row["close"] for row in rows], index=available, dtype=float)
    rates = _validated_rates(rates)
    return rates.loc[: pd.Timestamp.now(tz="UTC")]


def _validated_rates(rates: pd.Series) -> pd.Series:
    stamps = pd.DatetimeIndex([_utc(value) for value in rates.index], tz="UTC")
    values = rates.to_numpy(dtype=float)
    if stamps.has_duplicates or not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("FX needs unique availability times and positive finite rates")
    return pd.Series(values, index=stamps).sort_index()


def align_inr_fx(valuations: pd.DatetimeIndex, rates: pd.Series) -> pd.Series:
    """Use the most recent rate available at each valuation, leaving leading gaps."""
    utc_index = pd.DatetimeIndex([_utc(value) for value in valuations], tz="UTC")
    aligned = _validated_rates(rates).reindex(utc_index, method="ffill")
    aligned.index = valuations
    return aligned


def inr_equity_to_usd(equity: pd.Series, rates: pd.Series) -> pd.Series:
    """Translate INR equity at timezone-aware NSE valuation times."""
    return equity / align_inr_fx(equity.index, rates)


def inr_returns_to_usd(returns: pd.Series, rates: pd.Series) -> pd.Series:
    """Translate local simple returns between consecutive valuation times."""
    if not returns.index.is_monotonic_increasing or returns.index.has_duplicates:
        raise ValueError("Return valuations must be unique and increasing")
    aligned = align_inr_fx(returns.index, rates)
    return (1 + returns) * (aligned.shift(1) / aligned) - 1


def make_india_sleeve(
    engine_config: dict,
    frames: dict[str, pd.DataFrame],
    targets: pd.DataFrame,
    calendar: NSECalendar,
    *,
    sleeve_factory: Callable[..., Any],
) -> Any:
    """Bind existing native fees and the NSE gate to Jack's NativeSleeve contract.

    Pass NativeSleeve as sleeve_factory with its existing engine, currency,
    frames, targets, can_trade signature. Portfolio funding expects an engine
    configured with initial_cash=0. Pass existing fee settings unchanged.
    """
    engine = IndiaEquityEngine(engine_config)
    if engine.capital != 0:
        raise ValueError("Cross-market funding requires initial_cash=0")
    return sleeve_factory(engine, "INR", frames, targets, calendar.can_trade)
