"""Shared agent entry for reproducible, research-only experiments."""

from __future__ import annotations

import json

from src.tools.tool_errors import status_error
from src.agent.tools import BaseTool


class ResearchLabTool(BaseTool):
    name = "research_lab"
    description = (
        "Run research-only experiments from saved run artifacts: cost_sensitivity re-executes sealed price inputs; "
        "walk_forward selects constructor parameters on training data then freezes them for OOS/holdout; "
        "factor_audit checks formula/warmup contracts; replay verifies persisted task artifacts without an LLM or network. "
        "execution advances shared Paper or compares batch and streaming fills. "
        "Use catalog for available runs, parameters and replay prompts, or show with job_id to recover a report."
    )
    catalog_summary = (
        "Run research-only experiments on saved backtest runs: cost sensitivity, walk-forward, "
        "factor audit and artifact replay."
    )
    is_readonly = False
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["catalog", "show", "cost_sensitivity", "walk_forward", "factor_audit", "replay", "execution"],
            },
            "request": {
                "type": "object",
                "description": "For run_dir from a project include its report_sha256 as source_card_sha256. costs: run_dir, scenarios[{name,fee_multiplier,extra_slippage_bps,initial_cash?}], optional reporting {base,accounts:[{run_id,report_sha256}],rates:{YYYY-MM-DD:{HKD,CNY}}} in units per USD, optional shared_cash {allocations,fx_spread_bps,settlement_sessions}. execution: symbol, kind (equity/future/call/put), initial_cash, tick, fee_per_unit (0 with US equity fee_periods and optional month_to_date_shares), observations [{at,open,prior_volume,target,decided_at}] with ns timestamps, or bids and asks for depth. Optional rolls, settlement, passive, broker {currency:USD, fills?:[{symbol,at,quantity,price,fee?,order_id?,execution_id?}], orders?, balance?, position?, settlement?}. For shared USD minutes use kind=minute_basket, initial_cash, participation, slippage_bps, impact, fee_periods, bars[{at,open,volume,weights?,decided_at?}]. For US/HK use kind=minute_portfolio with instruments, bars with hkd_per_usd if any HK symbol, fx_spread_bps, actions, optional settlement_sessions and previous {job_id,report_sha256}. Depth accepts route {venue,latency_ns}. For persistent Paper use only paper_id,through,run_dir,source_card_sha256,reporting with shared_cash, optional fetch_fx. walk_forward: run_dir,candidates[{name,parameters}],train_bars,test_bars, optional history_audit (three extra boundary checks),holdout_bars,max_folds,objective,training. audit: optional alpha_ids. replay: run_dir, optional case_ids,trace_dir. show: job_id and optional report_sha256 from the project to reject a different report. Include accounts_csv (1-based scenario) with the digest for verified consolidated rows, offset starts at 0.",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    }

    def execute(self, **kwargs) -> str:
        from src.research_lab import service
        from src.tools.redaction import redact_text

        try:
            action = kwargs["action"]
            payload = kwargs.get("request") or {}
            if action == "show" and "accounts_csv" in payload:
                return _account_rows(payload)
            result = (
                service.catalog()
                if action == "catalog"
                else service.review_job(payload["job_id"], payload.get("report_sha256"))
                if action == "show"
                else service.run(action, payload)
            )
            if action == "show" and "report_sha256" in payload and not payload["report_sha256"]:
                raise ValueError("Provide the original report digest or omit report_sha256.")
            if action == "catalog":
                case_id = payload.get("case_id")
                result["cases"] = (
                    [row for row in result["cases"] if row["id"] == case_id]
                    if case_id
                    else [{key: row[key] for key in ("id", "scenario")} for row in result["cases"]]
                )
                result["runs"] = result["runs"][:20]
                result["help"] = "Use catalog with request.case_id to read a task's exact original prompt."
            encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
            if len(encoded) > 9000:
                identifier = result.get("id")
                report = result.get("result", result)
                summary = {key: value for key, value in report.items() if key not in {"rows", "folds", "reports", "trial_evidence"}}
                result = {key: result[key] for key in ("id", "action", "status", "error", "report_sha256", "report_hash_origin", "evidence_check", "source_check") if key in result}
                if report.get("kind") == "execution":
                    for mode in ("batch", "incremental"):
                        journal = report[mode]
                        summary[mode] = {"fills": len(journal["fills"]), **{
                            key: journal[key] for key in ("balance", "position", "positions", "equity", "receivables", "pending_sales", "minutes", "state_sha256")
                            if key in journal
                        }}
                if report.get("kind") == "cost_sensitivity":
                    # Up to 20 scenarios. Retain measured effects, omitting
                    # repeated paths, full trial hashes and the redundant rank.
                    summary.pop("ranking", None)
                    summary["scenarios"] = [
                        {
                            **{k: row[k] for k in ("name", "fee_multiplier", "extra_slippage_bps", "total_return",
                                                   "max_drawdown", "trade_count", "initial_cash") if k in row},
                            **{k: row["execution"][k] for k in ("fill_ratio", "fees", "slippage")
                               if k in row.get("execution", {})},
                            **({"replay_identical": row["replay"]["identical"]} if "replay" in row else {}),
                            **({"consolidated_return": row["consolidated"]["total_return"],
                                "base": row["consolidated"]["base"]} if "consolidated" in row else {}),
                        }
                        for row in report.get("rows", [])
                    ]
                if report.get("kind") == "walk_forward" and isinstance(report.get("holdout"), dict):
                    holdout = report["holdout"]
                    summary["holdout"] = {
                        k: holdout[k] for k in ("name", "test_start", "test_end", "total_return", "selection_sha256")
                        if k in holdout
                    }
                if report.get("kind") == "factor_audit":
                    summary["findings"] = [
                        {"id": row["id"], "findings": row.get("findings", [])}
                        for row in report.get("rows", [])
                        if not row["valid"]
                    ][:20]
                result.update(
                    summary=summary,
                    omitted="Detailed tables omitted from this tool envelope; open the complete persisted JSON report.",
                )
                if identifier:
                    result["report_path"] = str(service.job_root(identifier) / "report.json")
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
            if len(encoded) > 9000:
                result = {key: result[key] for key in ("id", "action", "status", "report_path", "report_sha256", "report_hash_origin", "evidence_check", "source_check") if key in result}
                result["omitted"] = "Report exceeds the tool budget. Read the persisted report, or narrow catalog by case_id."
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
            return encoded
        except (ValueError, OSError, KeyError) as exc:
            return status_error(redact_text(str(exc)))


def _account_rows(payload):
    import csv
    import io
    from hashlib import sha256
    from itertools import islice
    from src.research_lab.service import consolidated_csv

    offset = payload.get("offset", 0)
    if type(offset) is not int or not 0 <= offset < 2**63 - 1:
        raise ValueError("Use a non-negative integer offset.")
    raw = consolidated_csv(payload["job_id"], payload.get("report_sha256"), payload["accounts_csv"])
    reader = csv.reader(io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", newline=""))
    result = dict(job_id=payload["job_id"], report_sha256=payload["report_sha256"],
                  accounts_csv=payload["accounts_csv"], sha256=sha256(raw).hexdigest(),
                  columns=next(reader, []), rows=[], offset=offset)
    for row in islice(reader, offset, None):
        result["rows"].append(row)
        if len(json.dumps(result)) > 8800:
            result["rows"].pop()
            if not result["rows"]:
                raise ValueError("Row exceeds the tool budget. Download the account CSV in Lab.")
            result["next_offset"] = offset + len(result["rows"])
            break
    return json.dumps(result)
