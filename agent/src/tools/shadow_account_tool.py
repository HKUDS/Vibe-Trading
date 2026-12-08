"""Shadow Account BaseTool wrappers (auto-discovered by `src.tools` registry).

Four tools, all thin — business logic lives in `src.shadow_account`:
    extract_shadow_strategy → extractor.extract_shadow_profile
    run_shadow_backtest     → backtester.run_shadow_backtest
    render_shadow_report    → reporter.render_shadow_report
    scan_shadow_signals     → scanner.scan_today_signals
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots

import json
import logging
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from src.agent.tools import BaseTool, FileBoundTool
from src.tools.path_utils import safe_user_path
from src.shadow_account import (
    extract_shadow_profile,
    load_profile,
    render_shadow_report,
    run_shadow_backtest,
    save_profile,
)
from src.shadow_account.backtester import load_cached_result
from src.shadow_account.scanner import scan_today_signals

logger = logging.getLogger(__name__)


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"status": "error", "error": message, **extra}, ensure_ascii=False)


def _ok(**payload: Any) -> str:
    return json.dumps({"status": "ok", **payload}, ensure_ascii=False, default=str)


def _int_arg(value: Any, field: str, default: int) -> int:
    """Resolve an optional integer argument from tool kwargs.

    Args:
        value: Raw argument value; ``None`` and ``""`` mean "not supplied".
        field: Argument name, used in the error message.
        default: Value to use when the argument was not supplied.

    Returns:
        The requested integer, or ``default`` when the argument was absent.

    Raises:
        ValueError: If the value is present but not an integer. Only an absent
            value may fall back to the default — silently replacing a malformed
            explicit value would answer a different question than was asked.
    """
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be an integer, got {value!r}") from None


def _validate_optional_journal_path(raw: Any, *, roots: FileRoots) -> str | None:
    """Validate a journal_path kwarg that may be missing/empty.

    Returns the resolved path string, or None when the caller didn't pass
    one. Raises ValueError (already the contract of `safe_user_path`) when
    the path escapes the user envelope.
    """
    if not raw:
        return None
    return str(safe_user_path(raw, roots=roots))


# ---------------- Tool 1: extract ----------------

class ExtractShadowStrategyTool(FileBoundTool, BaseTool):
    """Extract a Shadow Account profile from a user's trade journal."""

    name = "extract_shadow_strategy"
    description = (
        "Extract implicit trading rules from the user's profitable roundtrips "
        "and produce a Shadow Account profile (3-5 human-readable if-then rules). "
        "Run `analyze_trade_journal` first if the journal hasn't been parsed. "
        "Returns shadow_id + rules preview; profile is persisted to "
        "~/.vibe-trading/shadow_accounts/."
    )
    catalog_summary = (
        "Extract 3-5 if-then trading rules from the user's profitable roundtrips into a Shadow "
        "Account profile."
    )
    parameters = {
        "type": "object",
        "properties": {
            "journal_path": {
                "type": "string",
                "description": "Path to the CSV/Excel broker export (Tonghuashun/Eastmoney/Futu/generic).",
            },
            "min_support": {
                "type": "integer",
                "description": "Minimum profitable roundtrips required to back one rule.",
                "default": 3,
            },
            "max_rules": {
                "type": "integer",
                "description": "Maximum number of rules to return (typically 3-5).",
                "default": 5,
            },
        },
        "required": ["journal_path"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        journal_path = kwargs.get("journal_path")
        if not journal_path:
            return _err("journal_path is required")
        try:
            journal_path = str(safe_user_path(journal_path, roots=self.roots))
        except ValueError as exc:
            return _err(str(exc))
        try:
            min_support = _int_arg(kwargs.get("min_support"), "min_support", 3)
            max_rules = _int_arg(kwargs.get("max_rules"), "max_rules", 5)
        except ValueError as exc:
            return _err(str(exc))
        try:
            profile = extract_shadow_profile(
                journal_path,
                min_support=min_support,
                max_rules=max_rules,
            )
        except (FileNotFoundError, ValueError) as exc:
            return _err(str(exc))
        except Exception as exc:  # pragma: no cover — defensive
            logger.exception("extract_shadow_strategy failed")
            return _err(f"unexpected error: {exc}")

        save_profile(profile)
        rules_preview = [
            {
                "rule_id": r.rule_id,
                "human_text": r.human_text,
                "support_count": r.support_count,
                "coverage_rate": r.coverage_rate,
                "holding_days_range": list(r.holding_days_range),
            }
            for r in profile.rules
        ]
        return _ok(
            shadow_id=profile.shadow_id,
            profile_text=profile.profile_text,
            source_market=profile.source_market,
            profitable_roundtrips=profile.profitable_roundtrips,
            total_roundtrips=profile.total_roundtrips,
            typical_holding_days=list(profile.typical_holding_days),
            rules=rules_preview,
        )


# ---------------- Tool 2: backtest ----------------

class RunShadowBacktestTool(FileBoundTool, BaseTool):
    """Run multi-market backtest for an extracted Shadow Account."""

    name = "run_shadow_backtest"
    description = (
        "Run a multi-market backtest (A-share/HK/US/crypto) on a Shadow Account "
        "profile and compute delta-PnL attribution vs the user's realized trades. "
        "Markets are backtested per settlement currency (CNY / HKD / USD pools; "
        "us + crypto share the USD pool); the headline PnL uses the profile's "
        "source-market currency. "
        "Requires `extract_shadow_strategy` to have been run first."
    )
    catalog_summary = (
        "Backtest a Shadow Account profile across A-share, HK, US and crypto and attribute delta "
        "PnL against realized trades."
    )
    parameters = {
        "type": "object",
        "properties": {
            "shadow_id": {"type": "string", "description": "Shadow ID returned by extract_shadow_strategy."},
            "window_start": {
                "type": "string",
                "description": "Backtest window start (ISO date). Default: today - 1y.",
            },
            "window_end": {
                "type": "string",
                "description": "Backtest window end (ISO date). Default: today.",
            },
            "markets": {
                "type": "array",
                "items": {"type": "string", "enum": ["china_a", "hk", "us", "crypto"]},
                "description": "Markets to include. Default: all four.",
            },
            "journal_path": {
                "type": "string",
                "description": "Original journal path (enables attribution). Optional.",
            },
        },
        "required": ["shadow_id"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        shadow_id = kwargs.get("shadow_id")
        if not shadow_id:
            return _err("shadow_id is required")
        try:
            profile = load_profile(shadow_id)
        except FileNotFoundError as exc:
            return _err(str(exc))

        today = date.today()
        window_end = kwargs.get("window_end") or today.isoformat()
        window_start = kwargs.get("window_start") or (today - timedelta(days=365)).isoformat()
        markets = tuple(kwargs.get("markets") or ("china_a", "hk", "us", "crypto"))

        try:
            journal_path = _validate_optional_journal_path(kwargs.get("journal_path"), roots=self.roots)
        except ValueError as exc:
            return _err(str(exc))
        try:
            result = run_shadow_backtest(
                profile,
                window_start=window_start,
                window_end=window_end,
                markets=markets,
                journal_path=journal_path,
            )
        except ValueError as exc:
            return _err(str(exc))
        except Exception as exc:  # pragma: no cover — defensive
            logger.exception("run_shadow_backtest failed")
            return _err(f"unexpected error: {exc}")

        return _ok(
            shadow_id=result.shadow_id,
            window=[window_start, window_end],
            markets=list(markets),
            per_market=result.per_market,
            combined=result.combined,
            shadow_total_pnl=result.shadow_total_pnl,
            real_total_pnl=result.real_total_pnl,
            delta_pnl=result.delta_pnl,
            attribution=asdict(result.attribution),
            equity_points=len(result.equity_curves.get("combined", [])),
        )


# ---------------- Tool 3: render ----------------

class RenderShadowReportTool(FileBoundTool, BaseTool):
    """Render a Shadow Account PDF report from a completed backtest."""

    name = "render_shadow_report"
    description = (
        "Generate the Shadow Account PDF (8 sections + charts) for a shadow_id. "
        "Requires a backtest to have been run; otherwise the report renders "
        "with empty metrics. Returns paths to html/pdf + structured JSON."
    )
    catalog_summary = (
        "Render the Shadow Account PDF report (8 sections with charts) for a shadow_id once its "
        "backtest has run."
    )
    parameters = {
        "type": "object",
        "properties": {
            "shadow_id": {"type": "string", "description": "Shadow ID returned by extract_shadow_strategy."},
            "include_today_signals": {
                "type": "boolean",
                "default": True,
                "description": "Append today's rule matches to the report.",
            },
            "window_start": {
                "type": "string",
                "description": "Backtest window start (ISO date). Default: today - 1y.",
            },
            "window_end": {
                "type": "string",
                "description": "Backtest window end (ISO date). Default: today.",
            },
            "journal_path": {
                "type": "string",
                "description": "Original journal path (enables attribution). Optional.",
            },
        },
        "required": ["shadow_id"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        shadow_id = kwargs.get("shadow_id")
        if not shadow_id:
            return _err("shadow_id is required")
        try:
            profile = load_profile(shadow_id)
        except FileNotFoundError as exc:
            return _err(str(exc))

        try:
            journal_path = _validate_optional_journal_path(kwargs.get("journal_path"), roots=self.roots)
        except ValueError as exc:
            return _err(str(exc))

        today = date.today()
        window_end = kwargs.get("window_end") or today.isoformat()
        window_start = kwargs.get("window_start") or (today - timedelta(days=365)).isoformat()
        result = load_cached_result(
            profile, window_start=window_start, window_end=window_end,
        )
        if result is None:
            try:
                result = run_shadow_backtest(
                    profile,
                    window_start=window_start,
                    window_end=window_end,
                    journal_path=journal_path,
                )
            except Exception as exc:  # pragma: no cover — defensive
                logger.warning("backtest failed during report render: %s", exc)
                from src.shadow_account.models import AttributionBreakdown, ShadowBacktestResult
                result = ShadowBacktestResult(
                    shadow_id=profile.shadow_id,
                    per_market={}, combined={"error": str(exc)}, equity_curves={},
                    attribution=AttributionBreakdown(
                        missed_signals_pnl=0.0, noise_trades_pnl=0.0, early_exit_pnl=0.0,
                        late_exit_pnl=0.0, overtrading_pnl=0.0, counterfactual_trades=(),
                    ),
                    shadow_total_pnl=None,
                    real_total_pnl=None,
                    delta_pnl=None,
                )

        today_signals = (
            scan_today_signals(profile) if kwargs.get("include_today_signals", True) else []
        )
        report = render_shadow_report(profile, result, today_signals=today_signals)
        payload = {
            "shadow_id": profile.shadow_id,
            "html_path": report["html_path"],
            "pdf_path": report["pdf_path"],
            "engine": report["engine"],
            "delta_pnl": result.delta_pnl,
            "report_url": f"/shadow-reports/{profile.shadow_id}",
        }
        if report["pdf_path"]:
            from src.tools.report_artifacts import publish_pdf
            payload.update(publish_pdf(Path(report["pdf_path"])))
            payload["pdf_url"] = f"/shadow-reports/{profile.shadow_id}?format=pdf"
        return _ok(**payload)


# ---------------- Tool 4: scan ----------------

class ScanShadowSignalsTool(FileBoundTool, BaseTool):
    """Scan the market for symbols matching a Shadow Account's rules (research only)."""

    name = "scan_shadow_signals"
    description = (
        "List today's symbols that fall within the Shadow Account's entry "
        "cadence (research use only — not a trade recommendation)."
    )
    catalog_summary = (
        "List today's symbols inside a Shadow Account's entry cadence, for research only and not "
        "as trade recommendations."
    )
    parameters = {
        "type": "object",
        "properties": {
            "shadow_id": {"type": "string", "description": "Shadow ID returned by extract_shadow_strategy."},
            "date": {
                "type": "string",
                "description": "ISO YYYY-MM-DD target date. Default: today.",
            },
            "per_market": {
                "type": "integer",
                "default": 3,
                "description": "Maximum matches returned per market.",
            },
        },
        "required": ["shadow_id"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        shadow_id = kwargs.get("shadow_id")
        if not shadow_id:
            return _err("shadow_id is required")
        # Arguments are validated before the profile load so a schema error is
        # reported as such instead of being masked by a missing-profile error.
        try:
            per_market = _int_arg(kwargs.get("per_market"), "per_market", 3)
        except ValueError as exc:
            return _err(str(exc))
        try:
            profile = load_profile(shadow_id)
        except FileNotFoundError as exc:
            return _err(str(exc))

        target = kwargs.get("date") or None
        signals = scan_today_signals(profile, target_date=target, per_market=per_market)
        return _ok(
            shadow_id=profile.shadow_id,
            target_date=target or "today",
            matches=signals,
            disclaimer="Research use only - not investment advice.",
        )
