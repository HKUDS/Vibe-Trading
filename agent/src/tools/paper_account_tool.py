"""Agent and MCP adapters for the local simulation ledger."""

import json
from subprocess import SubprocessError

from src.agent.tools import BaseTool, FileBoundTool
from src.config.limits import TOOL_RESULT_LIMIT
from src.personal.service import PersonalAction, execute, strategies
from src.paper.service import PaperAction, read, write
from src.tools.tool_errors import status_error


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
        if isinstance(exc, KeyError) and kwargs.get("account_id") and exc.args == (kwargs["account_id"],):
            return status_error("Unknown simulated account. Use paper_account list and reselect by label. "
                                "Do not reuse redacted IDs or create a replacement.")
        return status_error(str(exc))
    except (OSError, SubprocessError):
        return status_error("Strategy or market data unavailable. Check the run and retry.")
    if isinstance(result, dict) and result.get("error") and not result.get("status"):
        result["status"] = "error"
    if isinstance(result, dict) and result.get("status") == "rejected":
        result["ok"] = False
    if isinstance(result, dict) and "nav" in result:
        for key in ("events", "fills", "orders", "nav"):
            rows = result[key]
            if len(rows) > 10:
                result[key + "_omitted"] = len(rows) - 10
                result[key] = rows[-10:] if key == "nav" else rows[:10]
    if isinstance(result, dict):
        comparison = result.get("comparison") or result
        if "comparison" in result:
            # Keep show compact. compare exposes the paged daily breakdown.
            for point in comparison.get("curve", []):
                point.pop("session_gap", None)
        if len(comparison.get("curve", [])) > 20:
            comparison["earlier_points_omitted"] = len(comparison["curve"]) - 20
            comparison["curve"] = comparison["curve"][-20:]
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _history_page(**kwargs):
    """Keep the list contract for pages that fit, otherwise return a resumable prefix."""
    from src.tools.redaction import redact_tool_result

    rows = read(**kwargs)
    offset = kwargs.get("offset", 0)

    def fits(value):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return len(text) <= TOOL_RESULT_LIMIT and len(redact_tool_result(text)) <= TOOL_RESULT_LIMIT

    if fits(rows):
        return rows
    low, high = 0, len(rows)
    while high - low > 1:
        size = (low + high) // 2
        if fits({"rows": rows[:size], "next_offset": offset + size}):
            low = size
        else:
            high = size
    if not low:
        raise ValueError("One close exceeds the tool limit. Use paper history in the CLI with --limit 1.")
    return {"rows": rows[:low], "next_offset": offset + low}


def _comparison_page(account_id, offset, limit):
    """Keep period totals intact while paging backward over whole sessions."""
    report = read("show", account_id)["comparison"]
    if not report:
        raise ValueError("compare requires a Shadow account")
    curve = report["curve"]
    stop = max(0, len(curve) - offset)
    start = max(0, stop - min(limit, 10))
    page = {**report, "total_points": len(curve), "later_points_omitted": len(curve) - stop}
    while True:
        page.update(curve=curve[start:stop], earlier_points_omitted=start,
                    next_offset=len(curve) - start if start else None)
        if len(json.dumps(page, ensure_ascii=False, separators=(",", ":"))) <= TOOL_RESULT_LIMIT:
            return page
        if start + 1 < stop:
            start += 1
        elif page.get("segments"):
            page["segments_omitted"] = len(page.pop("segments"))
        else:
            raise ValueError("Comparison exceeds tool output size. Use paper compare in the CLI.")


def _preview_strategy(strategy_ref, report_sha256=None):
    """Use the same immutable run loader as the existing read-only HTTP preview."""
    from src.paper.strategy import _load_run_with_report

    strategy, pin = _load_run_with_report(strategy_ref, report_sha256=report_sha256)
    return dict(version=strategy.digest, report_sha256=pin, symbols=list(strategy.symbols.values()),
                differences=strategy.differences, preview_only=True)


class PaperAccountTool(BaseTool):
    """Read local simulated balances without advancing the account."""

    name = "paper_account"
    description = (
        "Projects baskets are separate. TWAP, protected orders, basket attribution: portfolio_summary. Before create, preview strategy_ref "
        "(run ID) and optional report_sha256; validates code/contracts and returns execution differences, not future prices. "
        "Use show for balances, fills and settlement diagnostics. Compare Shadow with the journal using "
        "execution_coverage; price_effect includes buys and sells. Newest first. For automatic updates use "
        "scheduled_research status with job_id paper:<id>."
    )
    catalog_summary = "Preview strategy; Paper balances, Shadow and NAV. Projects baskets use portfolio_summary."
    is_readonly = True
    deterministic = False
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "show", "history", "strategies", "compare", "preview"]},
            "strategy_ref": {"type": "string", "description": "Saved run ID or authorized run directory, required only for preview."},
            "report_sha256": {"type": "string", "description": "Exact saved run-card digest for preview. Never reconstruct from a prefix."},
            "account_id": {"type": "string", "description": "One local ID required for show, history or shadow compare."},
            "include_hidden": {"type": "boolean", "description": "Include hidden accounts in list."},
            "offset": {"type": "integer", "description": "Rows to skip from newest. Follow next_offset for compare or oversized history pages."},
            "limit": {"type": "integer", "description": "Page size, 1–500. Compare returns at most 10 closes with session_gap per page."},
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
        if kwargs.get("action") == "preview":
            if set(kwargs) - {"action", "strategy_ref", "report_sha256"}:
                return status_error("preview takes only strategy_ref and optional report_sha256; remove account and pagination fields.")
            if not isinstance(kwargs.get("strategy_ref"), str) or not kwargs["strategy_ref"].strip():
                return status_error("preview requires strategy_ref from the selected saved report. No account is needed.")
            return _result(_preview_strategy, kwargs["strategy_ref"], kwargs.get("report_sha256"))
        if set(kwargs) & {"strategy_ref", "report_sha256"}:
            return status_error("strategy_ref and report_sha256 are accepted only for action=preview.")
        if kwargs.get("action") == "strategies":
            return _result(lambda: [
                _describe_rules(row) for row in strategies()[kwargs.get("offset", 0) :][: kwargs.get("limit", 5)]
            ])
        if kwargs.get("action") == "compare":
            if not kwargs.get("account_id"):
                return status_error("compare requires one shadow account_id from list")
            offset, limit = kwargs.get("offset", 0), kwargs.get("limit", 10)
            if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
                return status_error("Use a nonnegative offset and a limit from 1 to 500.")

            return _result(_comparison_page, kwargs["account_id"], offset, limit)
        kwargs.setdefault("limit", 20)
        if kwargs.get("action") == "history":
            return _result(_history_page, **kwargs)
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
        "Local. Required (* needs request_id, reuse on retry, omit otherwise): "
        "create* label base_currency cash|snapshot; track* source_id version label; "
        "with account_id: order* symbol side qty, fx* cash from_ccy to_ccy, attach* strategy_ref, "
        "detach*, cancel order_id, hide hidden, switch version, stop, settle (settled is not filled). "
        "simulate simulation; reconcile account_state result (portfolio deviations: portfolio_summary review.execution); import trains rules only (journal_path cash through). Use trade_journal for short records; "
        "backtest/review source_id version; combine account_ids base_currency."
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
            "account_id": {"type": "string", "description": "Account."},
            "request_id": {"type": "string", "description": "Required for starred actions only. Retry unchanged. Never for settle."},
            "automatic": {"type": "boolean", "description": "Hosted catch-up. Default on for create, off for track."},
            "label": {"type": "string", "description": "Name."},
            "base_currency": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "from_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "to_ccy": {"type": "string", "enum": ["CNY", "HKD", "USD"]},
            "cash": {"type": "number", "description": "Opening or FX debit."},
            "interval": {"type": "string", "enum": ["1D", "5m"]},
            "positions": {"type": "array", "description": "Opening symbol, qty, avg_cost.",
                          "items": {"type": "object", "description": "Holding."}},
            "snapshot": {"type": "object", "description": "{cash, positions} instead of both."},
            "simulation": {
                "type": "object",
                "description": (
                    "Multi-leg options: portfolio_summary review.package. simulate: only simulation, no account. market (cn_a,hk,us), "
                    "account_state {cash:number,positions:[]}, from_date, to_date. "
                    "Single-day orders [{symbol,side,qty,limit?}], daily close. No date or timing fields. "
                    "cn_a 5m only: order_id, cancel_schedule, fill_model volume_share, order_volume_ratio. "
                    "Multi-day: daily strategy_path or carry end_state EVERY session including holding days "
                    "and corporate actions. Trade dates alone are discontinuous. Next-open: daily backtest."
                ),
            },
            "account_state": {"type": "object", "description": "{cash, positions}."},
            "result": {"type": "object", "description": "Full receipt."},
            "start": {"type": "string", "enum": ["today", "next_session"]},
            "report_sha256": {"type": "string", "description": "Pin strategy_ref."},
            "strategy_ref": {"type": "string", "description": "Daily run ID."},
            "symbol": {"type": "string", "description": "Qualified code."},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "qty": {"type": "integer", "description": "Whole shares."},
            "lot_size": {"type": "integer", "description": "HK lot."},
            "limit_price": {"type": "number", "description": "Limit."},
            "order_id": {"type": "string", "description": "Cancel ID."},
            "snapshot_id": {
                "type": "string",
                "description": "Snapshot.",
            },
            "portfolio_source": {
                "type": "string",
                "description": "Settled source with snapshot_id.",
            },
            "anchor_version": {
                "type": "string",
                "description": "Reviewed digest.",
            },
            "source_id": {"type": "string", "description": "Omit on first import."},
            "version": {"type": "string", "description": "Strategy digest."},
            "journal_path": {
                "type": "string",
                "description": "User uploads/... only. Fees, dividends, fx_CODE required.",
            },
            "include_review": {
                "type": "boolean",
                "description": "Review import.",
            },
            "through": {"type": "string", "description": "Through YYYY-MM-DD."},
            "initial": {
                "type": "array",
                "description": "Opening lots.",
                "items": {"type": "object", "description": "symbol, qty, avg_cost."},
            },
            "transfers": {
                "type": "object",
                "description": "{day:{symbol:signed qty}}.",
            },
            "reconcile_from": {
                "type": "string",
                "description": "Explicit fork digest.",
            },
            "account_ids": {
                "type": "array",
                "description": "Distinct Shadow IDs.",
                "items": {"type": "string", "description": "Shadow ID."},
            },
            "flows": {"type": "object", "description": "ISO day to signed cash."},
            "hk_lot_sizes": {
                "type": "object",
                "description": "HK lots.",
            },
            "target": {
                "type": "array",
                "description": "Universe, requires cash.",
                "items": {"type": "string", "description": "Ticker."},
            },
            "robustness": {"type": "boolean", "description": "Sensitivity."},
            "hidden": {"type": "boolean", "description": "Visibility flag."},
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
        except ValueError as exc:
            if str(exc) == "insufficient_history" and request.action == "import":
                return {"error": "insufficient_history", "hint": "Import trains a personal strategy. For a short "
                        "journal use trade_journal or portfolio_summary review.journal for read-only reconciliation. "
                        "Do not retry training with the same file."}
            raise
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
