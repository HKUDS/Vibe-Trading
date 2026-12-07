"""Factor analysis tool: compute IC/IR, layered backtest, and output analysis report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from src.agent.tools import BaseTool, FileBoundTool
from src.factors.factor_analysis_core import compute_ic_series, compute_group_equity
from src.tools.path_utils import OUTSIDE_READABLE_ROOTS, OUTSIDE_WRITE_ROOTS, allowed_file_roots, allowed_write_roots, resolve_output_dir, resolve_safe_path

# Backward-compatible aliases for any external imports of the private names.
_compute_ic_series = compute_ic_series
_compute_group_equity = compute_group_equity


def run_factor_analysis(
    factor_csv: str, return_csv: str, output_dir: str, n_groups: int = 5
) -> str:
    """Run the full factor analysis pipeline: IC/IR + layered backtest.

    Args:
        factor_csv: Path to factor values CSV (index=date, columns=codes).
        return_csv: Path to returns CSV (same structure).
        output_dir: Directory for output files.
        n_groups: Number of quantile groups; default 5.

    Returns:
        JSON-formatted analysis summary.
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    try:
        factor_df = pd.read_csv(factor_csv, index_col=0, parse_dates=True)
        return_df = pd.read_csv(return_csv, index_col=0, parse_dates=True)
    except Exception as e:
        return json.dumps({"status": "error", "error": f"Failed to read CSV: {e}"}, ensure_ascii=False)

    if factor_df.empty or return_df.empty:
        return json.dumps({"status": "error", "error": "Factor or return data is empty"}, ensure_ascii=False)

    if n_groups < 1:
        return json.dumps(
            {"status": "error", "error": f"n_groups must be >= 1, got {n_groups}"},
            ensure_ascii=False,
        )

    ic_series = compute_ic_series(factor_df, return_df)
    if ic_series.empty:
        return json.dumps(
            {"status": "error", "error": "IC computation failed: insufficient shared dates/assets (need at least 5 per day)"},
            ensure_ascii=False,
        )

    ic_series.to_csv(out_path / "ic_series.csv", header=["IC"])

    ic_mean = float(ic_series.mean())
    # ``Series.std()`` uses ddof=1, so a single IC observation yields NaN and
    # poisons the JSON summary (sibling to metrics.py's single-bar vol guard).
    ic_std = float(ic_series.std()) if len(ic_series) > 1 else 0.0
    ir = ic_mean / ic_std if ic_std > 0 else 0.0
    ic_positive_ratio = float((ic_series > 0).mean())

    summary = {
        "ic_mean": round(ic_mean, 6),
        "ic_std": round(ic_std, 6),
        "ir": round(ir, 4),
        "ic_positive_ratio": round(ic_positive_ratio, 4),
        "ic_count": len(ic_series),
    }
    (out_path / "ic_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )

    equity_df = compute_group_equity(factor_df, return_df, n_groups)
    if equity_df.empty:
        return json.dumps(
            {"status": "error", "error": "Layered backtest failed: insufficient valid cross-section dates"},
            ensure_ascii=False,
        )
    equity_df.to_csv(out_path / "group_equity.csv")

    # Long-short spread: last group vs. first group
    long_short_ret = float(equity_df.iloc[-1, -1] - equity_df.iloc[-1, 0])

    result = {
        "status": "ok",
        "ic_mean": summary["ic_mean"],
        "ic_std": summary["ic_std"],
        "ir": summary["ir"],
        "ic_positive_ratio": summary["ic_positive_ratio"],
        "ic_count": summary["ic_count"],
        "n_groups": n_groups,
        "long_short_spread": round(long_short_ret, 4),
        "group_final_equity": {
            col: round(float(equity_df[col].iloc[-1]), 4) for col in equity_df.columns
        },
        "output_dir": str(out_path),
        "files": ["ic_series.csv", "ic_summary.json", "group_equity.csv"],
    }
    return json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)


class FactorAnalysisTool(FileBoundTool, BaseTool):
    """Factor analysis tool: compute IC/IR and layered NAV."""

    name = "factor_analysis"
    description = "Compute IC/IR and layered (quantile-group) NAV from a factor-values CSV and a returns CSV, and write the analysis report to output_dir."
    catalog_summary = "Evaluate your own factor CSV against a returns CSV by IC/IR and quantile NAV; for bundled alphas use alpha_bench."
    parameters = {
        "type": "object",
        "properties": {
            "factor_csv": {
                "type": "string",
                "description": "Factor values CSV path (index=date, columns=codes)",
            },
            "return_csv": {
                "type": "string",
                "description": "Returns CSV path (same structure)",
            },
            "n_groups": {
                "type": "integer",
                "description": "Number of quantile groups",
                "default": 5,
            },
            "output_dir": {
                "type": "string",
                "description": "Output directory for results, relative to run_dir; it must stay inside run_dir or the write roots",
            },
        },
        "required": ["factor_csv", "return_csv", "output_dir"],
    }

    def execute(self, **kwargs: Any) -> str:
        """Run factor analysis.

        Args:
            **kwargs: Must include factor_csv, return_csv, output_dir. Optional n_groups and run_dir.

        Returns:
            JSON-formatted analysis summary, an ``outside_write_roots`` error naming
            the allowed roots when output_dir resolves outside them, or an
            ``outside_readable_roots`` error when an input CSV does.
        """
        run_dir = kwargs.get("run_dir")
        try:
            output_dir = resolve_output_dir(str(kwargs["output_dir"]), run_dir, roots=self.roots)
        except ValueError as exc:
            return json.dumps(
                {"status": "error", "error_code": OUTSIDE_WRITE_ROOTS, "error": str(exc)}, ensure_ascii=False,
            )
        # The inputs are read inside the run directory, a readable root, or where this tool may write.
        readable = list(dict.fromkeys([*allowed_file_roots(roots=self.roots), *allowed_write_roots(roots=self.roots)]))
        try:
            factor_csv, return_csv = (
                resolve_safe_path(str(kwargs[key]), run_dir, readable, roots=self.roots, purpose="read")
                for key in ("factor_csv", "return_csv")
            )
        except ValueError as exc:
            return json.dumps(
                {"status": "error", "error_code": OUTSIDE_READABLE_ROOTS, "error": str(exc)}, ensure_ascii=False,
            )
        return run_factor_analysis(
            factor_csv=str(factor_csv),
            return_csv=str(return_csv),
            output_dir=str(output_dir),
            n_groups=kwargs.get("n_groups", 5),
        )
