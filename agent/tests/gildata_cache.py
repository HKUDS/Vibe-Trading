"""Test isolation for the in-memory Gildata code lookup."""

from backtest.loaders import gildata_codes


def clear_code_memo() -> None:
    """Drop only the in-process memo, preserving any test disk cache."""
    with gildata_codes._cache_lock:
        gildata_codes._cache_memo.clear()
