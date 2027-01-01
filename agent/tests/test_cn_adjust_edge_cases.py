"""Edge-case regression tests for backtest.loaders.cn_adjust.apply_qfq."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from backtest.loaders.cn_adjust import apply_qfq

_DATES = pd.to_datetime(["2023-04-24", "2023-04-25", "2023-04-26", "2023-04-27"])


def _bars(closes: list[float], index: pd.Index | None = None) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [1000.0, 1000.0, 2000.0, 2000.0],
            "amount": [100.0, 100.0, 100.0, 100.0],
        },
        index=_DATES if index is None else index,
    )


def _factors(values: list[object], dates: list[str] | None = None) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "trade_date": dates or ["20230424", "20230425", "20230426", "20230427"],
            "adj_factor": values,
        }
    )


class TestApplyQfqEdgeCases:
    """apply_qfq must fail closed (None) on unusable factors and handle empty/unsorted frames."""

    @pytest.mark.parametrize(
        "bad_values",
        [
            [1.0, 2.0, float("inf"), 2.0],
            [float("inf"), 1.0, 1.0, 1.0],
            [1.0, 2.0, float("nan"), 2.0],
            [1.0, 2.0, "", 2.0],
            ["bad", "1.0", "2.0", "2.0"],
        ],
    )
    def test_non_finite_and_non_numeric_factors_return_none(
        self, bad_values: list[object]
    ) -> None:
        bars = _bars([200.0, 200.0, 100.0, 100.0])
        assert apply_qfq(bars, _factors(bad_values)) is None

    def test_conflicting_duplicate_factor_dates_return_none(self) -> None:
        bars = _bars([200.0, 200.0, 100.0, 100.0])
        dup = _factors(
            [1.0, 2.0, 2.0, 2.0],
            dates=["20230424", "20230424", "20230426", "20230427"],
        )
        assert apply_qfq(bars, dup) is None

    def test_identical_duplicate_factor_dates_are_deduplicated(self) -> None:
        bars = _bars([200.0, 200.0, 100.0, 100.0])
        dup = _factors(
            [1.0, 1.0, 1.0, 2.0, 2.0],
            dates=["20230424", "20230424", "20230425", "20230426", "20230426"],
        )
        adjusted = apply_qfq(bars, dup)
        assert adjusted is not None
        assert adjusted["close"].iloc[0] == pytest.approx(100.0)
        assert adjusted["close"].iloc[2] == pytest.approx(100.0)
        assert adjusted["close"].iloc[-1] == pytest.approx(100.0)
        assert adjusted["volume"].iloc[0] == pytest.approx(2000.0)

    def test_duplicate_bar_dates_return_none(self) -> None:
        bars = _bars([200.0, 200.0, 100.0, 100.0], index=_DATES[[0, 1, 2, 2]])
        assert apply_qfq(bars, _factors([1.0, 1.0, 1.0, 1.0])) is None

    def test_first_factor_after_first_bar_returns_none(self) -> None:
        # A 2-for-1 split on 2023-04-26 halves raw prices (200 -> 100).
        # Factors starting on 2023-04-25 or 2023-04-26 must not backfill 2023-04-24.
        bars = _bars([200.0, 200.0, 100.0, 100.0])
        later_factors = _factors(
            [2.0, 2.0, 2.0],
            dates=["20230425", "20230426", "20230427"],
        )
        split_only_factors = _factors(
            [2.0, 2.0],
            dates=["20230426", "20230427"],
        )
        assert apply_qfq(bars, later_factors) is None
        assert apply_qfq(bars, split_only_factors) is None

    def test_first_factor_after_first_bar_with_descending_bars_returns_none(
        self,
    ) -> None:
        bars = _bars([100.0, 100.0, 200.0, 200.0], index=_DATES[::-1])
        later_factors = _factors(
            [2.0, 2.0, 2.0],
            dates=["20230425", "20230426", "20230427"],
        )
        assert apply_qfq(bars, later_factors) is None

    def test_empty_bars_with_valid_factors_returns_empty_copy(self) -> None:
        empty_bars = _bars([200.0, 200.0, 100.0, 100.0]).iloc[0:0]
        adjusted = apply_qfq(empty_bars, _factors([1.0, 1.0, 2.0, 2.0]))
        assert adjusted is not None
        assert adjusted.empty
        assert list(adjusted.columns) == list(empty_bars.columns)

    def test_empty_bars_with_unusable_factors_still_returns_none(self) -> None:
        empty_bars = _bars([200.0, 200.0, 100.0, 100.0]).iloc[0:0]
        assert apply_qfq(empty_bars, None) is None
        assert apply_qfq(empty_bars, _factors([1.0, 0.0, 2.0, 2.0])) is None

    def test_descending_bars_preserve_chronological_forward_fill(self) -> None:
        # 2-for-1 split on 2023-04-26 (factor 1.0 -> 2.0); raw prices halve from 200 to 100.
        # Delivered in reverse chronological order.
        bars = _bars([100.0, 100.0, 200.0, 200.0], index=_DATES[::-1])
        partial = _factors(
            [1.0, 1.0, 2.0],
            dates=["20230424", "20230425", "20230426"],
        )
        adjusted = apply_qfq(bars, partial)
        assert adjusted is not None
        # Every close must rest on the post-split basis (100.0), never mixed 200.0 / 100.0.
        assert adjusted["close"].tolist() == pytest.approx([100.0, 100.0, 100.0, 100.0])
        assert all(math.isfinite(v) for v in adjusted["volume"])

    def test_overflowing_ratio_returns_none(self) -> None:
        bars = _bars([200.0, 200.0, 100.0, 100.0])
        extreme = _factors([1e-308, 1e-308, 1e308, 1e308])
        assert apply_qfq(bars, extreme) is None
