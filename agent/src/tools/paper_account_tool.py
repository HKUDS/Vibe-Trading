"""Agent and MCP adapters for the local simulation ledger."""

import json
from subprocess import SubprocessError

from src.agent.tools import BaseTool, FileBoundTool
from src.personal.service import PersonalAction, execute, strategies
from src.paper.service import PaperAction, read, write


def _describe_rules(report):
    # The model stores CART's left-child flag. Don't ask the LLM to infer its sign.
    model = report.get("model") or {}
    if model.get("leaves"):
        report["entry_rules"] = [
            " AND ".join(
                f"{feature} {'<=' if left else '>'} {value}"
                for feature, left, value in leaf["conditions"]
            ) or "all valid rows"
            for leaf in model["leaves"]
        ]
    return report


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
    if isinstance(result, dict):
        comparison = result.get("comparison") or result
        if len(comparison.get("curve", [])) > 20:
            comparison["earlier_points_omitted"] = len(comparison["curve"]) - 20
            comparison["curve"] = comparison["curve"][-20:]
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


class PaperAccountTool(BaseTool):
    """Read local simulated balances without advancing the account."""

    name = "paper_account"
    description = (
        "Read paper accounts. Use show for balances, fills, performance and daily settlement diagnostics. Newest first. For automatic updates use scheduled_research status with job_id paper:<id>."
    )
    catalog_summary = "Read paper accounts, personal strategy versions, shadow comparisons, holdings, fills and NAV history."
    is_readonly = True
    deterministic = False
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "show", "history", "strategies", "compare"]},
            "account_id": {"type": "string", "description": "One local ID required for show, history or shadow compare."},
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
        kwargs.pop("run_dir", None)  # Agent workspace metadata, never a ledger path.
        if kwargs.get("action") == "strategies":
            return _result(lambda: [
                _describe_rules(row) for row in strategies()[kwargs.get("offset", 0) :][: kwargs.get("limit", 5)]
            ])
        if kwargs.get("action") == "compare":
            if not kwargs.get("account_id"):
                return json.dumps({"error": "compare requires one shadow account_id from list"})
            return _result(lambda: read("show", kwargs["account_id"])["comparison"])
        kwargs.setdefault("limit", 20)
        return _result(read, **kwargs)


class PaperTradeTool(FileBoundTool, BaseTool):
    """Mutate a local simulation without a broker connection."""

    def __init__(self, *, roots=None):
        self.roots = roots

    name = "paper_trade"
    catalog_summary = (
        "Learn personal strategies, backtest, review, track a shadow or manage simulated accounts and orders."
    )
    description = (
        "Local simulation only. Simulate unsaved or reconcile account_state against result. "
        "Create with label, base_currency, cash or snapshot. 5m mainland CNY only. "
        "Reuse request_id on retries. Import full journal with opening cash and through. "
        "Backtest/review/track by source_id and version. Track from latest snapshot with label and request_id. "
        "Switch by account_id and version."
    )
    is_readonly = False
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    *PaperAction.model_fields["action"].annotation.__args__,
                    *PersonalAction.model_fields["action"].annotation.__args__,
                ],
            },
            "account_id": {"type": "string", "description": "Local account ID."},
            "request_id": {"type": "string", "description": "Unique stable request ID."},
            "automatic": {"type": "boolean", "description": "Create only. Daily catch-up while hosted (default true)."},
            "label": {"type": "string", "description": "New account label."},
            "base_currency": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "from_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "to_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "cash": {"type": "number", "description": "Initial cash or source amount for fx."},
            "interval": {"type": "string", "enum": ["1D", "5m"]},
            "positions": {"type": "array", "description": "Opening holdings with symbol, qty and avg_cost.",
                          "items": {"type": "object", "description": "One cash equity position."}},
            "snapshot": {"type": "object", "description": "Create from {cash, positions: [{symbol, qty, avg_cost}]}."},
            "simulation": {"type": "object", "description": "market (cn_a, hk, us), account_state {cash, positions}, from_date, to_date, orders [{symbol,side,qty,limit?,order_id?}] or strategy_path. For cn_a, interval 5m defaults to volume_share across orders per bar. Optional order_volume_ratio and cancel_schedule."},
            "account_state": {"type": "object", "description": "Opening cash and positions for reconciliation."},
            "result": {"type": "object", "description": "Complete simulation receipt to audit."},
            "start": {"type": "string", "enum": ["today", "next_session"]},
            "strategy_ref": {"type": "string", "description": "Daily backtest run ID to bind."},
            "symbol": {"type": "string", "description": "Exchange-qualified security code."},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "qty": {"type": "integer", "description": "Whole shares."},
            "lot_size": {"type": "integer", "description": "Hong Kong board lot."},
            "limit_price": {"type": "number", "description": "Optional limit price."},
            "order_id": {"type": "string", "description": "Simulated order to cancel."},
            "snapshot_id": {
                "type": "string",
                "description": "Portfolio snapshot ID.",
            },
            "portfolio_source": {
                "type": "string",
                "description": "Source within snapshot.",
            },
            "anchor_version": {
                "type": "string",
                "description": "Latest source digest reviewed before tracking.",
            },
            "source_id": {"type": "string", "description": "Returned ID only. Omit on first import."},
            "version": {"type": "string", "description": "Accepted personal strategy digest."},
            "journal_path": {
                "type": "string",
                "description": "Supplied uploads/... only. Never search.",
            },
            "include_review": {
                "type": "boolean",
                "description": "Import with historical review.",
            },
            "through": {"type": "string", "description": "Last covered session YYYY-MM-DD."},
            "initial": {
                "type": "array",
                "description": "Pre-journal holdings.",
                "items": {"type": "object", "description": "One holding with symbol, qty and avg_cost."},
            },
            "transfers": {
                "type": "object",
                "description": "Pre-open {date: {symbol: signed qty}}.",
            },
            "reconcile_from": {
                "type": "string",
                "description": "Latest digest. Fork only on request.",
            },
            "account_ids": {
                "type": "array",
                "description": "Distinct shadows to combine.",
                "items": {"type": "string", "description": "Shadow ID."},
            },
            "flows": {"type": "object", "description": "Signed external cash by session date."},
            "hk_lot_sizes": {
                "type": "object",
                "description": "HK symbol to board lot.",
            },
            "target": {
                "type": "array",
                "description": "Universe with cash in target currency.",
                "items": {"type": "string", "description": "Qualified symbol."},
            },
            "robustness": {"type": "boolean", "description": "Sensitivity and subperiod tests."},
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
        kwargs.pop("run_dir", None)
        if kwargs.get("action") in PersonalAction.model_fields["action"].annotation.__args__:
            return _result(self._personal, kwargs)
        return _result(lambda: write(PaperAction.model_validate(kwargs), timeout=300))

    def _personal(self, kwargs):
        review = kwargs.pop("include_review", False)
        if type(review) is not bool or (review and kwargs["action"] != "import"):
            raise ValueError("include_review requires an import and a boolean")
        request = PersonalAction.model_validate(kwargs)
        try:
            result = execute(request, roots=self.roots)
        except KeyError as exc:
            if exc.args != ("personal_source_not_found",):
                raise
            return {
                "error": "personal_source_not_found",
                "hint": "Omit source_id on first import only. For updates check paper_account strategies.",
            }
        # An optional read failure must not make the agent repeat a committed write.
        if request.action == "import":
            _describe_rules(result)
        if request.action == "import" and not result["accepted"]:
            result["notice"] = "Stop here. Report quarter reasons. Missing matches are unavailable, not zero."
        elif review and result["accepted"]:
            followup = PersonalAction(action="review", source_id=result["source_id"], version=result["version"])
            result["review"] = json.loads(_result(execute, followup, roots=self.roots))
        elif request.action == "track":
            def receipt():
                account = read("show", result["account_id"])
                return {key: account[key] for key in ("id", "label", "base_currency", "comparison")}

            result["paper"] = json.loads(_result(receipt))
        return result
