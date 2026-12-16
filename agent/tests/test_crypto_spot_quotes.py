"""Validate quote ranges even when the venue only supplies a two-sided book."""

import pytest

from src.trading.crypto_reads import valid_spot_quote


@pytest.mark.parametrize("suffix", ["", "_24h"])
def test_book_without_last_rejects_inverted_range(suffix):
    assert not valid_spot_quote({
        "bid": "5", "ask": "6", "low" + suffix: "10", "high" + suffix: "1",
    })


@pytest.mark.parametrize("suffix", ["", "_24h"])
@pytest.mark.parametrize("low,high", [("1", "10"), ("5", "5")])
def test_book_without_last_accepts_ordered_range(suffix, low, high):
    assert valid_spot_quote({
        "bid": "5", "ask": "6", "low" + suffix: low, "high" + suffix: high,
    })
