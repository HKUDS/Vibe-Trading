"""Conversions for provider report cells."""

from typing import Any


def reported_float(value: Any) -> float | None:
    """Parse a cell with optional comma separators.

    Args:
        value: Reported numeric value or raw text.

    Returns:
        The parsed number, or None for missing or non-numeric data.
    """
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def clean_date(value: Any) -> str | None:
    """Strip a space-separated time from a provider date cell.

    Args:
        value: Raw cell, including any optional time component.

    Returns:
        Date text or None for blank and non-string cells.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().split(" ", 1)[0]
