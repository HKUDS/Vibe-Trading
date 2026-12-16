"""IBKR official MCP mapping for generic read-only trading operations."""

from __future__ import annotations

import math
import re
from typing import Any

_REMOTE_TOOL_NAMES = {
    "account": "get_account_summary",
    "positions": "get_account_positions",
}

_ACCOUNT_TAGS = {
    "net_liquidation": "NetLiquidation",
    "equity_with_loan_value": "EquityWithLoanValue",
    "buying_power": "BuyingPower",
    "gross_position_value": "GrossPositionValue",
    "total_cash_value": "TotalCashValue",
    "available_funds": "AvailableFunds",
    "initial_margin": "InitMarginReq",
    "maintenance_margin": "MaintMarginReq",
    "excess_liquidity": "ExcessLiquidity",
    "dividends": "AccruedCash",
    "leverage": "Leverage",
}


def remote_tool_name(operation: str) -> str | None:
    """Return the mapped IBKR public MCP tool for a generic operation."""
    return _REMOTE_TOOL_NAMES.get(operation)


def remote_arguments(operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return IBKR's argument-free account/position request payload."""
    if operation in _REMOTE_TOOL_NAMES:
        return {}
    return dict(arguments)


def _currency(value):
    return isinstance(value, str) and re.fullmatch("[A-Z]{3}", value) is not None


def _number(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


def _incomplete(payload: dict[str, Any]) -> bool:
    """Reject explicit failure and continuation signals on single-response reads."""
    return (
        payload.get("status") in ("error", "failed", "partial", "incomplete")
        or payload.get("complete", True) is not True
        or any(payload.get(key) for key in (
            "error", "errors", "partial", "truncated", "has_more", "hasMore",
            "next_cursor", "nextCursor", "next",
        ))
    )


def normalize_result(operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """Translate IBKR's structured MCP result into the shared broker shapes."""
    normalized = dict(result)
    structured = result.get("structured_content")
    if operation not in _REMOTE_TOOL_NAMES or result.get("status") == "error":
        return normalized
    if not isinstance(structured, dict):
        return {"status": "error", "error": "Missing structured IBKR response. Reconnect and retry."}

    if _incomplete(result) or _incomplete(structured):
        return {"status": "error", "error": "Incomplete IBKR response. Retry a full read-only refresh."}

    if operation == "account":
        currency = structured.get("currency")
        if (not _currency(currency) or not _number(structured.get("net_liquidation"))
                or ("total_cash_value" in structured and not _number(structured["total_cash_value"]))):
            return {"status": "error", "error": "Check IBKR account currency, net liquidation and cash."}
        normalized["summary"] = [
            {"tag": tag, "value": structured.get(key), "currency": currency}
            for key, tag in _ACCOUNT_TAGS.items()
            if structured.get(key) is not None
        ]
        return normalized

    if operation == "positions":
        rows = structured.get("positions")
        if isinstance(rows, list) and "total_positions" in structured:
            total = structured["total_positions"]
            if isinstance(total, bool) or total != len(rows):
                return {"status": "error", "error": "IBKR position count mismatch. Refresh the full book."}
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not _currency(row.get("currency"))
            or not _number(row.get("position")) or not isinstance(row.get("contract_description"), str)
            or not row["contract_description"].strip()
            or any(row.get(key) is not None and not _number(row[key])
                   for key in ("market_price", "market_value", "average_price", "unrealized_pnl"))
            for row in rows
        ):
            return {"status": "error", "error": "Incomplete IBKR positions. Check contract details and refresh."}
        normalized["positions"] = [
            {
                "contract_id": row.get("contract_id"),
                "symbol": row.get("contract_description"),
                "position": row.get("position"),
                "market_price": row.get("market_price"),
                "market_value": row.get("market_value"),
                "currency": row.get("currency"),
                "avg_cost": row.get("average_price"),
                "unrealized_pnl": row.get("unrealized_pnl"),
                "sec_type": row.get("asset_class"),
            }
            for row in rows
        ]
    return normalized
