"""Numeric conversions for provider report cells."""

from typing import Any


def optional_float(value: Any) -> float | None:
    """Best-effort float coercion that maps blanks/None to ``None``.

    Args:
        value: Raw report cell value.

    Returns:
        The float value, or ``None`` when the cell is empty or non-numeric.
    """
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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
