"""Compatibility entry point for caller-owned paper trading snapshots."""

from typing import Any

from src.agent.tools import BaseTool
from src.paper.matching.simulation import PaperTradeDocument, simulate as run_paper_trade_step

__all__ = ["PaperTradeDocument", "PaperTradeStepTool", "run_paper_trade_step"]

_DESCRIPTION = (
    "Run one paper-trading step for an account: a "
    "deterministic paper-trading matching engine; never places real orders. "
    "Matches orders (or a strategy_path's per-day orders) against bars under "
    "the market's rules (T+1, price limits, board lots, fees) and returns one "
    "JSON document: the result or an error envelope (PAPER_DATA_NOT_READY / "
    "INVALID_REQUEST). Selectors default to the daily path; interval='5m' is "
    "cn_a-only. Research-only."
)


class PaperTradeStepTool(BaseTool):
    """Deterministic paper-trading matching engine; never places real orders.

    Read-only research tool (REQUIREMENTS R1): it reads market data and the
    injected ledger, matches on paper under the frozen market rules, and
    returns one in-band JSON document.  It registers no broker / trading
    connector path and writes nothing.
    """

    name = "paper_trade_step"
    description = _DESCRIPTION
    catalog_summary = "Stateless historical matching only. Use paper_trade for persistent simulations and shadow accounts."
    parameters = {
        "type": "object",
        "properties": {
            "account_id": {
                "type": "string",
                "description": "Account id, echoed verbatim (R4).",
            },
            "market": {
                "type": "string",
                "enum": ["cn_a", "hk", "us"],
                "description": "Market whose frozen rules apply.",
            },
            "account_state": {
                "type": "object",
                "description": (
                    "RM-injected ledger {cash, positions:[{symbol, qty, "
                    "avg_cost}]}; hashed raw for received_state_hash (AM-4-1)."
                ),
                "properties": {
                    "cash": {"type": "number", "description": "Cash before the step."},
                    "positions": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Holdings before the step.",
                    },
                },
                "required": ["cash"],
            },
            "from_date": {
                "type": "string",
                "description": "Range start, YYYY-MM-DD inclusive (orders mode: == to_date, AM-3).",
            },
            "to_date": {
                "type": "string",
                "description": "Range end YYYY-MM-DD, inclusive (the target trading day).",
            },
            "orders": {
                "type": "array",
                "description": (
                    "Orders mode: [{symbol, side, qty, limit?, order_id?}]; XOR with "
                    "strategy_path; [] = pure valuation. Non-null "
                    "order_id selects pt-v1.4 (single-day 5m cn_a only)."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "Instrument code."},
                        "side": {"type": "string", "enum": ["buy", "sell"]},
                        "qty": {"type": "number", "description": "Order quantity in shares."},
                        "limit": {
                            "type": ["number", "null"],
                            "description": "Limit price; null = market order.",
                        },
                        "order_id": {
                            "type": ["string", "null"],
                            "minLength": 1,
                            "maxLength": 128,
                            "description": "Id cancel_schedule refers to.",
                        },
                    },
                    "required": ["symbol", "side", "qty"],
                },
            },
            "strategy_path": {
                "type": "string",
                "description": (
                    "Strategy mode (Step 7): AST-hardened strategy path; its per-day "
                    "orders are matched. XOR with orders."
                ),
            },
            "fee_model": {
                "type": "object",
                "description": (
                    "Per-key fee overrides merged over market defaults "
                    "(AM-4-3: RM always injects it)."
                ),
            },
            "interval": {
                "type": "string",
                "enum": ["1d", "5m"],
                "default": "1d",
                "description": (
                    "pt-v1.2: '1d' (default) = pt-v1.1 daily close path; "
                    "'5m' is cn_a-only, matched bar by bar in time order."
                ),
            },
            "session": {
                "type": "string",
                "enum": ["auto", "cn_a"],
                "default": "auto",
                "description": (
                    "pt-v1.2: 'auto' = cn_a for market=cn_a, inert for hk/us; "
                    "'cn_a' needs market=cn_a (D5)."
                ),
            },
            "path_model": {
                "type": "string",
                "enum": ["bar_median", "bar_close"],
                "default": "bar_median",
                "description": (
                    "pt-v1.2 '5m' reference price: "
                    "median(open, high, low, close) or bar close (D1); ignored for '1d'."
                ),
            },
            "fill_model": {
                "type": "string",
                "enum": ["all_or_none", "volume_share"],
                "default": "all_or_none",
                "description": (
                    "'all_or_none' (default) fills whole or not at all; "
                    "'volume_share' (pt-v1.3) allows partial fills capped by "
                    "each order's share of matched volume; needs "
                    "interval='5m', market='cn_a'."
                ),
            },
            "cancel_schedule": {
                "type": ["array", "null"],
                "description": (
                    "pt-v1.4 [{order_id, at}], single-day 5m cn_a orders mode; at = same-day "
                    "YYYY-MM-DDTHH:MM:00+08:00 boundary. Cancel precedes matching "
                    "at that bar label, stops fills (pending_cancel), settles at day end. "
                    "Null/omitted keeps the legacy model; [] selects v1.4. No broker orders sent."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "order_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 128,
                            "description": "order_id to cancel.",
                        },
                        "at": {
                            "type": "string",
                            "description": "Same-day cancel boundary.",
                        },
                    },
                    "required": ["order_id", "at"],
                    "additionalProperties": False,
                },
            },
            "order_volume_ratio": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": 1,
                "default": 1.0,
                "description": (
                    "pt-v1.3 per-order volume share, 0 < r <= 1; only with "
                    "fill_model='volume_share' (else INVALID_REQUEST); omitted/null = 1.0. "
                    "Each order capped independently."
                ),
            },
        },
        "required": ["account_id", "market", "account_state", "from_date", "to_date"],
    }
    repeatable = True
    is_readonly = True
    # Not `deterministic`: the result depends on served market data, which
    # changes between sessions, so identical args must not be served from cache.
    deterministic = False

    def execute(self, **kwargs: Any) -> str:
        """Run one step and return the single in-band JSON document string."""
        return run_paper_trade_step(dict(kwargs))
