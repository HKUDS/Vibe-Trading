"""CLI app and MCP preset mention normalization for the WebSocket channel."""

from __future__ import annotations

from typing import Any


def normalize_mentions(content: Any) -> list[str]:
    """Normalize CLI app and MCP preset mentions.

    Args:
        content: Names from the incoming WebSocket envelope.

    Returns:
        A list of names without leading mention markers.
    """
    if content is None:
        return []
    if isinstance(content, str):
        raw_items = content.replace(",", " ").split()
    elif isinstance(content, (list, tuple, set)):
        raw_items = [str(item) for item in content]
    else:
        raw_items = [str(content)]
    return [item.lstrip("@").strip() for item in raw_items if item and item.strip()]
