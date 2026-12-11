"""SEC filings align to the requested dates by local calendar day (#2530).

Growth needs the value from 365 days before each requested date, which can
sit before the requested window; SEC ``filed`` dates carry no time or zone, so
a zoned or intraday price index must be compared on its local calendar date;
and the cached aligned panel must not be reused for a different index.
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.loaders import fundamentals_loader
from tests.test_fundamentals_pit import _patch_sec


def _assets(*rows: tuple[str, str, float]) -> dict[str, object]:
    return {
        "facts": {
            "us-gaap": {
                "Assets": {
                    "units": {
                        "USD": [
                            {"end": end, "filed": filed, "val": value, "form": "10-K"}
                            for end, filed, value in rows
                        ]
                    }
                }
            }
        }
    }


_THREE_YEARS = _assets(
    ("2022-12-31", "2023-02-15", 100.0),
    ("2023-12-31", "2024-02-21", 120.0),
    ("2024-12-31", "2025-02-19", 150.0),
)


def _load(fields, start, end, index=None):
    return fundamentals_loader.load_fundamental_panel(
        ["AAA"], fields, start, end, freq="annual", index=index
    )


def test_growth_reads_its_lookback_from_before_the_requested_window(monkeypatch):
    _patch_sec(monkeypatch, {"AAA": _THREE_YEARS})

    panel = _load(["total_assets", "asset_growth"], "2025-02-18", "2025-02-21")

    assert panel["total_assets"]["AAA"].tolist() == [120.0, 150.0, 150.0, 150.0]
    assert panel["asset_growth"]["AAA"].tolist() == pytest.approx([0.2, 0.5, 0.25, 0.25])


def test_zoned_index_aligns_on_the_local_filing_day_and_is_returned_as_given(monkeypatch):
    _patch_sec(
        monkeypatch,
        {
            "AAA": _assets(
                ("2023-12-31", "2024-02-21", 120.0),
                ("2024-12-31", "2025-02-19", 150.0),
                ("2025-12-31", "2026-02-18", 900.0),
            )
        },
    )
    index = pd.DatetimeIndex(
        [
            "2025-02-19 16:00",
            "2025-02-18 16:00",
            "2025-02-18 16:00",
            "2025-02-20 09:30",
        ]
    ).tz_localize("America/New_York")

    panel = _load(["total_assets"], "2025-02-18", "2025-02-20", index=index)

    frame = panel["total_assets"]
    assert frame.index.equals(index)
    assert frame["AAA"].tolist() == [150.0, 120.0, 120.0, 150.0]


def test_cached_alignment_is_not_reused_for_a_different_index(monkeypatch):
    _patch_sec(monkeypatch, {"AAA": _THREE_YEARS})
    store: dict[tuple, pd.DataFrame] = {}

    def cached_loader_fetch(*, fetch, **key):
        cache_key = tuple(sorted((name, str(value)) for name, value in key.items()))
        if cache_key not in store:
            store[cache_key] = fetch()
        return store[cache_key].copy()

    monkeypatch.setattr(fundamentals_loader, "cached_loader_fetch", cached_loader_fetch)
    daily = pd.date_range("2025-02-18", "2025-02-21", freq="D")
    bars = daily + pd.Timedelta(hours=16)

    first = _load(["total_assets", "asset_growth"], "2025-02-18", "2025-02-21", index=daily)
    second = _load(["total_assets", "asset_growth"], "2025-02-18", "2025-02-21", index=bars)

    for panel in (first, second):
        assert panel["total_assets"]["AAA"].tolist() == [120.0, 150.0, 150.0, 150.0]
        assert panel["asset_growth"]["AAA"].tolist() == pytest.approx([0.2, 0.5, 0.25, 0.25])
    assert second["total_assets"].index.equals(bars)
