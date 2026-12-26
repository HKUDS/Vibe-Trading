"""Verify daily changes using only the cited rows of a market table."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

from .close_evidence import close_pairs
from .contracts import EvidenceKind
from .figures import _matches_display, _record_path


_CLOSE_HEADER = re.compile(r"(?:当日)?收盘价?|close|closing price", re.I)
_PREVIOUS_HEADER = re.compile(r"前(?:一)?(?:交易)?日收盘价?|昨收价?|前收盘价?|prev(?:ious)?[. ]+close", re.I)
_MOVE_HEADER = re.compile(r"(?:较前一交易日收盘价|单日|当日|日)?(?:涨跌额|变动额?|涨跌幅|变动幅度)|(?:daily )?(?:change|return)", re.I)


def daily_table(masked, figures, attached, evidence, presented, intervals, daily):
    """Bind a dated table's previous close and changes to its explicit source rows."""
    header, _, rest = masked.partition("\n")
    if not intervals or "|" not in header or not rest:
        return {}
    columns = header.split("|")
    names = [re.sub(r"[(（][A-Za-z%]{1,4}[)）]", "", c).strip(" *") for c in columns]
    current = [i for i, label in enumerate(names) if _CLOSE_HEADER.fullmatch(label)]
    previous = [i for i, label in enumerate(names) if _PREVIOUS_HEADER.fullmatch(label)]
    if len(current) != 1 or len(previous) > 1 or not any(_MOVE_HEADER.fullmatch(n) for n in names):
        return {}
    rows = {}
    for figure in figures:
        start = masked.rfind("\n", 0, figure.start) + 1
        cells = rows.setdefault(start, {})
        col = masked.count("|", start, figure.start)
        cells.setdefault(col, []).append(figure)
    proofs = {}
    for start, cells in rows.items():
        line = masked[start:].split("\n", 1)[0]
        if line.count("|") != len(columns) - 1:
            continue
        dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", line)
        if len(dates) != 1 or any(len(cells.get(i, ())) != 1 for i in (*current, *previous)):
            continue
        now = cells[current[0]][0]
        a = attached.get(now.start)
        if not a or intervals.get(a[1]) != "1D":
            continue
        # An explicitly labelled prior close cannot be matched against the
        # current session by the generic same-row lookup, even at equal prices.
        if previous:
            prior = cells[previous[0]][0]
            proofs[prior.start] = ()
        key = a[1]
        record = evidence.get(key)
        if (not record or record.source != "get_market_data" or record.kind is not EvidenceKind.OBSERVATION
                or not isinstance(record.value, Mapping) or presented is None or () not in presented.get(key, ())):
            continue
        data = record.value
        path = _record_path(data, a[2].strip())
        if len(path) != 3 or path[-1] != "close" or type(path[1]) is not int or path[1] < 1:
            continue
        symbol, index, _ = path
        prior_path = (symbol, index - 1, "close")
        if (not isinstance(data.get(symbol), (list, tuple))
                or any(s[0].upper() != symbol for s in _CANONICAL_SYMBOL_RE.finditer(line))):
            continue
        if previous:
            b = attached.get(prior.start)
            if not b or a[1] != b[1] or _record_path(data, b[2].strip()) != prior_path:
                continue
        bars = data[symbol][index - 1:index + 1]
        pair = close_pairs({key: ("1D", {**data, symbol: bars})}, presented, cutoffs={
            key: min(record.retrieved_at, record.available_at or record.retrieved_at),
        }).get(symbol)
        if not pair or dates[0] != pair.dates[1].isoformat():
            continue
        coverage = data.get("_coverage")
        grid = coverage.get(symbol) if isinstance(coverage, Mapping) else None
        # A missing previous-close column needs the exchange grid itself
        # to prove adjacency. Never infer it from two arbitrary price rows.
        if (not previous or (pair.dates[1] - pair.dates[0]).days != 1) and not (
            isinstance(grid, Mapping) and grid.get("coverage_verified") is True and grid.get("sampled") is False
            and grid.get("expected_rows") == len(data[symbol]) and grid.get("status") == "verified"
        ):
            continue
        if any(ccy.upper() != pair.currency for i in (*current, *previous)
               for ccy in re.findall(r"[(（]([a-zA-Z]{3,4})[)）]", columns[i])):
            proofs[now.start] = ()
            continue
        if (not _matches_display(now, pair.prices[1], pair.currency)
                or previous and not _matches_display(prior, pair.prices[0], pair.currency)):
            continue
        refs = tuple(f'{key}:["{symbol}"][{pos}].close' for pos in (index, index - 1))
        if previous:
            proofs[prior.start] = (refs[1],)
        for i, slot in cells.items():
            if any(ccy.upper() != pair.currency for ccy in re.findall(r"[(（]([a-zA-Z]{3,4})[)）]", columns[i])):
                continue
            if len(slot) != 1 or not _MOVE_HEADER.fullmatch(names[i]) or slot[0].start in attached:
                continue
            claim = slot[0]
            rate = claim.unit in {"%", "％", "pct", "percent", "percentage"}
            if (("%" in columns[i] and not rate)
                    or ("幅" in names[i] or "return" in names[i].lower()) and not rate
                    or ("额" in names[i] or "变动" == names[i][-2:]) and rate):
                continue
            amount, unit = (pair.change, "%") if rate else (pair.prices[1] - pair.prices[0], pair.currency)
            if _matches_display(claim, amount, unit):
                proofs[claim.start] = refs
                if rate and daily is not None:
                    day = dates[0]
                    observed = replace(pair, refs=refs[::-1])
                    if daily.setdefault(day, observed) != observed:
                        daily[day] = None
    return proofs


_DAY = r"\d{4}-\d{2}-\d{2}"
_EQUATION = re.compile(
    rf"[-*]?(?P<day>{_DAY})[:：](?:\\\()?\(#[-−]#\)[/÷]#(?:\\times|×)100=#(?:\\%)?"
    r"(?:\\\))?(?:(?:≈|，(?:显示|四舍五入)为)#)?。?"
)
_COMPARE = re.compile(
    rf"(?P<first>{_DAY})的?(?:单日)?涨(?:跌)?幅为?#，(?P<direction>高于|低于)(?P<second>{_DAY})的?#"
    r"(?:[；，](?:(?P<difference>两日涨幅相差约?)|(?:按未舍入涨跌幅直接相减，)?(?P<day>\d{1,2}月\d{1,2}日)涨幅约?(?P<gap>高|低)约?)#)?。?"
)


def _shape(line, row, offset):
    """Keep operators and grouping while replacing each numeric token once."""
    for f in reversed(row):
        start, end = f.start - offset, f.end - offset
        start += line[start] in "(（"
        end -= line[end - 1] in ")）"
        line = line[:start] + "#" + line[end:]
    return re.sub(r"\s+|\*\*", "", line)


def _same_history(daily, evidence, intervals, presented):
    """Permit redundant reads only if every bar agrees with the cited history."""
    sample = next(iter(daily.values()))
    symbol = sample.symbol
    prices = {d.isoformat(): n for pair in daily.values() for d, n in zip(pair.dates, pair.prices)}
    for key, interval in intervals.items():
        if key == sample.refs[0].split(":")[0]:
            continue
        record = evidence.get(key)
        if (not record or interval != "1D" or record.source != "get_market_data" or () not in presented.get(key, ())
                or not isinstance(record.value, Mapping) or record.kind is not EvidenceKind.OBSERVATION):
            return False
        data = record.value
        if {k for k in data if not k.startswith("_")} != {symbol}:
            return False
        try:
            meta = data["_provenance"][symbol]
            if (meta["source"], meta["adjustment"], meta["quote_currency"]) != (
                sample.source, sample.adjustment, sample.currency,
            ):
                return False
            if not data[symbol] or any(prices.get(bar["trade_date"][:10]) != Decimal(str(bar["close"]))
                                       for bar in data[symbol]):
                return False
        except (KeyError, TypeError, InvalidOperation):
            return False
    return True


def dated_changes(masked, figures, daily, evidence, intervals, presented):
    """Link explicit dated calculations back to an earlier, single-source table."""
    if (not figures or any(pair is None for pair in daily.values())
            or len({(p.symbol, p.refs[0].split(":")[0]) for p in daily.values()}) != 1
            or not _same_history(daily, evidence, intervals, presented)):
        return {}
    proofs = {}
    for match in re.finditer(r"[^。！？\n]+", masked):
        row = [f for f in figures if match.start() <= f.start < match.end()]
        if not row or "#" in match[0] or not re.search(_DAY, match[0]):
            continue
        shape = _shape(match[0], row, match.start())
        equation = _EQUATION.fullmatch(shape)
        if equation and len(row) in (4, 5) and (pair := daily.get(equation["day"])):
            left, right, base, rate, *rounded = row
            if (any(f.unit is not None for f in (left, right, base))
                    or (left.number, right.number, base.number) != (pair.prices[1], pair.prices[0], pair.prices[0])
                    or rate.unit != "%" and not (rate.unit is None and masked.startswith(r"\%", rate.end))):
                continue
            proofs[left.start] = pair.refs[1:]
            proofs[right.start] = proofs[base.start] = pair.refs[:1]
            if _matches_display(replace(rate, unit="%"), pair.change, "%"):
                proofs[rate.start] = pair.refs
                if rounded and rounded[0].unit == "%" and _matches_display(rounded[0], pair.change, "%"):
                    proofs[rounded[0].start] = pair.refs
            continue
        # Leave abbreviated month/day labels intact in a comparison.
        row = [f for f in row if f.unit is not None]
        comp = _COMPARE.fullmatch(_shape(match[0], row, match.start()))
        if not comp or len(row) not in (2, 3):
            continue
        first, second = daily.get(comp["first"]), daily.get(comp["second"])
        if not first or not second or first.change == second.change:
            continue
        gap = first.change - second.change
        if comp["direction"] != ("高于" if gap > 0 else "低于"):
            continue
        if not all(f.unit == "%" and _matches_display(f, p.change, "%") for f, p in zip(row[:2], (first, second))):
            continue
        proofs[row[0].start], proofs[row[1].start] = first.refs, second.refs
        day = first.dates[1]
        direction_matches = comp["day"] == f"{day.month}月{day.day}日" and comp["gap"] == comp["direction"][0]
        if (len(row) == 3 and (comp["difference"] or direction_matches) and row[2].unit == "个百分点"
                and _matches_display(row[2], abs(gap), "个百分点")):
            proofs[row[2].start] = tuple(dict.fromkeys(first.refs + second.refs))
    return proofs
