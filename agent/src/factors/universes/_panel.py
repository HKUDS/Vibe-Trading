"""Shared helpers for the per-universe panel loaders."""

from __future__ import annotations

import logging

import pandas as pd

logger = logging.getLogger(__name__)


def wide_from_fetched(
    fetched: dict[str, pd.DataFrame], *, include_amount: bool
) -> dict[str, pd.DataFrame]:
    """Stack per-code OHLCV frames into wide panels keyed by field.

    Args:
        fetched: ``{code: frame}`` with OHLCV columns on a date index.
        include_amount: Also stack the ``amount`` column.

    Returns:
        ``{field: wide frame}`` over the union of dates, one column per code;
        empty when nothing was fetched.
    """
    if not fetched:
        return {}
    all_dates = sorted(set().union(*(df.index for df in fetched.values())))
    if not all_dates:
        return {}
    all_codes = sorted(fetched.keys())
    date_index = pd.DatetimeIndex(all_dates)
    fields = ["open", "high", "low", "close", "volume"]
    if include_amount:
        fields.append("amount")

    panel: dict[str, pd.DataFrame] = {}
    for field in fields:
        present = {
            code: df[field] for code, df in fetched.items() if field in df.columns
        }
        if not present:
            continue
        # pd.concat over a dict of Series gives a wide frame with codes as
        # columns in one pass — avoids the per-code reindex+DataFrame build.
        wide = pd.concat(present, axis=1)
        wide = wide.reindex(index=date_index, columns=all_codes)
        panel[field] = wide.astype(float)
    return panel


def retry(fn, *, tries: int = 3, base_delay: float = 1.0):
    """Call ``fn`` up to ``tries`` times with exponential backoff.

    Args:
        fn: Zero-argument callable to attempt.
        tries: Maximum attempts.
        base_delay: Seconds before the second attempt; doubles each retry.

    Returns:
        ``fn()``'s result, or ``None`` when every attempt raised.
    """
    import time

    last_exc: Exception | None = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — recoverable network errors
            last_exc = exc
            if attempt == tries - 1:
                break
            delay = base_delay * (2 ** attempt)
            logger.debug("retry %d/%d after %.1fs: %s", attempt + 1, tries, delay, exc)
            time.sleep(delay)
    if last_exc is not None:
        logger.warning("retry exhausted: %s", last_exc)
    return None
