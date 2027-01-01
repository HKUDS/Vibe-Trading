"""Execution-date contract for calendar-triggered portfolio rebalancing."""

from __future__ import annotations

from bisect import bisect_left
from datetime import date
from typing import TypeAlias, cast

import pandas as pd
from pandas.tseries.frequencies import to_offset

RebalanceMask: TypeAlias = str | list[str] | None


def validate_rebalance_mask(value: RebalanceMask) -> RebalanceMask:
    """Validate the configured schedule without consulting a trading calendar."""
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            raise ValueError("rebalance_mask offset alias must not be empty")
        try:
            offset = to_offset(value)
        except ValueError:
            raise ValueError(
                f"rebalance_mask must be a pandas offset alias or ISO date list, got {value!r}"
            ) from None
        if offset.n <= 0:
            raise ValueError(f"rebalance_mask offset must be positive, got {value!r}")
        return value
    if not isinstance(value, list) or not value:
        raise ValueError(
            "rebalance_mask must be a non-empty pandas offset alias or ISO date list"
        )
    for item in value:
        if not isinstance(item, str):
            raise ValueError("rebalance_mask date entries must be ISO date strings")
        try:
            parsed = date.fromisoformat(item)
        except ValueError:
            raise ValueError(f"invalid rebalance_mask date: {item!r}") from None
        if parsed.isoformat() != item:
            raise ValueError(
                f"invalid rebalance_mask date: {item!r} (expected YYYY-MM-DD)"
            )
    return value


def resolve_rebalance_dates(
    value: RebalanceMask,
    dates: pd.DatetimeIndex,
) -> frozenset[pd.Timestamp] | None:
    """Resolve an optional schedule to executable bars in the aligned calendar."""
    validated = validate_rebalance_mask(value)
    if validated is None:
        return None
    if len(dates) == 0:
        raise ValueError("rebalance_mask does not intersect the aligned trading dates")

    if isinstance(validated, str):
        offset = to_offset(validated)
        # as_unit("ns"): asi8 is in the index's own storage unit (ns/us/ms/s
        # since pandas 2.0), not always nanoseconds, while offset_nanos and
        # Timestamp.value below are always nanoseconds. A non-ns index (the
        # loader cache's duckdb/parquet round-trip can produce one) silently
        # defeated this guard by comparing mismatched units.
        bounds: list[int] = dates.as_unit("ns").asi8.tolist()
        spacings = [
            current - previous
            for previous, current in zip(bounds, bounds[1:])
            if current > previous
        ]
        if spacings:
            minimum_spacing = min(spacings)
            try:
                offset_nanos = offset.nanos
            except ValueError:
                # Measure a full calendar period. A weekly series can start
                # only two days before the next monthly boundary.
                boundary = cast(pd.Timestamp, offset.rollforward(dates[0]))
                next_boundary = cast(pd.Timestamp, boundary + offset)
                offset_nanos = next_boundary.value - boundary.value
            if 0 < offset_nanos < minimum_spacing:
                raise ValueError(
                    "rebalance_mask offset alias must not be finer than "
                    "the aligned bar spacing"
                )
        observed = pd.Series(dates, index=dates)
        selected = []
        for item in observed.resample(validated).first().dropna().tolist():
            timestamp = cast(pd.Timestamp, pd.Timestamp(item))
            selected.append(timestamp)
    else:
        selected = []
        # See the as_unit("ns") note above: bisect_left below compares
        # against Timestamp.value, which is always nanoseconds.
        bounds: list[int] = dates.as_unit("ns").asi8.tolist()
        for item in validated:
            requested = cast(pd.Timestamp, pd.Timestamp(item))
            if dates.tz is not None:
                requested = requested.tz_localize(dates.tz)
            index = bisect_left(bounds, requested.value)
            if index < len(dates):
                timestamp = cast(pd.Timestamp, dates[index])
                selected.append(timestamp)

    execution_dates = frozenset(selected)
    if not execution_dates:
        raise ValueError("rebalance_mask does not intersect the aligned trading dates")
    return execution_dates
