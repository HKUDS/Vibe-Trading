"""Scalar conversion and recursive sanitization for strict JSON."""

import json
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


def finite_float(value: Any) -> float | None:
    """Parse a finite float.

    Args:
        value: Candidate numeric value.

    Returns:
        The finite float, or None if conversion fails or produces NaN or infinity.
    """
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def finite_json(value: Any, *, stringify_keys: bool = True) -> Any:
    """Recursively replace non-finite floats with ``None``.

    Args:
        value: Nested dictionaries, sequences or scalar values.
        stringify_keys: Convert mapping keys to strings for wire formats.

    Returns:
        A tree with nulls for non-finite floats.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {
            str(key) if stringify_keys else key: finite_json(item, stringify_keys=stringify_keys)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [finite_json(item, stringify_keys=stringify_keys) for item in value]
    return value


def dump_market_result(payload: dict[str, Any]) -> str:
    """Serialize a market response, marking non-finite observations incomplete.

    Args:
        payload: Tool result envelope with provider observations.

    Returns:
        Strict JSON preserving finite values and Unicode text. Any non-finite
        numbers become null, and the response has ``complete=False`` so it
        remains eligible for a fresh acquisition instead of entering the cache.

    Raises:
        TypeError: If the payload contains a non-JSON value.
        ValueError: If the payload cannot be serialized after number cleanup.
    """
    try:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except ValueError:
        cleaned = finite_json(payload, stringify_keys=False)
        return json.dumps({**cleaned, "complete": False}, ensure_ascii=False, allow_nan=False)
