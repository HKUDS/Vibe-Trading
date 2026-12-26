"""Yahoo daily and coarser bars carry the exchange's date, not the UTC date.

Yahoo stamps a bar at an instant on the exchange's clock. For venues east of
UTC that instant can still be the previous UTC day. The stamps below are ones
the chart endpoint really returns.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from backtest.loaders import yahoo_client
from backtest.loaders.base import _loader_cache_payload
from backtest.loaders.yahoo_loader import DataLoader
from src.paper.fx import load_rates
from src.paper.ledger import Ledger


def _utc(stamp: str) -> int:
    return int(dt.datetime.fromisoformat(stamp).replace(tzinfo=dt.timezone.utc).timestamp())


def _serve(
    monkeypatch: pytest.MonkeyPatch, zone: str | None, bars: list[tuple[str, float]], currency: str = "USD"
) -> None:
    """Replace the chart request with ``(utc_stamp, close)`` bars in ``zone``."""

    def get_chart(symbol, *, meta_out=None, **_):
        if meta_out is not None:
            meta_out["exchange_timezone"] = zone
        rows = [
            {"trade_date": _utc(stamp), "open": close, "high": close, "low": close, "close": close, "volume": 0}
            for stamp, close in bars
        ]
        return rows, currency

    monkeypatch.setattr(yahoo_client, "get_chart", get_chart)


def _closes(frame: pd.DataFrame) -> dict[str, float]:
    return {day.date().isoformat(): close for day, close in frame["close"].items()}


def test_window_keeps_its_first_day_and_excludes_the_day_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """London in summer: each bar is stamped 23:00 UTC on the previous day."""
    _serve(
        monkeypatch,
        "Europe/London",
        [
            ("2024-07-07T23:00", 1.08),  # Monday 8 July
            ("2024-07-08T23:00", 1.09),  # Tuesday 9 July
            ("2024-07-09T23:00", 1.10),  # Wednesday 10 July, after the window
        ],
    )

    out = DataLoader().fetch(["EURUSD=X"], "2024-07-08", "2024-07-09")

    assert _closes(out["EURUSD=X"]) == {"2024-07-08": 1.08, "2024-07-09": 1.09}


@pytest.mark.parametrize(
    ("symbol", "zone", "interval", "stamp", "session"),
    [
        ("^AXJO", "Australia/Sydney", "1D", "2024-01-07T23:00", "2024-01-08"),
        ("^NZ50", "Pacific/Auckland", "1D", "2024-07-07T22:00", "2024-07-08"),
        ("^GDAXI", "Europe/Berlin", "1W", "2024-06-30T22:00", "2024-07-01"),
        ("00700.HK", "Asia/Hong_Kong", "1M", "2024-06-30T16:00", "2024-07-01"),
        ("AAPL.US", "America/New_York", "1D", "2024-07-08T13:30", "2024-07-08"),
        ("^SPX", None, "1D", "2024-07-08T00:00", "2024-07-08"),  # no zone declared
    ],
)
def test_bar_is_dated_on_the_exchange_calendar(
    monkeypatch: pytest.MonkeyPatch, symbol: str, zone: str | None, interval: str, stamp: str, session: str
) -> None:
    """Each venue's stamp maps to the session date printed by the exchange."""
    _serve(monkeypatch, zone, [(stamp, 100.0)])

    out = DataLoader().fetch([symbol], "2024-01-01", "2024-07-31", interval=interval)

    assert _closes(out[symbol]) == {session: 100.0}


def test_paper_fx_rates_are_stored_under_the_exchange_date(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Rates are keyed by London date and the unfinished day is not stored."""
    _serve(
        monkeypatch,
        "Europe/London",
        [
            ("2024-07-04T23:00", 7.81),  # Friday 5 July
            ("2024-07-07T23:00", 7.82),  # Monday 8 July
            ("2024-07-08T23:00", 7.83),  # Tuesday 9 July, not completed yet
        ],
        currency="HKD",
    )
    ledger = Ledger(sqlite3.connect(tmp_path / "paper.db"))

    load_rates(
        ledger,
        {"HKD"},
        dt.datetime(2024, 7, 1, tzinfo=dt.timezone.utc),
        dt.datetime(2024, 7, 10, 12, tzinfo=dt.timezone.utc),
        dt.datetime.now(dt.timezone.utc).timestamp() + 60,
    )

    stored = ledger.connection.execute("SELECT day, rate FROM fx_rates ORDER BY day").fetchall()
    assert [(row["day"], row["rate"]) for row in stored] == [("2024-07-05", "7.81"), ("2024-07-08", "7.82")]


@pytest.mark.parametrize(
    ("source", "timeframe", "redated"),
    [
        ("yahoo", "1D", True),
        ("yahoo", "1W", True),
        ("yahoo", "1M", True),
        ("yahoo", "1m", False),
        ("yahoo", "4H", False),
        ("yfinance", "1D", False),
    ],
)
def test_only_yahoo_daily_and_coarser_cache_entries_are_invalidated(source: str, timeframe: str, redated: bool) -> None:
    """Entries dated in UTC are dropped; unaffected ones keep their key."""
    payload = _loader_cache_payload(
        source=source, symbol="X", timeframe=timeframe, start_date="2024-07-08", end_date="2024-07-12", fields=None
    )

    assert ("date_basis" in payload) is redated
