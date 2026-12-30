"""Read-only, sanitized portfolio context for model-assisted analysis."""

from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Any

from src.agent.tools import BaseTool, FileBoundTool
from src.config.limits import TOOL_RESULT_LIMIT
from src.portfolio.config import InvalidPortfolioScope
from src.portfolio.service import PortfolioService
from src.trading.connections import DuplicateConnectionId


def _uploaded_review(request, roots):
    """Read one authorized Web review attachment without accepting host paths."""
    import os
    import stat
    from pathlib import Path
    from src.tools.path_utils import safe_user_path

    ref = request["input_file"]
    if (not roots or not isinstance(ref, str)
            or not re.fullmatch(r"uploads/[^/\\\x00]+[.]json", ref, re.I)
            or set(request) - {"input_file", "aggregate_detail"}):
        raise ValueError("Select one uploaded review JSON as review={input_file:'uploads/name.json'}.")
    try:
        path = roots.runtime_root.resolve() / "uploads" / Path(ref).name
        if path != safe_user_path(ref, roots=roots) or path.resolve() != path:
            raise ValueError
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 2_000_000:
                raise ValueError
            raw = stream.read(2_000_001)
        if len(raw) != info.st_size:
            raise ValueError
        obj = json.loads(raw)
        if not isinstance(obj, dict) or len(obj) != 1:
            raise ValueError
        kind, data = next(iter(obj.items()))
        if not isinstance(data, dict) or "market_result" in data:
            raise ValueError
        if kind == "simulation":
            if "aggregate_detail" in request:
                data["aggregate_detail"] = request["aggregate_detail"]
        elif kind != "relative" or not data.get("basket") or "aggregate_detail" in request:
            raise ValueError
        return obj, sha256(raw).hexdigest()
    except (ValueError, OSError, RecursionError) as exc:
        raise ValueError("Select a regular uploaded JSON under 2 MB containing only simulation or a saved basket relative review.") from exc


def _portfolio_page(result, cursor, inputs):
    """Keep totals global and page aligned rows without splitting a record."""
    report = result.get("attribution", result)
    sections = ("translation", "statement", "daily_detail", "context", "changes", "proposal", "broker_risk")
    groups = [report, *(report[key] for key in sections if key in report)]
    fields = ("accounts", "positions", "differences", "holdings", "contract_positions", "contract_changes", "account_allocation", "rows", "history", "curve")
    if "review" in inputs:
        groups.extend(
            report[k]
            for k in (
                "shadow",
                "imports",
                "book",
                "allocation",
                "quotes",
                "funds",
                "execution",
                "journal",
                "research",
                "relative",
                "history",
                "budget",
                "tape",
                "transfers",
                "income",
                "package",
                "futures",
                "flows",
                "alternative",
                "joint",
                "chain",
                "tree",
            )
            if isinstance(report.get(k), dict)
        )
        groups.extend([report["simulation"][k] for k in ("single", "twap") if "simulation" in report])
        relative = report.get("relative") or {}
        peer = relative.get("peer_view") or {}
        if len(peer.get("classifications", [])) > 8:
            fields += ("classifications",)
        groups.extend(relative[k] for k in ("peer_view", "realized_view") if isinstance(relative.get(k), dict))
        alternative = report.get("alternative", {})
        if isinstance(alternative, dict) and isinstance(alternative.get("flows"), dict):
            groups.append(alternative["flows"])
        groups.extend(report[k]["basket_evidence"] for k in ("execution", "journal")
                      if isinstance(report.get(k), dict) and isinstance(report[k].get("basket_evidence"), dict))
        fields += (
            "orders",
            "open_lots",
            "prior",
            "residual",
            "lookthrough",
            "options",
            "decisions",
            "targets",
            "plans",
            "parents",
            "sectors",
            "spreads",
            "listings",
            "fills",
            "events",
            "funding",
            "archived",
            "order_ids",
            "fill_ids",
        )
    rows = [(group, key, group[key]) for group in groups for key in fields if isinstance(group.get(key), list)]
    periods = [(group, group["return_periods"]) for group in groups if "return_periods" in group]
    template = result.get("status") == "rates_required"
    if template:
        header, *dates = result["template"].splitlines()
        # Every dated CSV row has the same width, including its newline.
        page_size = max(1, (6000 - len(header)) // (len(dates[0]) + 1))
        count = len(dates)
    else:
        page_size = 20
        count = max((len(items) for _, _, items in rows), default=0)
    length = max((len(items) for _, items in periods), default=0)
    # Include supplied rates even when they cancel in the rounded aggregates.
    scope = {k: v for k, v in inputs.items() if k in PortfolioSummaryTool.parameters["properties"]
             and k != "page_cursor" and v is not None}
    fingerprint = sha256(json.dumps([scope, result], sort_keys=True).encode()).hexdigest()[:24]
    offset = recent = 0
    if cursor is not None:
        match = re.fullmatch(r"([a-f0-9]{24}):([0-9]{1,9}):([0-9]{1,9})", cursor) if isinstance(cursor, str) else None
        if not match or match[1] != fingerprint or int(match[2]) > count or int(match[3]) > length:
            return json.dumps({"status": "error", "message": "Remove page_cursor and restart with the same inputs."})
        offset, recent = int(match[2]), int(match[3])

    # The executable alternative often falls on page two. Keep its comparison
    # with hold visible without re-entering a multi-currency book or changing
    # the requested weights. The original, fingerprinted rows remain pageable.
    joint = report.get("joint")
    if isinstance(joint, dict) and not offset:
        comparison = {
            r["plan"]: {key: r[key] for key in (
                "date", "feasible", "equity", "equity_fx_included", "options", "pnl", "margin", "shortfall"
            )}
            for r in joint["rows"]
            if r["plan"] in {"hold", "alternative"} and not r["gaps"]
        }
    else:
        comparison = {}
    for size in range(page_size, 0, -1):
        stop = min(offset + size, count)
        if template:
            result["template"] = "\n".join([header, *dates[offset:stop]])
        earlier = min(recent + min(size, 10), length)
        for group, key, items in rows:
            group[key] = items[offset:stop]
            remaining = max(0, len(items) - stop)
            if group is result.get("changes") and key == "positions":
                group["omitted_count"] = remaining
            elif key == "differences" or (group is report and key == "positions") or offset or remaining:
                group["omitted_" + key] = remaining
        for group, items in periods:
            first = max(0, len(items) - earlier)
            group["return_periods"] = items[first:max(0, len(items) - recent)]
            if first:
                group["omitted_earlier_periods"] = first
        if offset or recent or stop < count or earlier < length:
            result["page"] = dict(row_offset=offset, newer_periods=recent, totals_scope="all_pages")
        if stop < count or earlier < length:
            result["next_page_cursor"] = f"{fingerprint}:{stop}:{earlier}"
        # Match the default separators used when the runtime redacts and re-encodes JSON.
        encoded = json.dumps(result)
        if len(encoded) <= TOOL_RESULT_LIMIT:
            if len(comparison) == 2 and joint.get("omitted_rows"):
                summary = json.dumps(dict(result, joint=dict(joint, hold_vs_alternative=comparison)))
                if len(summary) <= TOOL_RESULT_LIMIT:
                    return summary
            return encoded
    return json.dumps({"status": "error", "message": "Use Portfolio or the local CLI. A single record exceeds the Agent limit."})


class PortfolioSummaryTool(FileBoundTool, BaseTool):
    """Expose the latest local portfolio snapshot as sanitized analysis context."""

    def __init__(self, *, roots=None):
        # A standalone summary client has no permission to resolve artifacts.
        super().__init__(roots=roots)

    name = "portfolio_summary"
    description = (
        "Read broker/import/Paper. Failed sources excluded; null unknown. Portfolio execution reconciliation: review.execution. Multi-leg: review.package. "
        "Paper uses review.paper_account; keep snapshot_id inside review. holdings.spot_times lists price/FX dates. "
        "Fills: review.journal. Assignment: review.options. TWAP/attribution: review={input_file:uploads/name.json}. "
        "TWAP buy plan complete only if unfilled=0. Position remaining=bought-sold. "
        "Protective sells halt buys. No credentials or account numbers."
    )
    catalog_summary = "TWAP/basket uploads via review.input_file and optional aggregate_detail. Paper, ETF risk, options, FIFO and income."
    parameters = {
        "type": "object",
        "properties": {
            "review": {
                "type": "object",
                "description": "Review alone. Discover {fields:list}. For requested TWAP re-aggregation set aggregate_detail:true alongside input_file. Execution, journal, options, income, transfers need no account. Targets: budget+plan,tree,flows. Paper: paper_account; keep paper-* inside review.",
            },
            "history_limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 2000,
                "description": "Complete snapshots, oldest first. Null totals indicate FX gaps. Changes include flows.",
            },
            "snapshot_id": {
                "type": "string",
                "description": "Exact immutable snapshot ID. Defaults to latest.",
            },
            "fx_csv": {
                "type": "string",
                "description": "User FX only. Native,target then prior close (or opening) and each session,rate in target per native. Multiple journals: join template pages with one header. Never infer.",
            },
            "statement_csv": {
                "type": "string",
                "description": "Optional user-supplied key,value rows for journal_version. Require start,end,currency,opening,cash_flow,asset_flow,dividends,fees,closing,closing_cash,positions (count), qty.SYMBOL per closing symbol. Optional daily,YYYY-MM-DD,closing,closing_cash[,cash_flow,asset_flow,dividends,fees] for every session with the same columns. Optional holdings,YYYY-MM-DD,count[,SYMBOL,qty] for every session. Alternatively valued,YYYY-MM-DD,count[,SYMBOL,qty,closing_market_value] for every session. Optional trades,YYYY-MM-DD,count[,SYMBOL,buy|sell,qty,gross,fees] per session, grouped per symbol and side before fees. Optional fills,YYYY-MM-DD,count[,SYMBOL,buy|sell,qty,unit_price,fee] per session, up to 8 decimals. Optional credits,YYYY-MM-DD,count[,SYMBOL,gross_dividend,fee] per session, up to 8 decimals. Keep identical fills and credits. Use 0 only for known empty days. Never mix holdings and valued or infer values.",
            },
            "page_cursor": {
                "type": "string",
                "description": "Repeat inputs with next_page_cursor until absent. Totals and risk_xray_args are global.",
            },
            "include_curve": {
                "type": "boolean",
                "description": "Page account_overview history (90 per account) or daily journal attribution. Opening + cash_flow + asset_flow + net (including FX) = nav. Combined starts at anchor close.",
            },
            "journal_versions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2–20 independent versions. Requires reporting_currency.",
            },
            "reporting_currency": {"type": "string", "description": "Combined journal currency, e.g. USD."},
            "detail_date": {
                "type": "string",
                "description": "Combined journal session YYYY-MM-DD after anchor for account and instrument attribution. Sum positions.net and cash_fx across all pages, counting cash_fx once.",
            },
            "anchor": {"type": "string", "description": "Combined opening close, excluded from returns."},
            "journal_version": {
                "type": "string",
                "description": "Exact version from paper_account strategies. Reconcile imported journal P/L, dividends, fees, flows and time-weighted return.",
            },
            "start": {"type": "string", "description": "First journal session included (YYYY-MM-DD)."},
            "end": {"type": "string", "description": "Last journal session included (YYYY-MM-DD)."},
            "account_overview": {
                "type": "boolean",
                "description": "Anonymous balances include flows. Compare brokers within environments. Exclude contracts from currency weights and unpaid dividends from cash. Shadow execution_coverage uses per-book pre-fee turnover.",
            },
            "change_currency": {
                "type": "string",
                "description": "Display currency for compare_from only. Defaults to USD. Other units use unsuffixed amounts.",
            },
            "compare_from": {
                "type": "string",
                "description": "Earlier snapshot ID or 'previous' for a value comparison. By alias. cash_effects splits FX and balances. margin_equity includes flows. Exclude contract_changes from totals. Never infer returns, trades or deposits from snapshots.",
            },
            "target_weights": {
                "type": "object",
                "additionalProperties": {"type": "number"},
                "description": "User fractions by canonical_id or CASH summing to 1. Pin snapshot_id. No orders or invented targets.",
            },
        },
        "required": [],
    }
    repeatable = True
    is_readonly = True

    def execute(self, **kwargs: Any) -> str:
        """Return the sanitized portfolio context as a JSON envelope.

        Returns:
            A JSON string with ``status`` ``ok`` and the context, ``empty``
            with a hint when no usable snapshot exists, or ``error`` when a
            requested ``snapshot_id`` is unavailable.
        """
        # The Agent supplies its working directory even for read-only tools.
        # It is neither a review field nor part of a paged request's identity.
        run_dir = kwargs.pop("run_dir", None)
        try:
            return self._summary(kwargs, run_dir)
        except InvalidPortfolioScope as exc:
            return json.dumps({"status": "error", "error_code": "invalid_portfolio_scope", "message": str(exc)})
        except DuplicateConnectionId:
            return json.dumps({
                "status": "error", "error_code": "duplicate_connection_id",
                "message": "Ask the user to resolve duplicate IDs in the local connection center before retrying.",
            })

    def _summary(self, kwargs: dict[str, Any], run_dir=None) -> str:
        from src.portfolio.fx import DISPLAY_RATE_CURRENCIES

        if "review" in kwargs:
            if set(kwargs) - {"review", "page_cursor"}:
                return json.dumps({"status": "error", "message": (
                    "Pass review separately. Remove history_limit (even the default), snapshot_id and all "
                    "other top-level options. Put any snapshot_id inside review. Only page_cursor may accompany "
                    "review when continuing the same result."
                )})
            try:
                review = kwargs["review"]
                if isinstance(review, dict) and "fields" in review:
                    from .research_fields import portfolio_fields

                    if kwargs.get("page_cursor") is not None:
                        raise ValueError("fields is discovery only, not a saved result selector. To read the next page, "
                                         "repeat the entire original review (account, marks, plan, candidates and flows/tree), "
                                         "unchanged, with page_cursor. Do not replace it with fields.")
                    if set(review) != {"fields"}:
                        raise ValueError('Pass fields alone for discovery, e.g. review={"fields":"history"}. '
                                         'For calculation remove fields and pass the actual section inside review.')
                    report = dict(read_only=True, schema=portfolio_fields(review["fields"]))
                else:
                    attachment = None
                    if isinstance(review, dict) and "input_file" in review:
                        review, attachment = _uploaded_review(review, self.roots)
                    simulation = review.get("simulation") if isinstance(review, dict) else None
                    if isinstance(simulation, dict) and "market_result" in simulation:
                        from src.portfolio.review_paper import from_market

                        review = dict(review, simulation=from_market(simulation, run_dir, self.roots))
                    plan = review.get("plan") if isinstance(review, dict) else None
                    active = plan.get("active_risk") if isinstance(plan, dict) else None
                    if isinstance(active, dict) and "market_result" in active:
                        from src.portfolio.review_active import from_market

                        review = dict(review, plan=dict(plan, active_risk=from_market(
                            active, plan.get("targets", {}), run_dir, self.roots)))
                    relative = review.get("relative") if isinstance(review, dict) else None
                    if isinstance(relative, dict) and "market_result" in relative:
                        from src.portfolio.review_basket_relative import from_market

                        review = dict(review, relative=from_market(relative, run_dir, self.roots))
                    report = PortfolioService().review(review)
                    if attachment:
                        report["input_sha256"] = attachment
                return _portfolio_page({"status": "ok", **report}, kwargs.get("page_cursor"), kwargs)
            except ValueError as exc:
                return json.dumps({"status": "error", "message": str(exc)})
        currency = kwargs.get("change_currency", "USD")
        if "change_currency" in kwargs and (kwargs.get("compare_from") is None or currency not in DISPLAY_RATE_CURRENCIES):
            return json.dumps({"status": "error", "message": "Use a supported change_currency with compare_from."})
        cursor = kwargs.get("page_cursor")
        curve = kwargs.get("include_curve", False)
        if not isinstance(curve, bool) or (curve and not (
            kwargs.get("journal_version") or kwargs.get("journal_versions") or kwargs.get("account_overview") is True
        )):
            return json.dumps({"status": "error", "message": "Use include_curve=true with a journal or account_overview=true."})
        if kwargs.get("history_limit") is not None:
            limit = kwargs["history_limit"]
            if type(limit) is not int or not 1 <= limit <= 2000:
                return json.dumps({"status": "error", "message": "Use an integer history_limit from 1 to 2000."})
            if any(kwargs.get(key) is not None for key in self.parameters["properties"]
                   if key not in {"history_limit", "page_cursor"}):
                return json.dumps({"status": "error", "message": "Request portfolio history separately."})
            history = PortfolioService().history(limit)
            return _portfolio_page({"status": "ok", "history": history, "observations": len(history),
                                    "includes_cash_flows": True}, cursor, kwargs)
        if any(kwargs.get(key) is not None for key in ("journal_versions", "reporting_currency", "anchor", "detail_date")):
            from src.portfolio.combined import combined_attribution

            if any(kwargs.get(k) is not None for k in (
                "journal_version", "snapshot_id", "compare_from", "target_weights", "statement_csv", "start",
            )) or kwargs.get("account_overview"):
                return json.dumps({"status": "error", "message": "Request combined journals separately."})
            try:
                result = combined_attribution(kwargs.get("journal_versions"), kwargs.get("reporting_currency"),
                                              detail_date=kwargs.get("detail_date"),
                                              anchor=kwargs.get("anchor"), through=kwargs.get("end"),
                                              fx_csv=kwargs.get("fx_csv"))
            except ValueError as exc:
                return json.dumps({"status": "error", "message": str(exc)})
            if result["status"] == "ok":
                rates = result.pop("rates")
                result["non_common_sessions"] = sum(bool(r["closed"]) for r in result["curve"])
                if not curve:
                    result.pop("curve")
                elif rates:
                    for point in result["curve"]:
                        point["rates"] = rates[point["date"]]
            return _portfolio_page(result, cursor, kwargs)
        if any(kwargs.get(key) is not None for key in ("journal_version", "start", "end", "statement_csv", "fx_csv")):
            from src.portfolio.attribution import journal_attribution

            if kwargs.get("account_overview") or any(
                kwargs.get(key) is not None for key in ("snapshot_id", "compare_from", "target_weights")
            ):
                return json.dumps({"status": "error", "message": "Request journal attribution separately."})
            try:
                report = journal_attribution(kwargs.get("journal_version"), kwargs.get("start"), kwargs.get("end"),
                                             statement_csv=kwargs.get("statement_csv"), fx_csv=kwargs.get("fx_csv"))
            except ValueError as exc:
                return json.dumps({"status": "error", "message": str(exc)})
            report["sessions"] = len(report["curve"])
            if not curve:
                report.pop("curve")
                if "translation" in report:
                    report["translation"].pop("curve")
            return _portfolio_page({"status": "ok", "attribution": report}, cursor, kwargs)
        raw_id = kwargs.get("snapshot_id")
        snapshot_id = None if raw_id is None else str(raw_id).strip()
        if kwargs.get("account_overview") is True:
            if kwargs.get("compare_from") is not None or kwargs.get("target_weights") is not None:
                return json.dumps({"status": "error", "message": "Request account_overview separately."})
            try:
                data = PortfolioService().accounts(snapshot_id, anonymize=True, paged_history=curve)
            except (DuplicateConnectionId, InvalidPortfolioScope):
                raise
            except ValueError:
                return json.dumps({"status": "error", "error_code": "snapshot_not_found"})
            return _portfolio_page({"status": "ok", **data}, cursor, kwargs)
        context = PortfolioService().analysis_context(snapshot_id=snapshot_id)
        if context is None:
            if cursor is not None:
                return json.dumps({"status": "error", "message": "Snapshot unavailable. Restart without page_cursor."})
            if snapshot_id is not None:
                return json.dumps(
                    {
                        "status": "error",
                        "error_code": "snapshot_not_found",
                        "snapshot_id": snapshot_id,
                        "message": (
                            "Keep a returned Paper fingerprint inside review.snapshot_id, together with "
                            "review.paper_account and the same paper_marks. First review only the selected "
                            "existing Paper account to obtain its fingerprint; never derive it from the account id."
                            if snapshot_id.startswith(("paper-", "paper:")) else
                            "The requested portfolio snapshot is unavailable or incompatible."
                        ),
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "status": "empty",
                    "message": "No broker/import snapshot exists. An explicitly selected existing local Paper account "
                               "is separate: pass portfolio_summary(review={paper_account: selected_id}). "
                               "Use review={fields:paper_marks} for missing prices and their valuation time. "
                               "Refresh Portfolio for broker/import data. No account creation is needed for a read-only review.",
                },
                ensure_ascii=False,
            )
        result = {"status": "ok", "context": context}
        if kwargs.get("compare_from") is not None:
            baseline = str(kwargs["compare_from"]).strip()
            changes = PortfolioService().changes(context["snapshot_id"], None if baseline == "previous" else baseline, currency=currency)
            if changes.get("status") == "ok":
                for account in changes.get("accounts", []):
                    account.pop("opening", None)
                    account.pop("closing", None)
                    account.pop("opening_usd", None)
                    account.pop("closing_usd", None)
                rows = changes["positions"]
                for row in rows:
                    row.pop("opening_quantity", None)
                    row.pop("closing_quantity", None)
                    delta = row.pop("quantity_change")
                    row["quantity_direction"] = "increase" if delta > 0 else "decrease" if delta < 0 else "unchanged"
            result["changes"] = changes
        if kwargs.get("target_weights") is not None:
            if not snapshot_id:
                return json.dumps({"status": "error", "message": "target_weights requires snapshot_id"})
            try:
                proposal = PortfolioService().rebalance(snapshot_id, kwargs["target_weights"])
                result["proposal"] = proposal
                if context["display_currency"] != proposal["currency"]:
                    context["captured_currency"] = context["display_currency"]
                    context["display_currency"] = proposal["currency"]
                    context["totals"] = {**context["totals"], "display": proposal["display_total"]}
            except ValueError as exc:
                return json.dumps({"status": "error", "message": str(exc)})
        return _portfolio_page(result, cursor, kwargs)
