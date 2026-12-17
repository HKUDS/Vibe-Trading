"""JSON error envelopes shared by tools with the same response contract."""

from __future__ import annotations

import json
from typing import Any


def tool_error(message: str, **extra: Any) -> str:
    """Build the boolean ``ok`` error envelope.

    Args:
        message: Human-readable error description.
        **extra: Additional response fields, preserving caller overrides.

    Returns:
        A JSON string with ``ok=false`` and an error description.

    Raises:
        TypeError: If an extra value cannot be JSON encoded.
    """
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


def status_error(message: str, **extra: Any) -> str:
    """Build the textual ``status`` error envelope.

    Args:
        message: Human-readable error description.
        **extra: Additional response fields, preserving caller overrides.

    Returns:
        A JSON string with ``status=error`` and an error description.

    Raises:
        TypeError: If an extra value cannot be JSON encoded.
    """
    return json.dumps({"status": "error", "error": message, **extra}, ensure_ascii=False)
