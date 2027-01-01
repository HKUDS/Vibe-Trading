"""Reconcile explicitly labelled close comparisons against this turn's receipts."""

from __future__ import annotations

from datetime import date
import json
import math
import re

from src.product.tool_results import _is_tool_success

# Typed columns, never infer a metric from surrounding prose or a percentage.
_HEADERS = {
    ("symbol", "close change", "max close drawdown"): False,
    ("symbol", "period return", "max drawdown"): False,
    ("标的", "区间涨跌", "最大收盘回撤"): True,
    ("标的", "区间收益", "回撤"): True,
    ("标的", "区间收益", "最大回撤"): True,
}


def _observations(messages, requested):
    for message in messages:
        if message.get("role") != "tool" or message.get("name") != "get_market_data":
            continue
        raw = message.get("content")
        if not isinstance(raw, str) or len(raw) > 512_000 or not _is_tool_success(raw):
            continue
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("error") or payload.get("_unresolved"):
            continue
        for symbol, item in payload.get("_summary", {}).items():
            if symbol not in requested or not re.fullmatch(r"[A-Z0-9^][A-Z0-9./^-]{0,31}", symbol):
                continue
            if not isinstance(item, dict) or item.get("sampled") is not False or item.get("interval", "1D") != "1D":
                continue
            source = item.get("provenance", {}).get("source")
            if not isinstance(source, str) or not re.fullmatch("[a-z0-9_]{1,32}", source):
                continue
            period = item.get("analysis_period")
            if not period and "_request_window" not in payload and isinstance(payload.get(symbol), list):
                from src.data_gateway.bar_summary import _analysis_period

                result = _analysis_period(payload[symbol], {
                    "analysis_start": item["first_time"][:10], "analysis_end": item["last_time"][:10],
                })
                period = result[0] if result else None
            if not period:
                continue
            start, end = (date.fromisoformat(period[k]) for k in ("first_date", "last_date"))
            change = period["first_to_last_close_change_pct"]
            drawdown = period["max_close_drawdown_magnitude_pct"]
            if start >= end or not all(type(v) in (float, int) and math.isfinite(v) for v in (change, drawdown)):
                continue
            if change < -100 or not 0 <= drawdown <= 100:
                continue
            yield symbol, (start, end, change, drawdown, source, item.get("coverage", {}).get("coverage_verified") is True)


def _comparison_rows(text):
    header = None
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if fenced or not line.startswith("|") or not line.endswith("|"):
            header = None
            continue
        cells = tuple(cell.strip().strip("*") for cell in line[1:-1].split("|"))
        signature = tuple(cell.lower() for cell in cells)
        if signature in _HEADERS:
            header = signature
        elif header and len(cells) == 3 and all(re.fullmatch(r"[+−-]?\d{1,8}(?:\.\d{1,6})?%", v) for v in cells[1:]):
            yield _HEADERS[header], cells


def _differs(cell, value, *, magnitude=False):
    written = float(cell[:-1].replace("−", "-"))
    precision = len(cell[:-1].partition(".")[2])
    return abs((abs(written) if magnitude else written) - value) > .5 * 10 ** -precision + 1e-10


def reconcile_comparison(text, messages):
    """Append scoped discrepancies while retaining the draft and every caveat.

    Args:
        text: Final model output.
        messages: Current turn's model-visible additions, excluding session history.

    Returns:
        Original text, plus bounded close-based evidence when rows disagree.
    """
    if not text or "|" not in text or "%" not in text or len(text) > 100_000:
        return text
    rows = list(_comparison_rows(text))
    if not rows:
        return text
    try:
        facts = {symbol: set() for _, (symbol, _, _) in rows}
        for symbol, observation in _observations(messages, facts):
            facts[symbol].add(observation)
        notes = []
        for zh, (symbol, ret, dd) in rows:
            choices = facts[symbol]
            if not choices:
                continue
            if len(choices) != 1:
                notes.append(symbol + (" · 多组行情记录，无法唯一核对。" if zh else " · Multiple observations. Check the period and source."))
                continue
            start, end, change, drawdown, source, verified = next(iter(choices))
            if not (_differs(ret, change) or _differs(dd, drawdown, magnitude=True)):
                continue
            label = "收盘价复算 · 涨跌 / 最大回撤幅度" if zh else "Close check · change / max drawdown magnitude"
            caveat = "" if verified else (" · 交易日覆盖未核实" if zh else " · session coverage unverified")
            notes.append(f"{label} · {symbol} · {start} → {end} · {change:+.4f}% / {drawdown:.4f}% · {source}{caveat}")
        if notes:
            return text + "\n\n" + "\n\n".join("> " + note for note in list(dict.fromkeys(notes))[:8])
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        # Unreadable or incomplete receipts cannot justify a correction.
        pass
    return text
