"""Agent and MCP adapters for the local simulation ledger."""

import json
from subprocess import SubprocessError

from src.agent.tools import BaseTool
from src.paper.service import PaperAction, read, write


def _result(fn, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
    except (ValueError, KeyError) as exc:
        return json.dumps({"error": str(exc)})
    except (OSError, SubprocessError):
        return json.dumps({"error": "Strategy or market data unavailable. Check the run and retry."})
    if isinstance(result, dict) and "nav" in result:
        for key in ("events", "fills", "orders", "nav"):
            rows = result[key]
            if len(rows) > 10:
                result[key + "_omitted"] = len(rows) - 10
                result[key] = rows[-10:] if key == "nav" else rows[:10]
    return json.dumps(result, ensure_ascii=False)


class PaperAccountTool(BaseTool):
    """Read local simulated balances without advancing the account."""

    name = "paper_account"
    description = "Read paper accounts. Use show for balances, fills and performance. History is newest first."
    catalog_summary = "Read simulated accounts, holdings, orders, fills and net asset value history."
    is_readonly = True
    deterministic = False
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "show", "history"]},
            "account_id": {"type": "string", "description": "Simulation ID for show or history."},
            "include_hidden": {"type": "boolean", "description": "Include hidden accounts in list."},
            "offset": {"type": "integer", "description": "Rows to skip."},
            "limit": {"type": "integer", "description": "Page size, 1–500."},
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def execute(self, **kwargs) -> str:
        """Query the simulation ledger.

        Args:
            **kwargs: Query and pagination parameters.

        Returns:
            JSON account data or a diagnostic.
        """
        kwargs.setdefault("limit", 20)
        return _result(read, **kwargs)


class PaperTradeTool(BaseTool):
    """Mutate a local simulation without a broker connection."""

    name = "paper_trade"
    catalog_summary = "Create or settle simulated accounts, bind a backtest strategy, or place and cancel simulated orders."
    description = (
        "Simulated funds only. Create with label, base_currency and cash. Use the same request_id on retries "
        "of create/order/attach/detach. Settle explicitly after completed daily bars. Never sends broker orders."
    )
    is_readonly = False
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(PaperAction.model_fields["action"].annotation.__args__)},
            "account_id": {"type": "string", "description": "Paper account ID except for create."},
            "request_id": {"type": "string", "description": "Unique stable request ID."},
            "label": {"type": "string", "description": "New account label."},
            "base_currency": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "cash": {"type": "number", "description": "Initial simulated cash."},
            "start": {"type": "string", "enum": ["today", "next_session"]},
            "strategy_ref": {"type": "string", "description": "Daily backtest run ID to bind."},
            "symbol": {"type": "string", "description": "Exchange-qualified security code."},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "qty": {"type": "integer", "description": "Whole shares."},
            "lot_size": {"type": "integer", "description": "Hong Kong board lot."},
            "limit_price": {"type": "number", "description": "Optional limit price."},
            "order_id": {"type": "string", "description": "Simulated order to cancel."},
            "hidden": {"type": "boolean", "description": "Hide or restore in the account list."},
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def execute(self, **kwargs) -> str:
        """Execute a server-timed paper request.

        Args:
            **kwargs: Simulation command.

        Returns:
            JSON command status or a diagnostic.
        """
        return _result(lambda: write(PaperAction.model_validate(kwargs), timeout=300))
