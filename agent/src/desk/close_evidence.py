"""Bind a two-session comparison to the original daily observations."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException

from .figures import _matches_display, _unit


@dataclass(frozen=True)
class ClosePair:
    """Two observed closes with an ordered pair of source paths."""

    symbol: str
    dates: tuple[date, date]
    prices: tuple[Decimal, Decimal]
    currency: str
    source: str
    adjustment: str
    refs: tuple[str, str]

    @property
    def change(self) -> Decimal:
        """Return the signed change in percent from the first observation."""
        return (self.prices[1] / self.prices[0] - 1) * 100


def close_pairs(inputs, presented) -> dict[str, ClosePair]:
    """Resolve complete daily pairs without guessing dates or mixing sources.

    Args:
        inputs: Market observations with intervals recorded by EvidenceCapture.
        presented: Paths delivered to agents in their current contexts.

    Returns:
        Unambiguous pairs keyed by instrument. A partial page cannot establish
        which bar preceded the last one.
    """
    pairs = {}
    conflicts = set()
    for key, (interval, data) in inputs.items():
        if interval != "1D" or () not in presented.get(key, ()):
            continue
        paging = data.get("_paging")
        if paging is not None and (not isinstance(paging, Mapping) or paging.get("complete") is not True
                                   or paging.get("offset", 0) != 0 or paging.get("next_offset") is not None):
            continue
        provenance = data.get("_provenance")
        if not isinstance(provenance, Mapping):
            continue
        for symbol, rows in data.items():
            if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^_-]*", symbol) or not isinstance(rows, (list, tuple)):
                continue
            meta = provenance.get(symbol)
            if len(rows) != 2 or not isinstance(meta, Mapping):
                continue
            currency = meta.get("quote_currency")
            source = meta.get("detected_source") or meta.get("source")
            adjustment = meta.get("adjustment")
            if not all(isinstance(s, str) and re.fullmatch(r"[\w.-]+", s) for s in (currency, source, adjustment)):
                continue
            try:
                first, second = (date.fromisoformat(r["trade_date"]) for r in rows)
                previous, current = (Decimal(str(r["close"])) for r in rows)
                if first >= second or any(not p.is_finite() or p <= 0 or abs(p.adjusted()) > 30
                                          for p in (previous, current)):
                    continue
            except (KeyError, TypeError, ValueError, DecimalException):
                continue
            pair = ClosePair(symbol, (first, second), (previous, current), currency, source, adjustment,
                             (f'{key}:["{symbol}"][0].close', f'{key}:["{symbol}"][1].close'))
            old = pairs.setdefault(symbol, pair)
            if (old.dates, old.prices, old.currency, old.source, old.adjustment) != (
                pair.dates, pair.prices, pair.currency, pair.source, pair.adjustment
            ):
                conflicts.add(symbol)
    return {symbol: pair for symbol, pair in pairs.items() if symbol not in conflicts}


def comparison_note(pairs: dict[str, ClosePair], limit: int) -> str:
    """Build a bounded source index for a writer, keeping each pair intact.

    Args:
        pairs: Observed price pairs.
        limit: Character allowance for this handoff.

    Returns:
        Dated operands and computed changes, or no note when no pair fits.
    """
    lines = []
    for pair in pairs.values():
        bars = " → ".join(f"{day} {price} {pair.currency} {{{ref}}}" for day, price, ref in
                           zip(pair.dates, pair.prices, pair.refs, strict=True))
        line = f"{pair.symbol} ({pair.source}, {pair.adjustment}): {bars}. Change {pair.change:+.4f}%."
        if len(line) + sum(len(s) + 1 for s in lines) <= limit:
            lines.append(line)
    return "\n".join(lines)


def declared_close(block, figure, pairs) -> tuple[str, ...]:
    """Check a figure register entry against prices and exact arithmetic.

    Args:
        block: An entire fenced figures block.
        figure: Parsed measurement at the start of a declaration.
        pairs: Complete, delivered observations.

    Returns:
        Supporting fields in formula order, or no references on any mismatch.
    """
    if not pairs or not block.startswith("```figures\n") or not block.endswith("```"):
        return ()
    start = block.rfind("\n", 0, figure.start) + 1
    if block[start:figure.start].strip():
        return ()
    cells = [s.strip() for s in block[figure.end:].split("\n", 1)[0].split("|")]
    if len(cells) != 4 or cells[0] or not cells[3]:
        return ()
    _, role, expression, name = cells
    if role == "observed":
        for symbol, pair in pairs.items():
            for index, field in enumerate(("prior_close", "close")):
                path = f"{symbol}.{field}"
                if expression not in (path, f"value of {path}", f"{symbol} {field}"):
                    continue
                if "." in name and name != path:
                    return ()
                if figure.unit == _unit(pair.currency) and figure.number == pair.prices[index]:
                    return (pair.refs[index],)
        return ()
    if role != "derived":
        return ()
    operation, _, arguments = expression.partition(" of ")
    names = [x.strip() for x in arguments.split(",")]
    selected = []
    for i in range(0, len(names), 2):
        symbol = names[i].removesuffix(".close")
        if symbol not in pairs or names[i:i+2] != [f"{symbol}.close", f"{symbol}.prior_close"]:
            return ()
        selected.append(pairs[symbol])
    if operation == "return" and len(selected) == 1 and figure.unit == "%":
        expected = selected[0].change
    elif operation == "relative_return" and len(selected) == 2 and figure.unit == "pp":
        left, right = selected
        if left.symbol == right.symbol or left.dates != right.dates or left.currency != right.currency:
            return ()
        expected = left.change - right.change
    else:
        return ()
    if not _matches_display(figure, expected, figure.unit):
        return ()
    return tuple(ref for pair in selected for ref in reversed(pair.refs))
