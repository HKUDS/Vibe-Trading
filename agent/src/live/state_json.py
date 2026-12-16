"""Decode local live-trading state before applying each record's schema."""

import json
import math
from typing import Any


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate field in live trading state")
    return data


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Non-finite number in live trading state")
    return value


def decode_state(payload: str) -> Any:
    """Read an unambiguous JSON record, including all nested objects.

    Args:
        payload: UTF-8 text from the local live channel.

    Returns:
        JSON value for the caller's schema checks.

    Raises:
        ValueError: Malformed, ambiguous or excessively nested record.
    """
    try:
        return json.loads(payload, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    except RecursionError as exc:
        raise ValueError("Live trading state exceeds the JSON nesting limit") from exc
