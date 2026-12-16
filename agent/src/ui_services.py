"""UI-oriented services for run analysis and local process management.

This module centralizes the data shaping needed by the frontend workbench:

- parse run metadata into frontend-friendly context
- reconstruct market data for historical runs when artifacts are incomplete
- compute indicator overlays and trade markers
- read runner logs for the detail page
- (LocalApiManager removed – dead code)
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots

from src.config.accessor import get_env_config

import csv
import json
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_ANALYSIS_PERIODS = [5, 20]


def format_run_date(date_str: Optional[str]) -> Optional[str]:
    """Normalize supported date strings into ``YYYY-MM-DD``.

    Args:
        date_str: Raw date string from request or planner artifacts.

    Returns:
        The normalized date string, or ``None`` when the input is empty.
    """
    if not date_str:
        return None

    value = str(date_str).strip()
    if not value:
        return None
    if "-" in value and len(value) == 10:
        return value
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    # Handle datetime strings like "2022-04-13 16:00:00" → extract date part
    if "-" in value and len(value) > 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    return value


def chart_time(value: Any) -> Optional[str]:
    """Return the chart label for one bar or trade timestamp.

    An intraday label carries its exchange offset and is returned as ISO-8601
    with that offset (``2026-12-10T09:30:00+08:00``) so the client can place
    the instant in the viewer's zone. Anything else is a session date and
    goes through :func:`format_run_date`.

    Args:
        value: Timestamp string or object from an artifact or data frame.

    Returns:
        The label, or ``None`` for an empty value.
    """
    if value is None or value == "":
        return None
    try:
        import pandas as pd

        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return format_run_date(str(value))
    if stamp.tzinfo is not None:
        return stamp.isoformat()
    return format_run_date(str(value))


def load_json_file(path: Path) -> Optional[Dict[str, Any]]:
    """Load a JSON file if it exists.

    Args:
        path: JSON file path.

    Returns:
        The decoded object when the file exists and is valid JSON.
    """
    try:
        if path.exists():
            return json.loads(path.read_bytes())
    except Exception:
        return None
    return None


def load_csv_records(path: Path, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Load CSV rows as dictionaries.

    Args:
        path: CSV file path.
        limit: Stop after this many rows; ``None`` reads the whole file.

    Returns:
        Parsed CSV rows. Missing or unreadable files return an empty list.
    """
    if not path.exists():
        return []

    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return [dict(row) for row in islice(csv.DictReader(handle), limit)]
    except Exception:
        return []


def normalize_codes(raw_codes: Any) -> List[str]:
    """Normalize a run's code selection into a list of symbols.

    Args:
        raw_codes: Input from ``req.json``.

    Returns:
        A list of non-empty symbol strings.
    """
    if isinstance(raw_codes, list):
        return [str(code).strip() for code in raw_codes if str(code).strip()]
    if isinstance(raw_codes, str):
        return [code.strip() for code in raw_codes.split(",") if code.strip()]
    return []


def load_run_context(run_dir: Path, *, card: Optional[Dict[str, Any]] = None, read_json=None) -> Dict[str, Any]:
    """Load normalized request context for a run detail page.

    Executed scope takes precedence over the original request and plan.
    The original context remains available separately for comparison.

    Args:
        run_dir: The run directory under ``runs/``.
        card: Previously read run card, if available.
        read_json: Optional metadata reader; defaults to the compatibility loader.

    Returns:
        A dictionary containing prompt, codes, dates, and the raw context.
    """
    read_json = read_json or load_json_file
    request_data = read_json(run_dir / "req.json") or {}
    context = dict(request_data.get("context") or {})
    prompt = str(request_data.get("prompt") or "").strip()
    if card is None:
        card = read_json(run_dir / "run_card.json")
    executed = card.get("backtest") if isinstance(card, dict) else None
    if not isinstance(executed, dict):
        executed = {}
    codes = normalize_codes(executed.get("codes")) or normalize_codes(context.get("codes"))
    start_date = format_run_date(executed.get("start_date")) or format_run_date(context.get("start_date"))
    end_date = format_run_date(executed.get("end_date")) or format_run_date(context.get("end_date"))

    # Fallback: extract from planner_output.json (session mode stores codes there)
    if not codes or not start_date or not end_date:
        planner = read_json(run_dir / "planner_output.json") or {}
        contract = planner.get("coding_contract") or {}
        req_ctx = (planner.get("requirements") or {}).get("context") or {}

        if not codes:
            raw = contract.get("target_scope") or req_ctx.get("codes") or contract.get("codes")
            codes = normalize_codes(raw) or codes
            if not codes:
                for req in contract.get("data_requirements") or []:
                    scope = req.get("symbol_scope", "")
                    if isinstance(scope, str) and scope.strip():
                        codes.extend(c.strip() for c in scope.split(",") if c.strip())
                codes = list(dict.fromkeys(codes))

        if not start_date:
            start_date = format_run_date(contract.get("start_date") or req_ctx.get("start_date"))
        if not end_date:
            end_date = format_run_date(contract.get("end_date") or req_ctx.get("end_date"))

    return {
        "prompt": prompt,
        "codes": codes,
        "start_date": start_date,
        "end_date": end_date,
        "raw_context": context,
    }


def infer_indicator_periods(run_dir: Path) -> List[int]:
    """Infer moving-average periods from planner or design artifacts.

    Args:
        run_dir: The run directory under ``runs/``.

    Returns:
        Sorted indicator periods. Defaults to ``[5, 20]`` when unspecified.
    """
    periods: set[int] = set()

    planner = load_json_file(run_dir / "planner_output.json") or {}
    contract = planner.get("coding_contract") or {}
    input_logic = contract.get("input_logic") or {}
    parameters = input_logic.get("parameters") or {}
    signal_params = parameters.get("signal_params") or {}

    for key, value in signal_params.items():
        if "ma" in str(key).lower():
            try:
                period = int(value)
            except (TypeError, ValueError):
                continue
            if period > 0:
                periods.add(period)

    design = load_json_file(run_dir / "design_spec.json") or {}
    defaults = design.get("defaults_and_tunables") or {}
    assumptions = defaults.get("parameter_assumptions") or {}
    for key, value in assumptions.items():
        if "ma" in str(key).lower():
            try:
                period = int(value)
            except (TypeError, ValueError):
                continue
            if period > 0:
                periods.add(period)

    if not periods:
        return list(DEFAULT_ANALYSIS_PERIODS)
    return sorted(periods)


def infer_run_stage(run_dir: Path, *, published: set[str] | None = None) -> str:
    """Infer a human-friendly run stage from persisted artifacts.

    Args:
        run_dir: The run directory under ``runs/``.
        published: Names admitted by the manifest, or None for legacy runs.

    Returns:
        A stage token suitable for UI badges.
    """
    state_data = load_json_file(run_dir / "state.json") or {}
    state_status = str(state_data.get("status") or "").lower()
    if state_status == "success":
        return "done"
    if state_status == "failed":
        return "failed"
    if (published is None or "metrics.csv" in published) and (run_dir / "artifacts" / "metrics.csv").is_file():
        return "backtest"
    if (run_dir / "review_report.json").exists():
        return "review"
    if (run_dir / "code" / "signal_engine.py").exists():
        return "coding"
    if (run_dir / "design_spec.json").exists():
        return "design"
    if (run_dir / "planner_output.json").exists():
        return "planning"
    if (run_dir / "req.json").exists():
        return "queued"
    return "unknown"


def collect_run_logs(run_dir: Path, line_limit: int = 200) -> List[Dict[str, Any]]:
    """Read stdout/stderr files into a flat log entry list.

    Args:
        run_dir: The run directory under ``runs/``.
        line_limit: Maximum number of lines to keep per file.

    Returns:
        Tagged log entries ordered by file, then line number.
    """
    entries: List[Dict[str, Any]] = []
    log_files = [
        ("stdout", run_dir / "logs" / "runner_stdout.txt"),
        ("stderr", run_dir / "logs" / "runner_stderr.txt"),
        ("compile", run_dir / "logs" / "compile_error.txt"),
    ]

    for source, path in log_files:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line_limit > 0:
            lines = lines[-line_limit:]
        for index, line in enumerate(lines, start=1):
            entries.append(
                {
                    "source": source,
                    "line_number": index,
                    "message": line,
                }
            )

    return entries


def build_trade_markers(
    trades: List[Dict[str, Any]],
    symbols: Optional[set[str]] = None,
    price_rows: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Normalize trade rows into frontend marker objects.

    A cross-market run records trades on its UTC union clock while each
    symbol's bars keep their exchange offset; a marker takes the label of the
    symbol's bar at the same instant so the chart can place it on that bar.

    Args:
        trades: Trade rows loaded from ``trades.csv``.
        symbols: Optional symbol filter.
        price_rows: Normalized price rows whose labels markers should match.

    Returns:
        Marker dictionaries consumed by the detail chart.
    """
    import pandas as pd

    bar_labels: Dict[tuple, str] = {}
    for bar in price_rows or []:
        label = str(bar.get("time") or "")
        if "T" in label:
            bar_labels[(str(bar.get("code") or ""), pd.Timestamp(label).value)] = label
    markers: List[Dict[str, Any]] = []
    for row in trades:
        code = str(row.get("code") or "")
        if symbols and code not in symbols:
            continue
        side = str(row.get("side") or "").upper()
        timestamp = str(row.get("timestamp") or "")
        label = chart_time(timestamp) or ""
        if "T" in label:
            label = bar_labels.get((code, pd.Timestamp(label).value), label)
        markers.append(
            {
                "time": label,
                "timestamp": timestamp,
                "code": row.get("code"),
                "side": side,
                "price": _safe_float(row.get("price")),
                "qty": _safe_float(row.get("qty")),
                "reason": row.get("reason"),
                "text": f"{side} {row.get('code') or ''}".strip(),
            }
        )
    return markers


def group_price_rows(price_rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Group normalized price rows by symbol.

    Args:
        price_rows: Flat list of normalized price rows.

    Returns:
        A dictionary keyed by symbol.
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in price_rows:
        code = str(row.get("code") or "UNKNOWN")
        grouped.setdefault(code, []).append(row)
    return grouped


def build_indicator_series(
    price_rows: List[Dict[str, Any]],
    periods: Optional[List[int]] = None,
) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """Compute moving-average overlays from normalized price rows.

    Args:
        price_rows: Flat list of normalized OHLC rows.
        periods: Moving-average windows to compute.

    Returns:
        Nested dictionaries grouped by symbol and indicator label.
    """
    grouped = group_price_rows(price_rows)
    indicator_periods = sorted(set(periods or DEFAULT_ANALYSIS_PERIODS))
    output: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    for code, rows in grouped.items():
        ordered_rows = sorted(
            (
                {
                    **row,
                    "time": str(row.get("time") or chart_time(row.get("timestamp")) or ""),
                }
                for row in rows
            ),
            key=lambda item: item["time"],
        )
        closes = [float(row["close"]) for row in ordered_rows]
        code_series: Dict[str, List[Dict[str, Any]]] = {}
        for period in indicator_periods:
            if period <= 0:
                continue
            label = f"ma{period}"
            values: List[Dict[str, Any]] = []
            for index, row in enumerate(ordered_rows):
                if index + 1 < period:
                    current = None
                else:
                    window = closes[index - period + 1 : index + 1]
                    current = round(sum(window) / period, 6)
                values.append({"time": row["time"], "value": current})
            code_series[label] = values
        output[code] = code_series

    return output


def _load_ohlcv_artifacts(run_dir: Path, published: set[str] | None = None) -> List[Dict[str, Any]]:
    """Read individual ohlcv_*.csv files saved by the backtest engine.

    The engine writes ``ohlcv_{code}.csv`` per symbol with columns
    ``trade_date,open,high,low,close,volume``. This function reads
    them all and returns a flat list of normalized rows.

    Args:
        run_dir: The run directory under ``runs/``.

    Returns:
        Normalized OHLC rows, empty list if no files found.
    """
    artifacts = run_dir / "artifacts"
    if not artifacts.is_dir():
        return []
    ohlcv_files = sorted(artifacts.glob("ohlcv_*.csv"))
    if not ohlcv_files:
        return []
    rows: List[Dict[str, Any]] = []
    for f in ohlcv_files:
        if published is not None and f.name not in published:
            continue
        code = f.stem.removeprefix("ohlcv_")
        for r in load_csv_records(f):
            ts = r.get("trade_date") or r.get("timestamp") or r.get("time") or r.get("")
            if not ts:
                continue
            rows.append({
                "time": ts, "timestamp": ts, "code": code,
                "open": r.get("open", 0), "high": r.get("high", 0),
                "low": r.get("low", 0), "close": r.get("close", 0),
                "volume": r.get("volume", 0),
            })
    return _normalize_price_rows(rows)


def load_price_series(run_dir: Path, *, stored_only: bool = False, published: set[str] | None = None) -> List[Dict[str, Any]]:
    """Load chart-ready price rows: price_series.csv > ohlcv_*.csv > API reconstruct.

    Args:
        run_dir: The run directory under ``runs/``.
        stored_only: Do not fetch new data for an immutable report.
        published: File names covered by the run card, when present.

    Returns:
        Normalized OHLC rows sorted by (code, date).
    """
    artifact_path = run_dir / "artifacts" / "price_series.csv"
    if artifact_path.exists() and (published is None or artifact_path.name in published):
        return _normalize_price_rows(load_csv_records(artifact_path))
    rows = _load_ohlcv_artifacts(run_dir, published)
    if rows or stored_only:
        return rows
    return reconstruct_price_series(run_dir)


def load_chart_symbols(run_dir: Path, context: Optional[Dict[str, Any]] = None, *, published: set[str] | None = None) -> List[str]:
    """Load chart symbol names without materializing all chart rows."""
    artifacts = run_dir / "artifacts"
    symbols: set[str] = set()

    price_path = artifacts / "price_series.csv"
    if price_path.exists() and (published is None or price_path.name in published):
        try:
            with price_path.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                for row in reader:
                    code = str(row.get("code") or "").strip()
                    if code:
                        symbols.add(code)
        except OSError:
            symbols.clear()

    if not symbols and artifacts.is_dir():
        symbols.update(
            file_path.stem.removeprefix("ohlcv_")
            for file_path in artifacts.glob("ohlcv_*.csv")
            if (published is None or file_path.name in published) and file_path.stem.removeprefix("ohlcv_")
        )

    if not symbols:
        raw_codes = (context or load_run_context(run_dir)).get("codes") or []
        symbols.update(str(code) for code in raw_codes if code)

    return sorted(symbols)


def reconstruct_price_series(run_dir: Path) -> List[Dict[str, Any]]:
    """Rebuild OHLC rows for a historical run using its generated loader.

    Args:
        run_dir: The run directory under ``runs/``.

    Returns:
        Normalized OHLC rows clipped to the run's visible backtest range.
    """
    context = load_run_context(run_dir)
    codes = context.get("codes") or []
    start_date = context.get("start_date")
    end_date = context.get("end_date")
    if not codes or not start_date or not end_date:
        return []

    signal_path = run_dir / "code" / "signal_engine.py"
    if not signal_path.exists():
        return []

    try:
        from src.providers.settings import _ensure_dotenv

        _ensure_dotenv()
    except Exception:
        pass
    fetch_start_date = _compute_fetch_start_date(run_dir, start_date)

    try:
        config_data = load_json_file(run_dir / "config.json") or {}
        from backtest.runner import fetch_data_map

        fetch_config = dict(config_data)
        fetch_config.update(
            codes=codes,
            start_date=fetch_start_date,
            end_date=end_date,
        )
        data_map = fetch_data_map(fetch_config, roots=FileRoots.from_config(get_env_config().api)).data_map
    except Exception as exc:
        print(f"[WARN] reconstruct_price_series: DataLoader failed ({exc})")
        return []

    if not data_map:
        print("[WARN] reconstruct_price_series: DataLoader returned empty")
        return []

    return _flatten_data_map(data_map, start_date=start_date)


def build_run_analysis(
    run_dir: Path,
    symbols: Optional[List[str]] = None,
    *,
    include_payload: bool = True,
    include_symbol_list: bool = False,
    stored_only: bool = False,
    published: set[str] | None = None,
) -> Dict[str, Any]:
    """Build the analysis payload consumed by the run detail page.

    Args:
        run_dir: The run directory under ``runs/``.
        symbols: Optional chart selection.
        include_payload: Whether to load chart rows.
        include_symbol_list: Whether to include available symbols.
        stored_only: Do not reconstruct pinned results from external data.
        published: Names of the artifacts admitted by the run manifest.

    Returns:
        A serializable dictionary of chart, trade, and log data.
    """
    context = load_run_context(run_dir)
    chart_symbols = load_chart_symbols(run_dir, context, published=published) if include_symbol_list or not include_payload else []

    if not include_payload:
        return {
            "run_stage": infer_run_stage(run_dir, published=published),
            "run_context": context,
            "chart_symbols": chart_symbols,
            "price_series": {},
            "indicator_series": {},
            "trade_markers": [],
            "run_logs": [] if stored_only else collect_run_logs(run_dir),
        }

    price_rows = load_price_series(run_dir, stored_only=stored_only, published=published)
    if include_symbol_list and not chart_symbols:
        chart_symbols = sorted({str(row.get("code") or "") for row in price_rows if row.get("code")})
    selected_symbols = {symbol for symbol in (symbols or []) if symbol}
    if selected_symbols:
        price_rows = [row for row in price_rows if str(row.get("code") or "") in selected_symbols]
    periods = infer_indicator_periods(run_dir)
    trades = (load_csv_records(run_dir / "artifacts" / "trades.csv")
              if published is None or "trades.csv" in published else [])

    return {
        "run_stage": infer_run_stage(run_dir, published=published),
        "run_context": context,
        "chart_symbols": chart_symbols,
        "price_series": group_price_rows(price_rows),
        "indicator_series": build_indicator_series(price_rows, periods) if price_rows else {},
        "trade_markers": build_trade_markers(trades, selected_symbols or None, price_rows),
        "run_logs": [] if stored_only else collect_run_logs(run_dir),
    }


def _safe_float(value: Any) -> Optional[float]:
    """Convert values to floats without raising.

    Args:
        value: Value to convert.

    Returns:
        A float or ``None`` when conversion fails.
    """
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _compute_fetch_start_date(run_dir: Path, start_date: str) -> str:
    """Compute the lookback-aware fetch start date for a run.

    Args:
        run_dir: The run directory under ``runs/``.
        start_date: Visible backtest start date.

    Returns:
        The fetch start date used to rebuild market data.
    """
    planner = load_json_file(run_dir / "planner_output.json") or {}
    lookback = int(((planner.get("coding_contract") or {}).get("data_lookback_days")) or 0)
    if lookback <= 0:
        return start_date

    start_dt = datetime.strptime(start_date, "%Y-%m-%d")
    buffer_days = int(lookback * 1.5) + 10
    return (start_dt - timedelta(days=buffer_days)).strftime("%Y-%m-%d")


def _normalize_price_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalize stored price rows for charting.

    Args:
        rows: Raw rows loaded from CSV or generated data frames.

    Returns:
        Normalized price rows.
    """
    normalized: List[Dict[str, Any]] = []
    for row in rows:
        timestamp = chart_time(row.get("timestamp") or row.get("time"))
        if not timestamp:
            continue
        normalized.append(
            {
                "time": timestamp,
                "timestamp": timestamp,
                "code": str(row.get("code") or "UNKNOWN"),
                "open": float(row.get("open") or 0.0),
                "high": float(row.get("high") or 0.0),
                "low": float(row.get("low") or 0.0),
                "close": float(row.get("close") or 0.0),
                "volume": float(row.get("volume") or 0.0),
            }
        )
    return sorted(normalized, key=lambda item: (item["code"], item["time"]))


def _flatten_data_map(data_map: Dict[str, Any], start_date: str) -> List[Dict[str, Any]]:
    """Convert a fetched ``data_map`` into normalized price rows.

    Args:
        data_map: Symbol-keyed frame dictionary returned by ``DataLoader``.
        start_date: Visible backtest start date.

    Returns:
        Normalized price rows clipped to ``start_date``.
    """
    import pandas as pd

    rows: List[Dict[str, Any]] = []

    for code, frame in data_map.items():
        current = frame.copy()
        if not isinstance(current.index, pd.DatetimeIndex):
            current.index = pd.to_datetime(current.index)
        clip_dt = pd.Timestamp(start_date)
        if current.index.tz is not None and clip_dt.tzinfo is None:
            # A visible start date is the exchange's local day.
            clip_dt = clip_dt.tz_localize(current.index.tz)
        current = current[current.index >= clip_dt]
        current = current.sort_index()
        for timestamp, row in current.iterrows():
            label = chart_time(timestamp) if current.index.tz is not None else pd.Timestamp(timestamp).strftime("%Y-%m-%d")
            rows.append(
                {
                    "time": label,
                    "timestamp": label,
                    "code": code,
                    "open": float(row.get("open") or 0.0),
                    "high": float(row.get("high") or 0.0),
                    "low": float(row.get("low") or 0.0),
                    "close": float(row.get("close") or 0.0),
                    "volume": round(float(row.get("volume") or 0.0), 6),
                }
            )

    return rows
