"""Shared precision for portfolio values from brokers and file imports."""

from decimal import Decimal

WIRE_QUANTUM = Decimal("0.00000001")


def wire_number(value: Decimal) -> float:
    """Quantize a portfolio amount to the eight-decimal wire format.

    Args:
        value: Decimal amount after source-specific validation.

    Returns:
        A float rounded to eight decimal places.
    """
    return float(value.quantize(WIRE_QUANTUM))
