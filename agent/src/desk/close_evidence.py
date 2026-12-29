"""Bind a two-session comparison to the original daily observations."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException, localcontext
from itertools import combinations

from .figures import _REPORT_NUMBER, _figure, _matches_display, _unit


_METRIC_LINK = re.compile(r"\]\(#([A-Za-z0-9_.-]+)\)")
_METRIC_TAG = re.compile(
    r"(?:\*{1,3}|_{1,3})?[ \t]*\[#?([A-Za-z0-9_.-]+)\]\(#([A-Za-z0-9_.-]+)\)"
)


_DATE_RANGE = re.compile(
    r"(?<![\d-])(\d{4}-\d{2}-\d{2})[ \t]*(?:through|to|至|到|–|→|~)[ \t]*(\d{4}-\d{2}-\d{2})(?![\d-])",
    re.I,
)


def comparison_window(request: str) -> tuple[date, date] | None:
    """Read a single explicit ISO session range from the task, never the answer.

    Args:
        request: Original research scope, including any requested comparison.

    Returns:
        Ordered dates, or no selection for missing or competing ranges.
    """
    ranges = set(_DATE_RANGE.findall(request))
    if len(ranges) != 1:
        return None
    try:
        first, last = map(date.fromisoformat, ranges.pop())
    except ValueError:
        return None
    return (first, last) if first < last else None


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
    session: str = ""

    @property
    def change(self) -> Decimal:
        """Return the signed change in percent from the first observation."""
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, sum(len(x.as_tuple().digits) for x in self.prices) + 16)
            return (self.prices[1] - self.prices[0]) * 100 / self.prices[0]


def _daily_page(data, paging):
    if paging is None:
        return True
    if not isinstance(paging, Mapping) or type(paging.get("offset")) is not int or paging["offset"] != 0:
        return False
    if paging.get("complete") is True:
        return paging.get("next_offset") is None
    # A history page may follow two consecutive sessions ending on the
    # requested day. Validate the whole page envelope before using that pair.
    query = data.get("_query")
    if paging.get("complete") is not False or not isinstance(query, Mapping) or query.get("interval") != "1D":
        return False
    symbols = query.get("symbols")
    if not isinstance(symbols, (tuple, list)) or not symbols or not all(isinstance(x, str) for x in symbols):
        return False
    if len(set(symbols)) != len(symbols) or set(symbols) != {k for k in data if not k.startswith("_")}:
        return False
    if not all(isinstance(data[x], (tuple, list)) and len(data[x]) == 2 for x in symbols):
        return False
    returned, total, following = (paging.get(k) for k in ("returned", "total", "next_offset"))
    return (all(type(n) is int for n in (returned, total, following))
            and returned == following == 2 * len(symbols) < total and isinstance(data.get("_coverage"), Mapping))


def _sessions(rows, source, cutoff, meta):
    labels = tuple(row["trade_date"] for row in rows)
    if all(isinstance(label, str) and len(label) == 10 for label in labels):
        return tuple(map(date.fromisoformat, labels)), ""
    # MarketDataTool serializes daily indices as timestamps. Only recognize
    # the conventions of the readers we can identify, never strip an offset.
    # Yahoo daily midnight stamps are exchange-date labels only when the
    # gateway explicitly declares that basis. Keep the closed-bar cutoff.
    if source == "yahoo" and meta.get("timestamp_basis") != "session_date":
        return None
    if not cutoff or cutoff.tzinfo is None or source not in {"sina", "okx", "yahoo"}:
        return None
    suffix = "T16:00:00" if source == "okx" else "T00:00:00"
    if not all(isinstance(s, str) and len(s) == 19 and s.endswith(suffix) for s in labels):
        return None
    first, last = (datetime.fromisoformat(s).replace(tzinfo=timezone.utc) for s in labels)
    if last + timedelta(days=1) > cutoff:
        return None
    if source == "okx":
        # The loader stores UTC instants without tzinfo. The session label
        # is the exchange day at the opening instant, not a UTC calendar bar.
        zone = timezone(timedelta(hours=8))
        return (first.astimezone(zone).date(), last.astimezone(zone).date()), "UTC+08:00"
    return (first.date(), last.date()), "exchange date"


def close_pairs(inputs, presented, *, cutoffs=None, window=None) -> dict[str, ClosePair]:
    """Resolve complete daily pairs without guessing dates or mixing sources.

    Args:
        inputs: Market observations with intervals recorded by EvidenceCapture.
        presented: Paths delivered to agents in their current contexts.
        window: Explicit session pair from the request, if unambiguous.
        cutoffs: Availability limits for timestamped market responses by ID.

    Returns:
        Unambiguous pairs keyed by instrument. An incomplete history can only
        support the last pair when both adjacent calendar days are present.
    """
    pairs = {}
    conflicts = set()
    endpoints = {}
    for key, (interval, data) in inputs.items():
        if interval != "1D" or () not in presented.get(key, ()):
            continue
        paging = data.get("_paging")
        if not _daily_page(data, paging):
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
            # The gateway's detected_source is the first route attempted.
            # Only the provider that delivered these bars defines their dates.
            source = meta.get("source") or meta.get("detected_source")
            if source == "okx" and re.fullmatch(r"[A-Z0-9]+-USDT", symbol):
                if currency not in (None, "USDT") or meta.get("currency_conversion", "none") != "none":
                    continue
                if currency is None and meta.get("source") == source and meta.get("currency_conversion") == "none":
                    currency = "USDT"
            adjustment = meta.get("adjustment")
            if not all(isinstance(s, str) and re.fullmatch(r"[\w.-]+", s) for s in (currency, source, adjustment)):
                continue
            try:
                sessions = _sessions(rows, source, (cutoffs or {}).get(key), meta)
                if not sessions:
                    continue
                (first, second), session = sessions
                if paging is not None and not paging["complete"]:
                    coverage = data["_coverage"][symbol]
                    if (not isinstance(coverage, Mapping) or (second - first).days != 1
                            or second.isoformat() != coverage["end_date"]
                            or first < date.fromisoformat(coverage["start_date"])):
                        continue
                previous, current = (Decimal(str(r["close"])) for r in rows)
                if first >= second or any(not p.is_finite() or p <= 0 or abs(p.adjusted()) > 30
                                          for p in (previous, current)):
                    continue
            except (KeyError, TypeError, ValueError, OverflowError, DecimalException):
                continue
            pair = ClosePair(symbol, (first, second), (previous, current), currency, source, adjustment,
                             (f'{key}:["{symbol}"][0].close', f'{key}:["{symbol}"][1].close'), session)
            if window is not None:
                # Check overlapping dates even on a neighbouring page. Never
                # splice rows across calls or choose a price by majority vote.
                for day, price in zip(pair.dates, pair.prices, strict=True):
                    if day in window:
                        value = price, currency, source, adjustment, session
                        if endpoints.setdefault((symbol, day), value) != value:
                            conflicts.add(symbol)
                if pair.dates != window:
                    continue
            old = pairs.setdefault(symbol, pair)
            if (old.dates, old.prices, old.currency, old.source, old.adjustment, old.session) != (
                pair.dates, pair.prices, pair.currency, pair.source, pair.adjustment, pair.session
            ):
                conflicts.add(symbol)
    return {symbol: pair for symbol, pair in pairs.items() if symbol not in conflicts}


def _comparable(left: ClosePair, right: ClosePair) -> bool:
    return (left.symbol != right.symbol and left.dates == right.dates and left.currency == right.currency
            and left.adjustment == right.adjustment and left.session == right.session)


def _observed(expression, name, pairs):
    for symbol, pair in pairs.items():
        for index, field in enumerate(("prior_close", "close")):
            path = f"{symbol}.{field}"
            if expression in (path, f"value of {path}", f"{symbol} {field}"):
                if "." in name and name != path:
                    return None
                return pair, index
    return None


def _requested_figures(request, pairs):
    # Treat user text only as an operand specification. Neither the number
    # nor any free-form explanation in a template can establish a result.
    if not pairs:
        return
    entries = {}
    for block in _REGISTER.findall(request):
        for line in block.splitlines():
            cells = [cell.strip() for cell in line.split("|")]
            if len(cells) != 4 or not re.fullmatch(r"[A-Za-z0-9_.-]+", cells[3]):
                continue
            amount, role, expression, name = cells
            duplicate = name in entries
            entries[name] = None
            if duplicate:
                continue
            if role == "observed" and (source := _observed(expression, name, pairs)):
                pair, index = source
                if _unit(amount.split()[-1] if amount else None) == _unit(pair.currency):
                    entries[name] = f"{pair.prices[index]} {pair.currency} | observed | {expression} | {name}"
            elif role == "derived":
                unit = "%" if amount.endswith("%") else "pp" if amount.endswith("pp") else None
                if derived := _derive(expression, unit, pairs):
                    entries[name] = f"{derived[0]:+.4f}{unit} | derived | {expression} | {name}"
    yield from filter(None, entries.values())


_REGISTER = re.compile(r"^```figures\n(.*?)^```[ \t]*$", re.M | re.S)
_RATE = re.compile(r"([+−-]?\d{1,32}\.\d{4})(%|pp)")


def render_requested_rates(report: str, request: str, pairs: dict[str, ClosePair]) -> str:
    """Render requested formula slots from delivered prices before verification.

    Args:
        report: Redacted draft, with a single figures register.
        request: User-specified register and named operands.
        pairs: Unambiguous prices for the assigned dates.

    Returns:
        Report with explicit placeholders filled and last-place rounding
        normalized. Other claims, signs and unsupported expressions stay intact.
    """
    blocks = list(_REGISTER.finditer(report))
    if len(blocks) != 1 or not pairs:
        return report
    block = blocks[0]
    lines = block[1].splitlines(keepends=True)
    names = Counter(line.rsplit("|", 1)[-1].strip() for line in lines)
    # A value in the request is never an operand. Only a formula slot is writable.
    slots = [
        tuple(part.strip() for part in row.split("|"))
        for text in _REGISTER.findall(request) for row in text.splitlines()
        if row.lstrip().startswith(("NUMBER%", "NUMBERpp"))
    ]
    requested = Counter(slot[3] for slot in slots if len(slot) == 4)
    slots = set(slots)
    changes = {}
    for i, line in enumerate(lines):
        cells = [part.strip() for part in line.split("|")]
        if len(cells) != 4 or cells[1] != "derived":
            continue
        amount, role, expression, name = cells
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or names[name] != 1 or requested[name] != 1:
            continue
        unit = "%" if amount.endswith("%") else "pp"
        slot = "NUMBER" + unit
        if (slot, role, expression, name) not in slots:
            continue
        result = _derive(expression, unit, pairs)
        if not result:
            continue
        value = result[0]
        rounded = f"{value:.4f}"
        if amount != slot:
            match = _RATE.fullmatch(amount)
            if not match:
                continue
            old = Decimal(match[1].replace("−", "-"))
            if old.is_signed() != value.is_signed() or abs(old - Decimal(rounded)) != Decimal("0.0001"):
                continue
        rendered = ("+" if amount.startswith("+") else "") + rounded + unit
        lines[i] = line.replace(amount, rendered, 1)
        changes[name] = amount, rendered
    if not changes:
        return report
    # Update only explicit links carrying the original display and exact ID.
    # Bare values, even if numerically identical, can refer to another asset.
    def update_links(text):
        for name, (before, after) in changes.items():
            for key in (name, f"frozen-{name}"):
                if key != name and key in names:
                    continue
                text = text.replace(f"[{before}](#{key})", f"[{after}](#{key})")
        return text

    return update_links(report[:block.start(1)]) + "".join(lines) + update_links(report[block.end(1):])


def comparison_note(pairs: dict[str, ClosePair], limit: int, *, request: str = "") -> str:
    """Build a bounded source index for a writer, keeping each pair intact.

    Args:
        pairs: Observed price pairs.
        limit: Character allowance for this handoff.
        request: Original comparison order and optional figure specifications.

    Returns:
        Dated operands and computed changes, or no note when no pair fits.
    """
    lines = []
    included = []
    remaining = limit
    order = {}
    for token in re.findall(r"[A-Z0-9^][A-Z0-9.^_-]*", request.upper()):
        token = token.rstrip(".")
        if token in pairs:
            order.setdefault(token, len(order))
    for pair in sorted(pairs.values(), key=lambda p: order.get(p.symbol, len(order))):
        bars = " → ".join(f"{day} {price} {pair.currency} {{{ref}}}" for day, price, ref in
                           zip(pair.dates, pair.prices, pair.refs, strict=True))
        basis = f", {pair.session}" if pair.session else ""
        line = f"{pair.symbol} ({pair.source}, {pair.adjustment}{basis}): {bars}. Change {pair.change:+.4f}%."
        if len(line) <= remaining:
            lines.append(line)
            included.append(pair)
            remaining -= len(line) + 1
    visible = {pair.symbol: pair for pair in included}
    if len(included) > 1 and all(_comparable(included[0], pair) for pair in included[1:]):
        ranked = sorted(included, key=lambda pair: pair.change, reverse=True)
        ranking = "Signed returns for the displayed window: " + ranked[0].symbol
        for left, right in zip(ranked, ranked[1:]):
            ranking += (" = " if left.change == right.change else " > ") + right.symbol
        if len(ranking) <= remaining:
            lines.append(ranking)
            remaining -= len(ranking) + 1
    # Keep a requested register together. A truncated table can look complete.
    figures = "\n".join(_requested_figures(request, visible))
    if figures and len(figures) <= remaining:
        lines.append(figures)
        remaining -= len(figures) + 1
    # Only show differences for displayed, compatible pairs. Subtract before
    # rounding so the writer need not reconstruct the spread from rounded rates.
    for left, right in combinations(included, 2):
        if not _comparable(left, right):
            continue
        line = f"{left.symbol} minus {right.symbol}: {left.change - right.change:+.4f}pp."
        if len(line) > remaining:
            break
        lines.append(line)
        remaining -= len(line) + 1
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
    return _declaration(block[figure.end:].split("\n", 1)[0], figure, pairs)


def _declaration(suffix, figure, pairs):
    cells = [s.strip() for s in suffix.split("|")]
    if len(cells) != 4 or cells[0] or not cells[3]:
        return ()
    _, role, expression, name = cells
    if role == "observed":
        if source := _observed(expression, name, pairs):
            pair, index = source
            if figure.unit == _unit(pair.currency) and figure.number == pair.prices[index]:
                return (pair.refs[index],)
        return ()
    if role != "derived":
        return ()
    result = _derive(expression, figure.unit, pairs)
    if not result or not _matches_display(figure, result[0], figure.unit):
        return ()
    return result[1]


def _derive(expression, unit, pairs):
    operation, _, arguments = expression.partition(" of ")
    names = [x.strip() for x in arguments.split(",")]
    selected = []
    for i in range(0, len(names), 2):
        symbol = names[i].removesuffix(".close")
        if symbol not in pairs or names[i:i+2] != [f"{symbol}.close", f"{symbol}.prior_close"]:
            return None
        selected.append(pairs[symbol])
    if operation == "return" and len(selected) == 1 and unit == "%":
        expected = selected[0].change
    elif operation == "relative_return" and len(selected) == 2 and unit == "pp":
        left, right = selected
        if not _comparable(left, right):
            return None
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 40)
            expected = left.change - right.change
    else:
        return None
    return expected, tuple(ref for pair in selected for ref in reversed(pair.refs))


def close_register(blocks, pairs):
    """Resolve unique declaration IDs for explicit in-text metric links.

    Args:
        blocks: Original report blocks in order.
        pairs: Independently verified daily observations.

    Returns:
        Metric ID to declared measurement and ordered field references.
    """
    register = {}
    if not pairs:
        return register
    for block in blocks:
        if not block.startswith("```figures\n") or not block.endswith("```") or "{" in block:
            continue
        for row in block.splitlines()[1:-1]:
            name = row.rsplit("|", 1)[-1].strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                continue
            duplicate = name in register
            register[name] = None
            if duplicate or not (match := _REPORT_NUMBER.match(row.lstrip())):
                continue
            try:
                figure = _figure(match)
                proof = _declaration(row.lstrip()[figure.end:], figure, pairs)
            except DecimalException:
                continue
            if proof:
                register[name] = (figure, proof)
    return register


def linked_close(block, figure, register):
    """Verify an explicit Markdown metric reference without matching by magnitude alone.

    Args:
        block: Prose containing the measurement.
        figure: Measurement parsed from that prose.
        register: Unique verified declarations for the report.

    Returns:
        Original fields for an exact signed value and unit. None means no
        metric link. An empty tuple is an explicit but invalid claim.
    """
    if not register:
        return None
    if figure.start and block[figure.start - 1] == "[":
        link = _METRIC_LINK.match(block, figure.end)
    else:
        # A separate Markdown label and its target must name the same
        # declaration. Do not search the surrounding sentence for matches.
        link = _METRIC_TAG.match(block, figure.end)
        if link and link[1] != link[2]:
            return ()
    if not link:
        return None
    name = link[1]
    # Frozen reports namespace links while retaining the unprefixed register.
    # An explicit or duplicate declaration always takes precedence.
    if name not in register:
        name = name.removeprefix("frozen-")
    if not (entry := register.get(name)):
        return ()
    other, refs = entry
    if (figure.number, figure.unit, figure.tolerance) != (other.number, other.unit, other.tolerance):
        return ()
    return refs
