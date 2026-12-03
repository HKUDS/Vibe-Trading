"""Curated read/write classification for Exness Trader API operations.

Keys are the OpenAPI ``operationId`` values the connector reads plus its own
public order methods. ``place_order``/``cancel_order`` always refuse before any
network call (see ``sdk.py``) but stay pinned WRITE so the live gate fails
closed if a future caller reaches them another way. Anything not listed
resolves to WRITE (fail-closed) when the live gate consults this map.
"""

from __future__ import annotations

from src.live.classification import ToolClass

EXNESS_TOOL_CLASS: dict[str, ToolClass] = {
    # READ
    "getAccountDetails": ToolClass.READ,
    "getAvailableInstrumentList": ToolClass.READ,
    "getInstrumentCondition": ToolClass.READ,
    "getLimits": ToolClass.READ,
    "getTradingStateSnapshot": ToolClass.READ,
    "getOperationStatus": ToolClass.READ,
    "getOrdersHistory": ToolClass.READ,
    "getDealsHistory": ToolClass.READ,
    "getCandleHistory": ToolClass.READ,
    # WRITE (always refused, see sdk.place_order/cancel_order)
    "place_order": ToolClass.WRITE,
    "cancel_order": ToolClass.WRITE,
}
