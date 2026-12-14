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
        "Simulated funds only. Queue fx with request_id, cash, from_ccy, to_ccy. Create with label, base_currency and cash. Use the same request_id on retries "
        "of create/order/attach/detach. Check show.daily before requesting manual settlement. Never sends broker orders. "
        "Import a complete journal with opening cash and through. Refresh with source_id. "
        "Backtest/review with source_id and version. Track adds label and request_id and starts from the "
        "latest real snapshot. Switch with account_id and version or stop with account_id."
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
            "account_id": {"type": "string", "description": "Paper account ID except for create."},
            "request_id": {"type": "string", "description": "Unique stable request ID."},
            "automatic": {"type": "boolean", "description": "Create only. Daily catch-up while hosted (default true)."},
            "label": {"type": "string", "description": "New account label."},
            "base_currency": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "from_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "to_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "cash": {"type": "number", "description": "Initial cash or source amount for fx."},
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
                "description": "Persisted portfolio snapshot for cross-checking.",
            },
            "portfolio_source": {
                "type": "string",
                "description": "Selected portfolio source for the same snapshot.",
            },
            "anchor_version": {
                "type": "string",
                "description": "Latest source digest reviewed before tracking.",
            },
            "source_id": {"type": "string", "description": "Omit on first import. Never invent this ID. Use a returned source_id for updates."},
            "version": {"type": "string", "description": "Accepted personal strategy digest."},
            "journal_path": {
                "type": "string",
                "description": "Use the supplied uploads/... path directly. Never search the filesystem for journals.",
            },
            "include_review": {
                "type": "boolean",
                "description": "On import only, return historical review for an accepted version.",
            },
            "through": {"type": "string", "description": "Last covered session YYYY-MM-DD."},
            "initial": {
                "type": "array",
                "description": "Opening inventory before the first journal transaction.",
                "items": {"type": "object", "description": "One holding with symbol, qty and avg_cost."},
            },
            "transfers": {
                "type": "object",
                "description": "Signed settled shares {date: {symbol: qty}} before open.",
            },
            "reconcile_from": {
                "type": "string",
                "description": "Fork corrected history from latest digest only on explicit instruction.",
            },
            "account_ids": {
                "type": "array",
                "description": "Distinct shadow accounts for combine with base_currency.",
                "items": {"type": "string", "description": "Shadow ID."},
            },
            "flows": {"type": "object", "description": "Signed external cash by session date."},
            "hk_lot_sizes": {
                "type": "object",
                "description": "Required symbol to board lot mapping for Hong Kong.",
            },
            "target": {
                "type": "array",
                "description": "Explicit target universe. Supply cash in target currency.",
                "items": {"type": "string", "description": "Qualified symbol."},
            },
            "robustness": {"type": "boolean", "description": "Run sensitivity tests and period breakdown."},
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
