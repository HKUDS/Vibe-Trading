"""Audit and refusal fields shared by the SDK and MCP order gates."""

from __future__ import annotations

from typing import Any

from src.live.enforcement import BreachEvent

#: Frozen marker key the api_server SSE relay reads off the returned tool_result
#: to emit a ``live.action`` event without touching the agent loop.
LIVE_ACTION_RESULT_KEY = "live_action"

_DECISION_ALLOW = "allow"
_DECISION_DENY = "deny"
_DECISION_PAUSE = "pause_for_reauth"


def _breach_decision(breach: BreachEvent, decision: str) -> dict[str, Any]:
    return {
        "allowed": False,
        "decision": decision,
        "limit": breach.limit,
        "kind": breach.kind,
        "limit_value": breach.limit_value,
        "attempted_value": breach.attempted_value,
    }


def _refusal_payload(
    broker: str,
    *,
    decision: str,
    reason: str,
    reauth: bool,
    breach: BreachEvent | None = None,
    record: dict | None = None,
    remote_tool: str | None = None,
) -> dict[str, Any]:
    """Keep remote tool and breach timestamp fields exclusive to MCP."""
    payload: dict[str, Any] = {
        "status": "blocked",
        "decision": decision,
        "reason": reason,
        "broker": broker,
        **({"remote_tool": remote_tool} if remote_tool is not None else {}),
        "requires_reauthorization": reauth,
    }
    if record is not None:
        payload[LIVE_ACTION_RESULT_KEY] = record
    if breach is not None:
        payload["breach"] = {
            "broker": breach.broker,
            "limit": breach.limit,
            "limit_value": breach.limit_value,
            "attempted_value": breach.attempted_value,
            "overage": breach.overage,
            **({"remote_tool": breach.remote_tool, "created_at": breach.created_at} if remote_tool is not None else {}),
            "kind": breach.kind,
            "detail": breach.detail,
            "proposed_action": {
                "symbol": breach.proposed_action.symbol,
                "side": breach.proposed_action.side,
                "notional_usd": breach.proposed_action.notional_usd,
                "quantity": breach.proposed_action.quantity,
                "instrument_type": breach.proposed_action.instrument_type.value,
            },
        }
    return payload
