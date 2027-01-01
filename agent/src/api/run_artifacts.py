"""Readers for persisted run artifacts shared by the run detail and preview routes."""

from __future__ import annotations

import csv
from itertools import islice
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src.api.models import BacktestMetrics
from src.reports.backtest import published_files
from src.ui_services import load_csv_records, load_json_file

EQUITY_CURVE_MAX_POINTS = 1000

# Artifacts a run card can show: metrics, curves, trades, positions, validation
# or strategy source.
_REPORT_ARTIFACT_RE = re.compile(
    r"(?:metrics|equity|trades|positions|ohlcv|validation|strategy)\.(?:csv|json|pine|py)$",
    re.IGNORECASE,
)


def load_backtest_metrics(run_dir: Path) -> Optional[BacktestMetrics]:
    """Parse ``artifacts/metrics.csv`` into backtest metrics.

    Args:
        run_dir: Run directory.

    Returns:
        Parsed metrics, or ``None`` when the file is missing or lacks the
        required summary fields.
    """
    rows = load_csv_records(run_dir / "artifacts" / "metrics.csv", limit=1)
    if not rows:
        return None
    parsed: Dict[str, Any] = {}
    for key, value in rows[0].items():
        nullable_ratio = key in ("total_return", "annual_return", "max_drawdown", "sharpe")
        if nullable_ratio and value == "":
            # Required column, explicitly undefined observation. Missing columns
            # and malformed values must still fail model validation.
            parsed[key] = None
            continue
        if not key or not value:
            continue
        try:
            number = float(value)
            if not math.isfinite(number):
                # Historical reports can encode an overflowing ratio as inf.
                if nullable_ratio:
                    parsed[key] = None
                continue
            if key in ("trade_count", "max_consecutive_loss"):
                if not number.is_integer():
                    continue
                parsed[key] = int(number)
            else:
                parsed[key] = number
        except (ValueError, TypeError, OverflowError):
            continue
    if "final_value" not in parsed:
        return None
    try:
        return BacktestMetrics(**parsed)
    except (ValueError, TypeError):
        return None


def _indices(size: int) -> range | list[int]:
    if size <= EQUITY_CURVE_MAX_POINTS:
        return range(size)
    return [i * (size - 1) // (EQUITY_CURVE_MAX_POINTS - 1) for i in range(EQUITY_CURVE_MAX_POINTS)]


def preview_rows(path: Path) -> list[dict]:
    """Sample the full observation period while keeping memory bounded.

    Args:
        path: Equity CSV of the published run.

    Returns:
        At most the preview limit, preserving both endpoints and missing values.
    """
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return []
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            rows = list(islice(reader, EQUITY_CURVE_MAX_POINTS + 1))
            if len(rows) <= EQUITY_CURVE_MAX_POINTS:
                return rows
            keep = set(_indices(len(rows) + sum(1 for _ in reader)))
            stream.seek(0)
            return [row for i, row in enumerate(csv.DictReader(stream)) if i in keep]
    except (csv.Error, UnicodeError, OSError):
        return []


def equity_curve_from_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Project ``equity.csv`` rows onto chart points.

    Args:
        rows: Rows read from ``equity.csv``.

    Returns:
        One chart point per row, including the benchmark when recorded.
    """
    curve: List[Dict[str, Any]] = []
    for i in _indices(len(rows)):
        row = rows[i]
        point: Dict[str, Any] = {}
        if "timestamp" in row:
            point["time"] = row["timestamp"]
        for field in ("equity", "drawdown", "benchmark_equity"):
            if field in row:
                point[field] = row[field]
        curve.append(point)
    return curve


def _artifact_names(run_dir: Path) -> Set[str]:
    """Return file names directly under ``artifacts/``; empty if unreadable."""
    try:
        with os.scandir(run_dir / "artifacts") as entries:
            return {entry.name for entry in entries if entry.is_file(follow_symlinks=False)}
    except OSError:
        return set()


def is_report_worthy(run_dir: Path, names: Optional[Set[str]] = None) -> bool:
    """Tell whether a run produced anything a run card can show.

    Every chat turn gets a run directory, so most runs are plain replies;
    deciding from file names keeps those to a directory listing.

    Args:
        run_dir: Run directory.
        names: File names under ``artifacts/`` when already listed.

    Returns:
        ``True`` when the run has report artifacts, price data or a non-empty
        run card.
    """
    if names is None:
        names = _artifact_names(run_dir)
    return (
        any(_REPORT_ARTIFACT_RE.search(name) for name in names)
        or "price_series.csv" in names
        or any(name.startswith("ohlcv_") and name.endswith(".csv") for name in names)
        or bool(load_json_file(run_dir / "run_card.json"))
    )


def build_run_preview(run_dir: Path, *, include_curve: bool = True, include_pine: bool = False) -> Dict[str, Any]:
    """Summarize a run for its chat card without loading chart payloads.

    Args:
        run_dir: Existing run directory.
        include_curve: Read the equity series now instead of deferring it.
        include_pine: Report script availability without reading the script.

    Returns:
        ``metrics``, up to ``EQUITY_CURVE_MAX_POINTS`` equity points with
        the same shape as the full run response, and ``report_worthy``.
    """
    names = _artifact_names(run_dir)
    published = published_files(load_json_file(run_dir / "run_card.json"))
    if published is not None:
        names &= published
    metrics = load_backtest_metrics(run_dir) if "metrics.csv" in names else None
    equity_rows = (
        preview_rows(run_dir / "artifacts" / "equity.csv")
        if include_curve and "equity.csv" in names
        else []
    )
    preview = {
        # Through the JSON encoder so a non-finite metric becomes null, as in
        # the run detail response, instead of failing the JSON response.
        "metrics": json.loads(metrics.model_dump_json()) if metrics else None,
        "equity_curve": equity_curve_from_rows(equity_rows),
        "report_worthy": is_report_worthy(run_dir, names),
    }
    if not include_curve:
        preview["curve_deferred"] = "equity.csv" in names
    if include_pine:
        preview["pine_exists"] = "strategy.pine" in names
    return preview
