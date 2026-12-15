"""Scalar conversion and recursive sanitization for strict JSON."""

import math
from collections.abc import Mapping
from typing import Any


def json_scalar(value: Any) -> Any:
    """Convert a provider cell to a JSON scalar.

    Args:
        value: A date, scalar or NumPy cell.

    Returns:
        Its ISO date, native value or None for non-finite floats.
    """
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def finite_json(value: Any) -> Any:
    """Recursively replace non-finite floats with ``None``.

    Args:
        value: Nested dictionaries, sequences or scalar values.

    Returns:
        A tree with string keys and nulls for non-finite floats.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): finite_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite_json(item) for item in value]
    return value
