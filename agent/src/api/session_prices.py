"""Display-only projection of historical prices already observed by a chat turn."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from typing import Any

from src.session.input_rules import SAFE_ID_RE

_MAX_BYTES = 512 * 1024
_MAX_BARS = 512
_MAX_SERIES = 4


def _read_price_result(run: Path, digest: str):
    """Read only a content-addressed result under a trusted run directory.

    Args:
        run: Directory supplied by the owning runtime, never by a tool.
        digest: Expected SHA-256 of the original receipt.

    Returns:
        The decoded result or None for a mismatched file.
    """
    if run.is_symlink():
        return None
    path = run.resolve(strict=True) / "tool-results" / digest / "result.json"
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > _MAX_BYTES:
        return None
    with path.open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
        return None
    return json.loads(data)


@lru_cache(maxsize=64)
def _session_dates(market, first, last):
    # Only immutable exchange dates survive a request. Never retain calendars,
    # minute grids, tool payloads or prices. The calendar package is process-static.
    from src.data_gateway.calendars import schedule

    # Display-only. Do not change the data gateway's coverage policy.
    if market == "XSHG":
        from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

        return tuple(XSHGExchangeCalendar(start=first, end=last).sessions.strftime("%Y-%m-%d"))
    prepared = schedule(market, first, last)
    if prepared is None:
        return ()
    return tuple(prepared[2].index.strftime("%Y-%m-%d"))


def _unchecked_daily_export(payload, symbol, rows):
    # CSV exports can include explicit observed bounds but no calendar check.
    # Only this exact receipt shape may fall back to local session matching.
    coverage = payload["_coverage"][symbol]
    summary = payload["_summary"][symbol]
    return (
        summary.get("interval") == "1D"
        and summary.get("coverage") == coverage
        and coverage.get("status") == "unverified"
        and coverage.get("sampled") is False
        and "coverage_verified" not in coverage
        and "expected_rows" not in coverage
        and coverage.get("observed_start") == rows[0]["trade_date"]
        and coverage.get("observed_end") == rows[-1]["trade_date"]
        and coverage.get("requested_start") == rows[0]["trade_date"][:10]
        and coverage.get("requested_end") == rows[-1]["trade_date"][:10]
    )


def _daily_grid(payload, symbol, rows):
    # Current gateway reads can carry only a summary. Verify every session
    # between the observed endpoints, never assume the requested bounds.
    if "_coverage" in payload and "timestamp_basis" in payload["_provenance"][symbol]:
        coverage = payload["_coverage"][symbol]
        return (coverage.get("coverage_verified") is True and coverage.get("sampled") is False
                and coverage.get("expected_rows") == len(rows)
                and coverage.get("sessions", len(rows)) == len(rows)
                and coverage.get("status", "verified") == "verified"
                and coverage.get("timestamp_basis", "session_date") == "session_date"
                and coverage.get("observed_start", rows[0]["trade_date"]) == rows[0]["trade_date"]
                and coverage.get("observed_end", rows[-1]["trade_date"]) == rows[-1]["trade_date"])
    summary = payload["_summary"][symbol]
    if "_coverage" in payload:
        if not _unchecked_daily_export(payload, symbol, rows):
            return False
    elif summary.get("coverage") != {"coverage_verified": False, "reason": "calendar_not_checked_on_this_path"}:
        return False
    if (summary.get("sampled") is not False or summary.get("source_rows") != len(rows)
            or summary.get("returned_rows") != len(rows)
            or summary.get("first_time") != rows[0]["trade_date"]
            or summary.get("last_time") != rows[-1]["trade_date"]):
        return False
    first = date.fromisoformat(rows[0]["trade_date"][:10])
    last = date.fromisoformat(rows[-1]["trade_date"][:10])
    if not 0 < (last - first).days <= _MAX_BARS * 2:
        return False
    from backtest.engines._market_hooks import _detect_market

    market = "XSHG" if re.fullmatch(r"\d{6}\.SH", symbol) else _detect_market(symbol)
    expected = _session_dates(market, first.isoformat(), last.isoformat())
    return tuple(row["trade_date"][:10] for row in rows) == expected


def _series(payload, symbol, stamp):
    rows = payload.get(symbol)
    if not isinstance(rows, list) or not 2 <= len(rows) <= _MAX_BARS:
        return None
    # Legacy daily receipts can omit the clock. Only reconstruct them from
    # midnight trade dates matching every exchange session, never a row count.
    if payload.get("_summary", {}).get(symbol, {}).get("interval", "1D") != "1D":
        return None
    if "timestamp_basis" not in stamp:
        summary = payload["_summary"][symbol]
        if ("sequence" in summary
                or summary.get("provenance") != stamp
                or not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}T00:00:00", row["trade_date"]) for row in rows)):
            return None
    elif stamp["timestamp_basis"] != "session_date":
        return None
    if not _daily_grid(payload, symbol, rows):
        return None
    window = payload.get("_request_window", {})
    if "_request_window" in payload:
        for key in ("analysis_start", "analysis_end"):
            if date.fromisoformat(window[key]).isoformat() != window[key]:
                return None
    start, end = window.get("analysis_start", ""), window.get("analysis_end", "9999-12-31")
    bars = []
    previous = ""
    for row in rows:
        when = row["trade_date"].removesuffix("T00:00:00")
        if date.fromisoformat(when).isoformat() != when or when <= previous:
            return None
        previous = when
        if not start <= when <= end:
            continue
        o, h, low, c = (row[key] for key in ("open", "high", "low", "close"))
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (o, h, low, c)):
            return None
        if not low <= min(o, c) <= max(o, c) <= h:
            return None
        volume = row.get("volume")
        bars.append({
            "time": when, "open": o, "high": h, "low": low, "close": c,
            "volume": volume if type(volume) in (int, float) and math.isfinite(volume) and volume >= 0 else None,
        })
    if len(bars) < 2:
        return None
    currency = stamp.get("quote_currency")
    return {
        "symbol": symbol, "source": stamp["source"],
        "bars": bars, "dates": [bar["time"] for bar in bars],
        "start": bars[0]["time"], "end": bars[-1]["time"], "closes": [bar["close"] for bar in bars],
        "currency": currency if isinstance(currency, str) and re.fullmatch("[A-Za-z]{3,5}", currency) else None,
    }


def _result(service, session_id, item):
    receipt = json.loads(item["content"])
    if not isinstance(receipt, dict):
        return None
    if "_delivery" not in receipt:
        return receipt
    # Never open a path from tool output. Derive it from the owning attempt
    # and the content address, and only accept the original redacted bytes.
    ref = receipt.get("_result_file")
    digest = ref.get("sha256") if isinstance(ref, dict) else None
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        return None
    turn_id = item["turn_id"]
    if not SAFE_ID_RE.fullmatch(turn_id):
        return None
    attempt = service.store.get_attempt(session_id, turn_id)
    if not attempt or attempt.session_id != session_id or attempt.attempt_id != turn_id:
        return None
    root = Path(service.runs_dir).resolve(strict=True)
    directory = attempt.run_dir
    if not directory:
        # Large tool results precede the durable run_dir write at turn end.
        # Trust only this session's registered runtime for this exact recorder.
        if getattr(attempt, "status", None) != "running":
            return None
        runtime = getattr(service, "_active_loops", {}).get(session_id)
        recorder = getattr(getattr(runtime, "_conversation", None), "thread", None)
        if getattr(recorder, "turn_id", None) != turn_id:
            return None
        directory = getattr(getattr(runtime, "memory", None), "run_dir", None)
        if not directory:
            return None
    run = Path(directory)
    if run.is_symlink() or run.resolve(strict=True).parent != root:
        return None
    return _read_price_result(run, digest)


def observed_prices(service: Any, session_id: str, item: dict) -> list[dict]:
    """Select verified session bars for the UI without touching the agent transcript.

    Args:
        service: Session service owning the run directory.
        session_id: Validated session identifier.
        item: A redacted thread display item.

    Returns:
        Bounded price series, or none for malformed, unavailable or sampled observations.
    """
    if item.get("type") != "tool_result" or item.get("name") != "get_market_data" or item.get("status") != "ok":
        return []
    try:
        payload = _result(service, session_id, item)
        if not isinstance(payload, dict) or payload.get("error") or payload.get("status") == "error" or payload.get("_unresolved"):
            return []
        stamps = payload["_provenance"]
        if not isinstance(stamps, dict) or not 1 <= len(stamps) <= _MAX_SERIES:
            return []
        result = []
        for symbol, stamp in stamps.items():
            if not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9&./=^_-]{0,31}", symbol):
                return []
            if not re.fullmatch("[a-z0-9_]{1,32}", stamp["source"]):
                return []
            series = _series(payload, symbol, stamp)
            if not series:
                return []
            result.append(series)
        return result
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RuntimeError):
        # An archived run can be missing. Keep the original reply readable.
        return []
