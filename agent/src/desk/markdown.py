"""Parse Desk Markdown and bind its numeric claims to presented evidence."""

from __future__ import annotations

import json
from html import escape
import re
from collections.abc import Iterator, Mapping, Sequence
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, DecimalException

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

from .close_evidence import close_pairs, close_register, declared_close, linked_close
from .daily_verification import daily_table, dated_changes
from .compute import _RATE_METRICS, _backtest_figures
from .contracts import EvidenceKind, EvidenceRecord
from .figures import (
    _MISSING, _PRICE_FIELDS, _RATE_SCALES, _YEAR, _Figure, _displayed_figures, _evidence_figure,
    _exact_path, _market_price_units, _matches_display, _paragraph_figure_matches, _record_path, _unit,
    _value_at, _visible_field, _window,
)

_CITATION_IDS = r"E[0-9]+(?:,\s*E[0-9]+)*"
_CITATION = re.compile(rf"\[({_CITATION_IDS})\]|\{{({_CITATION_IDS})\}}")
_FIELD_ATTACHMENT = re.compile(
    r"(?:\*{1,3}|_{1,3})?(?:[ \t]+(?:open|close|high|low))?"
    r"(?:[ \t]+(?:on|at|as of)[ \t]+(?:\d{4}-\d{2}-\d{2}|the same date))?[ \t]*",
    re.I,
)
_RANGE_SEPARATOR = re.compile(r"[ \t]*(?:[–—~]|\bvs\.?|versus)[ \t]*", re.I)
_FIELD_PAIR_SEPARATOR = re.compile(r"[ \t]*[–—~/][ \t]*")
_PROPOSED_ROLE = re.compile(r"\{figure:role=proposed\}")
_FIELD = re.compile(r"\{(E[0-9]+):([^{}\r\n]+)\}")
_POINTER_REF = re.compile(r"\[(E[0-9]+:/[^\[\]{}\r\n]+)\](?!\()")
_CODE_REF = re.compile(r"(?<!`)`(\{E[0-9]+:[^{}`\r\n]+\})`(?!`)")
_FIELD_GROUP = re.compile(r"\{E[0-9]+:[^{}\r\n]+\}")
_FIELD_GROUP_SEPARATOR = re.compile(r";[ \t]+(?=E[0-9]+:)")
_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$")
_GAP_HEADINGS = {"evidence gaps", "data gaps", "证据缺口", "数据缺口", "未完成项"}
_NO_GAPS = {"none", "no gaps", "n/a", "无", "无缺口"}
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")
_COUNT = re.compile(
    r"\b(?:count of|number of|total of)\s*(?:\w+\s+){0,3}$"
    r"|^[\s*-]+(?:items?|rows?|observations?|filings?|articles?|records?|entries)\b"
    r"|^\s*(?:条|项|份|行|个)(?!件)",
    re.I,
)
_COUNT_TOTAL = re.compile(r"\b(?:total|all)\b|总计|全部|共计", re.I)
_LIST_START = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)、])[ \t]+")
_TABLE_ROW = re.compile(r"^ {0,3}(?:\||[^|\n]+\|)")
_SENTENCE_END = re.compile(r"[。！？]|[.!?](?=[ \t\n]|$)")
_BACKTEST_UNITS = dict.fromkeys(_RATE_METRICS, "ratio")


@dataclass(frozen=True, slots=True)
class FigureCheck:
    """One displayed number and its verification result.

    Attributes:
        display: Original number and measurement unit.
        reference: Short evidence ID and matching field, or None if unverified.
        removed: Whether an unsupported backtest figure was removed.
        role: Verification outcome or proposed designation.
        operands: Verified evidence fields that support a derivation.
        start: Offset in the source Markdown block.
    """

    display: str
    reference: str | None = None
    removed: bool = False
    role: str = "unverified"
    operands: tuple[str, ...] = ()
    start: int = 0


@dataclass(frozen=True, slots=True)
class _Occurrence:
    start: int
    end: int
    evidence_id: str
    kind: str
    field: str | None = None


@dataclass(frozen=True, slots=True)
class MarkdownParagraph:
    """Verified prose with references and a separate result for every figure.

    Attributes:
        text: Markdown with available citations and supported figures.
        citations: Short IDs available for this paragraph's footnotes.
        figures: Verification results in display order.
        unavailable_citations: Short IDs that were not available in this turn.
        citation_fields: Verified short IDs and their canonical field paths.
        occurrences: Verified figures and citations in the displayed text.
    """

    text: str
    citations: tuple[str, ...]
    figures: tuple[FigureCheck, ...]
    unavailable_citations: tuple[str, ...]
    citation_fields: tuple[tuple[str, str], ...] = ()
    occurrences: tuple[_Occurrence, ...] = ()

    @property
    def unverified(self) -> bool:
        """Return whether the paragraph needs a visible verification annotation.

        Returns:
            True if a reference is unavailable or any figure failed verification.
        """
        return bool(self.unavailable_citations or any(check.role == "unverified" for check in self.figures))


@dataclass(frozen=True, slots=True)
class MarkdownOutput:
    """Report paragraphs and their verification results.

    Attributes:
        paragraphs: Verified report paragraphs in source order.
        has_gaps: Whether the report explicitly records an evidence gap.
    """

    paragraphs: tuple[MarkdownParagraph, ...]
    has_gaps: bool

    @property
    def unverified_count(self) -> int:
        """Return the count of unsupported figures and unavailable citations."""
        return sum(
            len(part.unavailable_citations) + sum(figure.role == "unverified" for figure in part.figures)
            for part in self.paragraphs
        )


    @property
    def proposed_count(self) -> int:
        """Return the number of displayed proposals."""
        return sum(
            figure.role == "proposed" for part in self.paragraphs for figure in part.figures
        )

    @property
    def derived_count(self) -> int:
        """Return the number of displayed figures verified by arithmetic."""
        return sum(figure.role == "derived-verified" for part in self.paragraphs for figure in part.figures)


def _blocks(text: str) -> Iterator[str]:
    """Group Markdown lines without letting an open fence swallow the report."""
    lines = text.splitlines()
    block = []
    fence_end = -1
    next_nonempty = {}
    following = ""
    for index in reversed(range(len(lines))):
        if lines[index].strip():
            following = lines[index]
        elif following:
            next_nonempty[index] = following
    for index, line in enumerate(lines):
        if index <= fence_end:
            block.append(line)
            continue
        if _HEADING.fullmatch(line):
            if block:
                yield "\n".join(block)
                block = []
            yield line
        elif not line.strip():
            if block and _reference_only(next_nonempty.get(index, "")):
                block.append(line)
                continue
            if block:
                yield "\n".join(block)
                block = []
        else:
            block.append(line)
            if marker := _FENCE.fullmatch(line):
                fence_end = next((
                    row for row in range(index + 1, len(lines))
                    if (closing := _FENCE.fullmatch(lines[row]))
                    and closing[1].startswith(marker[1]) and not closing[2].strip()
                ), -1)
    if block:
        yield "\n".join(block)


def _reference_only(text: str) -> bool:
    text = _expand_fields(text)
    return not _mask_references(text).strip() and bool(_CITATION.search(text) or _FIELD.search(text))


def _units(markdown: str, masked: str) -> list[tuple[int, int]]:
    """Return locally citable spans for prose sentences and table rows."""
    spans = []
    start = 0
    for line in markdown.splitlines(keepends=True):
        end = start + len(line)
        if spans and (not line.strip() or _reference_only(line)):
            spans[-1] = spans[-1][0], end
        elif _TABLE_ROW.match(line):
            spans.append((start, end))
        else:
            cursor = start
            content = _LIST_START.match(line)
            scan_start = start + content.end() if content else start
            for match in _SENTENCE_END.finditer(masked, scan_start, end):
                stop = match.end()
                while stop < end and markdown[stop].isspace():
                    stop += 1
                spans.append((cursor, stop))
                cursor = stop
            if cursor < end:
                spans.append((cursor, end))
        start = end
    return spans


def _paths(value: object, path: tuple[str | int, ...] = ()) -> Iterator[tuple[tuple[str | int, ...], object]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _visible_field(key, root=not path) and key not in {"paging", "pagination", "provenance"}:
                yield from _paths(item, (*path, key))
    elif isinstance(value, (tuple, list)):
        yield path, value
        for index, item in enumerate(value):
            yield from _paths(item, (*path, index))
    else:
        yield path, value


def _show_path(path: tuple[str | int, ...]) -> str:
    pieces = []
    for key in path:
        if isinstance(key, str) and re.fullmatch(r"[\w-]+", key):
            pieces.append(("." if pieces else "") + key)
        else:
            pieces.append("[" + json.dumps(key, ensure_ascii=False) + "]")
    return "".join(pieces) or "value"


def _record_value(record: EvidenceRecord) -> Mapping | tuple:
    if isinstance(record.value, Mapping):
        if "_summary" in record.value and not (
            record.kind is EvidenceKind.OBSERVATION and record.source == "get_market_data"
        ):
            return {key: item for key, item in record.value.items() if key != "_summary"}
        return record.value
    if isinstance(record.value, tuple):
        return record.value
    return {record.field or "value": record.value}


def _eligible(record: EvidenceRecord) -> bool:
    return record.kind is EvidenceKind.OBSERVATION or (
        record.kind is EvidenceKind.COMPUTATION and record.execution_receipt is not None
    )


def _delivered(short_id: str, path: tuple, presented) -> bool:
    return presented is None or any(
        path[:len(prefix)] == prefix for prefix in presented.get(short_id, ())
    )


def _bindings(text, figure, candidates, marker, *, metric, is_backtest, presented, row_fields):
    before, after = _window(text, figure)
    count = bool(_COUNT.search(before) or _COUNT.search(after))
    claims_total = count and bool(_COUNT_TOTAL.search(before + after))
    for short_id, record in candidates.items():
        if not _eligible(record):
            continue
        if is_backtest and (
            record.source != "backtest" or metric is None or record.kind is not EvidenceKind.COMPUTATION
        ):
            continue
        root = _record_value(record)
        if marker:
            if short_id != marker[0]:
                continue
            path_text = marker[1].strip()
            path = _record_path(root, path_text)
            if not path:
                continue
            if isinstance(root, tuple) and path == ("value",):
                path = ()
            raw = _value_at(root, path)
            paths = ((path, raw),)
        elif short_id in row_fields:
            paths = ((_record_path(root, field), None) for field in row_fields[short_id])
        else:
            paths = _paths(root)
        for path, raw in paths:
            if is_backtest and path != (metric,):
                continue
            if not _delivered(short_id, path, presented):
                continue
            if _paragraph_figure_matches(
                text, figure, record, root, path, count=count or (marker is not None and isinstance(raw, (list, tuple))),
                claims_total=claims_total, field_units=_BACKTEST_UNITS if record.source == "backtest" else None,
            ):
                field = _show_path(path)
                is_count = isinstance(raw, (list, tuple))
                observed = _bound_value(record, root, path) if path and not is_count else None
                reference = f"{short_id}:{'len(' + field + ')' if is_count else field}"
                operand = replace(figure, number=observed.number, unit=_unit(observed.unit)) if observed else None
                yield reference, operand


def _bound_value(record, root, path):
    return _evidence_figure(
        root, record.unit or record.currency, path,
        price_units=_market_price_units() if record.source == "get_market_data" else None,
        field_units=_BACKTEST_UNITS if record.source == "backtest" else None,
    )


def _citation_ids(match: re.Match[str]) -> list[str]:
    return re.split(r",\s*", match[1] or match[2])


def _expand_fields(markdown: str) -> str:
    # Accept the data reader's pointer syntax. Keep source offsets stable
    # for figure locations and replay mutations, even inside inline code.
    markdown = _POINTER_REF.sub(r"{\1}", markdown)
    markdown = _CODE_REF.sub(r" \1 ", markdown)
    # Adjacent explicit field citations sometimes share one brace pair.
    # Preserve source offsets used by the report and the replay harness.
    return _FIELD_GROUP.sub(
        lambda group: _FIELD_GROUP_SEPARATOR.sub(
            lambda separator: "}" + " " * (len(separator[0]) - 2) + "{", group[0],
        ),
        markdown,
    )


def _mask_references(markdown: str) -> str:
    markdown = _expand_fields(markdown)
    for pattern in (_FIELD, _CITATION, _PROPOSED_ROLE):
        markdown = pattern.sub(lambda match: " " * len(match[0]), markdown)
    return markdown


def _price_ranges(evidence):
    prices = {}
    for record in evidence.values():
        if record.source != "get_market_data" or record.kind is not EvidenceKind.OBSERVATION:
            continue
        root = _record_value(record)
        for path, _ in _paths(root):
            if path and path[-1] in _PRICE_FIELDS:
                price = _evidence_figure(root, None, path, subject=record.subject or None)
                if price and price.subject and price.number > 0:
                    prices.setdefault(price.subject, []).append(price.number)
    return {key: (min(values), max(values)) for key, values in prices.items()}


def _measurement(text, figure, ranges, candidates):
    raw = text[figure.start:figure.end]
    if figure.unit is not None or "." in raw or "," in raw:
        return True
    line_start = text.rfind("\n", 0, figure.start) + 1
    line_end = text.find("\n", figure.end)
    line_end = len(text) if line_end < 0 else line_end
    line = text[line_start:line_end]
    if line.lstrip().startswith("|"):
        cell_start = text.rfind("|", line_start, figure.start)
        cell_end = text.find("|", figure.end, line_end)
        cell_end = line_end if cell_end < 0 else cell_end
        if cell_start >= 0 and not (
            text[cell_start + 1:figure.start].strip(" *`_") or text[figure.end:cell_end].strip(" *`_")
        ):
            return not _YEAR.fullmatch(raw)
    clause, _ = _window(text, figure)
    symbols = _CANONICAL_SYMBOL_RE.findall(clause)
    subjects = set(symbols[-1:]) or {record.subject for record in candidates.values() if record.subject}
    if len(subjects) != 1:
        return False
    low, high = ranges.get(next(iter(subjects)), (0, 0))
    return low >= 1000 and low * Decimal("0.5") <= abs(figure.number) <= high * 2


def _attached_fields(markdown, figures, fields):
    group_starts = {
        mark.start() for mark, following in zip(fields, fields[1:])
        if re.fullmatch(r"[ \t]*", markdown[mark.end():following.start()])
    }
    attached = {
        figure.start: marker
        for figure in figures
        if (marker := next((field for field in fields if field.start() >= figure.end
                            and field.start() not in group_starts and _FIELD_ATTACHMENT.fullmatch(markdown[figure.end:field.start()])), None))
    }
    paired = set()
    for left, right in zip(figures, figures[1:]):
        if left.start in attached or not _RANGE_SEPARATOR.fullmatch(markdown[left.end:right.start]):
            continue
        first = attached.get(right.start)
        if first is None:
            continue
        second = next((field for field in fields if field.start() > first.end()
                       and _FIELD_PAIR_SEPARATOR.fullmatch(markdown[first.end():field.start()])), None)
        if second is not None:
            attached[left.start], attached[right.start] = first, second
            paired.add((first.end(), second.start()))
    return attached, paired


def _same_dimension(left: _Figure, right: _Figure) -> bool:
    return left.unit == right.unit or left.unit in _RATE_SCALES and right.unit in _RATE_SCALES


def _arithmetic(claim: _Figure, left: _Figure, right: _Figure, operation: str) -> _Figure | None:
    value, first, second = (item.number.scaleb(_RATE_SCALES.get(item.unit, 0)) for item in (claim, left, right))
    tolerance = claim.tolerance.scaleb(_RATE_SCALES.get(claim.unit, 0))
    compatible = _same_dimension(left, right)
    first_scalar = left.unit is None or left.unit in _RATE_SCALES
    second_scalar = right.unit is None or right.unit in _RATE_SCALES
    target_unit = left.unit
    if operation in {"difference", "sum", "gap"}:
        if not compatible:
            return None
        result = first + second if operation == "sum" else first - second
        if operation == "gap":
            result = abs(result)
    elif operation == "product":
        if not (first_scalar or second_scalar):
            return None
        target_unit = right.unit if first_scalar else left.unit
        if first_scalar and second_scalar:
            target_unit = "ratio"
        result = first * second
    else:
        if not second or not (compatible or second_scalar):
            return None
        target_unit = "ratio" if compatible or first_scalar else left.unit
        result = first / second
        if operation == "change":
            if not compatible or claim.unit not in _RATE_SCALES:
                return None
            result -= 1
    if claim.unit is not None and claim.unit != target_unit and not (
        claim.unit in _RATE_SCALES and target_unit in _RATE_SCALES
    ):
        return None
    if result.is_signed() == value.is_signed() and abs(result - value) <= tolerance:
        unit = claim.unit or target_unit
        return replace(claim, number=result.scaleb(-_RATE_SCALES.get(unit, 0)), unit=unit)
    return None


_EXPRESSION_OPERATORS = {
    "+": "sum", "-": "difference", "−": "difference", "/": "ratio", "÷": "ratio",
    "×": "product", "*": "product",
}
_RESULT_SEPARATOR = re.compile(r"[ \t*]*[=(:][ \t*]*")
_CHANGE_SUFFIX = re.compile(r"[^\S\n]*[) ]*[-−][^\S\n]*1[^\S\n]*\)?[^\S\n]*=[^\S\n]*")
_MOVE_SEPARATOR = re.compile(
    r"(?:[ \t*]*[→]|[ \t*]*(?:on[ \t]+\d{4}-\d{2}-\d{2}[ \t]+)?(?:to|至|到))[ \t*]*", re.I,
)
_MOVE_FROM = re.compile(r"[ \t)*]*(?:\bfrom[ \t*]+|从[ \t*]*)", re.I)
_MOVE_RESULT = re.compile(
    r"[ \t*]*(?:over (?:the|this) (?:window|period)[ \t*]*)?(?:[=:,(（]|\bby\b)?[ \t*]*",
    re.I,
)
_COMPARED_BASE = re.compile(
    r"[ \t*]*(?:on[ \t]+\d{4}-\d{2}-\d{2}[ \t]+)?(?:against|vs\.?|versus)[ \t*]*", re.I,
)
_COMPARED_RESULT = re.compile(r"[ \t*]*[(（]?[ \t*]*")
_GAP_LEAD = re.compile(r"[ \t*]*[—–:,][ \t*]*(?:an?[ \t]+)?", re.I)
_GAP_LABEL = re.compile(r"[ \t*]*(?:\([+−-]?\d+(?:\.\d+)?\s*%\)\s*)?difference\b", re.I)
_REPEATED_RESULT = re.compile(r"[ \t*]*[;；][ \t*]*")
_NEXT_OPERATOR = re.compile(r"[ \t*]*[/÷×+−-][ \t*]*\(?[+−-]?(?:\d|\.)")
_BASE_SEPARATOR = re.compile(r"[^\S\n]*\)[^\S\n]*[/÷][^\S\n]*")


def _formula_result(text, claim, left, right, following):
    if left.start <= claim.start < right.end:
        return None
    # Emphasis surrounding adjacent operands is not multiplication.
    separator = text[left.end:right.start].strip()
    if "**" in separator:
        separator = separator.replace("**", "").strip()
    operation = _EXPRESSION_OPERATORS.get(separator)
    if operation is None:
        return None
    if right.end < claim.start:
        tail = text[right.end:claim.start]
        if operation == "ratio" and _CHANGE_SUFFIX.fullmatch(tail.replace("**", "")):
            return _arithmetic(claim, left, right, "change")
        if operation == "difference" and following is not None and following.end < claim.start:
            if (_BASE_SEPARATOR.fullmatch(text[right.end:following.start])
                    and _RESULT_SEPARATOR.fullmatch(text[following.end:claim.start])):
                if following.number == right.number and _same_dimension(following, right):
                    return _arithmetic(claim, left, right, "change")
        if _RESULT_SEPARATOR.fullmatch(tail):
            return _arithmetic(claim, left, right, operation)
    elif _RESULT_SEPARATOR.fullmatch(text[claim.end:left.start]):
        return _arithmetic(claim, left, right, operation)
    return None


def _derivation(text, claim, operands):
    # Ordered, independently verified operands in this block bound each
    # expression. No search against unrelated combinations from the ledger.
    for index, ((left, first), (right, second)) in enumerate(zip(operands, operands[1:])):
        following = operands[index + 2][0] if index + 2 < len(operands) else None
        if result := _formula_result(text, claim, left, right, following):
            return result, tuple(dict.fromkeys((*first, *second)))
        separator = text[left.end:right.start]
        if claim.end <= left.start and _COMPARED_RESULT.fullmatch(text[claim.end:left.start]):
            if _COMPARED_BASE.fullmatch(separator):
                if result := _arithmetic(claim, left, right, "change"):
                    return result, tuple(dict.fromkeys((*first, *second)))
        if right.end <= claim.start and _GAP_LEAD.fullmatch(text[right.end:claim.start]):
            if _GAP_LABEL.match(text, claim.end):
                if result := _arithmetic(claim, left, right, "gap"):
                    return result, tuple(dict.fromkeys((*first, *second)))
        if _MOVE_SEPARATOR.fullmatch(separator) and (
            "→" in separator or re.search(r"(?:\bfrom[ \t*]+|从[ \t*]*)$", text[:left.start], re.I)
        ):
            after_move = right.end <= claim.start and _MOVE_RESULT.fullmatch(text[right.end:claim.start])
            before_move = claim.end <= left.start and _MOVE_FROM.fullmatch(text[claim.end:left.start])
            if after_move or before_move:
                if result := _arithmetic(claim, right, left, "change"):
                    return result, tuple(dict.fromkeys((*second, *first)))
    return None


def _market_source_path(record, field, presented):
    """Allow source attribution only, never a numeric operand or a private file path."""
    if record.source != "get_market_data" or record.kind is not EvidenceKind.OBSERVATION:
        return ()
    parts = field[1:].split("/") if field.startswith("/") else _exact_path(field)
    if (len(parts) == 2 and parts[0] == "_request_window" and parts[1] in {
        "analysis_start", "analysis_end", "acquisition_start", "acquisition_end", "warmup_start_date",
    }):
        window = record.value.get("_request_window") if isinstance(record.value, Mapping) else None
        if (isinstance(window, Mapping) and window.get(parts[1])
                and _delivered(record.evidence_id, tuple(parts), presented)):
            return tuple(parts)
        return ()
    if (len(parts) == 3 and parts[0] in {"_coverage", "_provenance"}
            and all(isinstance(part, str) for part in parts) and isinstance(record.value, Mapping)
            and ".".join(parts[1:]) in record.value and parts[1] not in record.value):
        parts = (parts[0], ".".join(parts[1:]))
    if len(parts) > 3 and parts[0] in {"_coverage", "_provenance"} and all(isinstance(s, str) for s in parts):
        parts = (parts[0], ".".join(parts[1:-1]), parts[-1])
    if not all(isinstance(part, str) and part for part in parts):
        return ()
    if len(parts) not in (2, 3) or parts[0] not in {"_coverage", "_provenance"}:
        return ()
    if not isinstance(record.value, Mapping) or not isinstance(record.value.get(parts[1]), (list, tuple)):
        return ()
    value = record.value
    for index, key in enumerate(parts):
        if not isinstance(value, Mapping) or key not in value or (index and key.startswith("_")):
            return ()
        value = value[key]
    path = tuple(parts)
    return path if _delivered(record.evidence_id, path, presented) else ()


def _calculation_pair(previous, pairs):
    """Accept a colon-introduced calculation only after two verified close citations."""
    if not previous or previous.unverified or not previous.text.endswith((":", "：")):
        return None
    fields = [item.reference for item in previous.figures]
    if len(fields) != 2:
        return None
    return next((pair for pair in pairs.values() if set(pair.refs) == set(fields)), None)


def _repeated_operands(text, figures, pair):
    """Identify exact repeated operands in a labelled subtraction or return equation."""
    if len(figures) < 3 or pair is None:
        return {}
    left, right, result = figures[:3]
    label = text[:left.start].strip(" -*：:\t").replace("**", "").strip()
    if not re.fullmatch(r"涨跌额|涨跌幅|变动额|价格变动额|change|return|price change", label, re.I):
        return {}
    if (left.number, right.number) != pair.prices[::-1]:
        return {}
    if any(f.unit not in (None, _unit(pair.currency)) for f in (left, right)):
        return {}
    op = text[left.end:right.start].strip()
    if op in {"/", "÷"} and len(figures) == 4:
        result = figures[-1]  # The literal one in “current / prior - 1”.
    tail = text[right.end:result.start].replace("**", "")
    if not (op in {"-", "−"} and _RESULT_SEPARATOR.fullmatch(tail)
            or op in {"/", "÷"} and _CHANGE_SUFFIX.fullmatch(tail)):
        return {}
    return {left.start: pair.refs[1], right.start: pair.refs[0]}


def _return_equations(masked, spans, figures, attached, evidence, presented):
    """Recheck (A - B) / B × 100 following an explicitly cited subtraction.

    Only the preceding expression in this block can supply the two prices.
    Require their exact source precision and an identical denominator.
    """
    rows = [[] for _ in spans]
    starts = [start for start, _ in spans]
    for f in figures:
        rows[bisect_right(starts, f.start) - 1].append(f)
    proofs = {}
    for i, row in enumerate(rows):
        if len(row) not in (5, 6) or not i or any(f.start in attached for f in row):
            continue
        left, right, base, _, rate, *rounded = row
        start, end = spans[i]
        if (masked[start:left.start].strip(" -*\t") or masked[row[-1].end:end].strip(" *。\n")
                or masked[left.start] not in "(（" or masked[right.end - 1] not in ")）"
                or masked[left.end:right.start].strip() not in {"-", "−"}
                or masked[right.end:base.start].strip() not in {"/", "÷"}
                or not re.fullmatch(r"\s*[×*]\s*100\s*=\s*", masked[base.end:rate.start])
                or rate.unit != "%" or base.number != right.number or base.unit != right.unit):
            continue
        source = i - 1
        if not rows[source] and re.fullmatch(r"[ *-]*(?:涨跌幅|涨幅|return)[：: ]*\s*", masked[slice(*spans[source])], re.I):
            source -= 1
        if source < 0 or len(rows[source]) < 3:
            continue
        a, b, result = rows[source][:3]
        if (not a.unit or a.unit != b.unit
                or masked[a.end:b.start].replace("**", "").strip() not in {"-", "−"}
                or not _RESULT_SEPARATOR.fullmatch(masked[b.end:result.start])):
            continue
        first, second = attached.get(a.start), attached.get(b.start)
        if not first or not second or first[1] != second[1]:
            continue
        key = first[1]
        record = evidence.get(key)
        if not record or record.source != "get_market_data" or record.kind is not EvidenceKind.OBSERVATION:
            continue
        paths = [_record_path(record.value, m[2].strip()) for m in (first, second)]
        if (any(len(path) != 3 or path[-1] != "close" or not _delivered(key, path, presented) for path in paths)
                or paths[0][0] != paths[1][0] or paths[0] == paths[1]):
            continue
        values = [_bound_value(record, record.value, path) for path in paths]
        if any(v is None or v.number <= 0 or v.number != orig.number or v.number != copy.number
               or copy.unit not in (None, _unit(v.unit)) for v, orig, copy in zip(values, (a, b), (left, right), strict=True)):
            continue
        # The first expression must also pass the normal date, symbol and currency checks.
        offset, stop = spans[source]
        if any(not _paragraph_figure_matches(
            masked[offset:stop], replace(f, start=f.start - offset, end=f.end - offset), record, record.value, path,
            count=False, claims_total=False, field_units=None,
        ) for f, path in zip((a, b), paths, strict=True)):
            continue
        try:
            if not _arithmetic(result, a, b, "difference"):
                continue
            change = _arithmetic(rate, left, right, "change")
        except DecimalException:
            continue
        refs = tuple(f"{key}:{_show_path(path)}" for path in paths)
        proofs.update({left.start: refs[:1], right.start: refs[1:], base.start: refs[1:]})
        if change:
            proofs[rate.start] = refs
            if (rounded and rounded[0].unit == "%" and _matches_display(rounded[0], change.number, "%")
                    and re.fullmatch(r"[ *]*(?:≈|，表内列示为|，四舍五入为)[ *]*", masked[rate.end:rounded[0].start])):
                proofs[rounded[0].start] = refs
    return proofs


def _paragraph(
    markdown: str, evidence: Mapping[str, EvidenceRecord], *,
    backtest, presented, price_ranges, pairs=None, register=None, decision: bool = False, market_intervals=None, previous=None, daily=None,
) -> MarkdownParagraph:
    markdown = _expand_fields(markdown)
    inline = tuple(_FIELD.finditer(markdown))
    citations = tuple(_CITATION.finditer(markdown))
    ids = tuple(dict.fromkeys(key for marker in citations for key in _citation_ids(marker)))
    visible = {key: evidence[key] for key in ids if key in evidence}
    missing = set(ids) - visible.keys()
    masked = _mask_references(markdown)
    declarations = tuple(_PROPOSED_ROLE.finditer(markdown))
    edits = {(match.start(), match.end()): "" for match in (*inline, *declarations)}
    fields = []
    operands = {}
    pending = []
    figures = []
    used_fields = set()
    detected = tuple(_displayed_figures(masked))
    attached, paired = _attached_fields(markdown, detected, inline)
    local_proofs = {} if register or backtest else daily_table(
        masked, detected, attached, evidence, presented, market_intervals, daily,
    )
    if daily and not (inline or citations or declarations or register or backtest or "|" in masked):
        local_proofs.update(dated_changes(masked, detected, daily, evidence, market_intervals, presented))
    attached_positions = {ref.start() for ref in attached.values()}
    declared, _ = _attached_fields(markdown, detected, declarations)
    edits.update({(start, end): " " for start, end in paired})
    spans = _units(markdown, masked)
    if not (register or backtest or declarations) and inline and "100" in masked and "|" not in masked:
        local_proofs.update(_return_equations(masked, spans, detected, attached, evidence, presented))
    starts = [start for start, _ in spans]
    refs = sorted((*citations, *inline), key=lambda match: match.start())
    refs_by_unit = [[] for _ in spans]
    for ref in refs:
        refs_by_unit[bisect_right(starts, ref.start()) - 1].append(ref)
    links_by_ref = {}
    figure_links = []
    units_with_figures = set()
    verified_ids = {}
    scopes = []
    for local_refs in refs_by_unit:
        cited_ids = []
        row_fields = {}
        for ref in local_refs:
            if ref.re is _CITATION:
                cited_ids.extend(_citation_ids(ref))
            elif ref.start() not in attached_positions:
                row_fields.setdefault(ref[1], []).append(ref[2].strip())
        scopes.append((cited_ids, {key: paths for key, paths in row_fields.items() if key not in cited_ids}))

    def record_figure(figure, unit_index, references, marker=None):
        for reference in references:
            key, field = reference.split(":", 1)
            fields.append((key, field))
            figure_links.append(_Occurrence(figure.start, figure.end, key, "figure", field))
            if marker is not None:
                links_by_ref.setdefault(marker.start(), set()).add(key)
                continue
            nearby = [ref for ref in refs_by_unit[unit_index] if ref.re is _CITATION and key in _citation_ids(ref)]
            if nearby:
                ref = min(nearby, key=lambda ref: (ref.start() < figure.start, abs(ref.start() - figure.end)))
                links_by_ref.setdefault(ref.start(), set()).add(key)

    repeated = {}
    if not (backtest or register or refs or declarations) and (pair := _calculation_pair(previous, pairs)):
        for start, end in spans:
            local = [replace(f, start=f.start - start, end=f.end - start) for f in detected if start <= f.start < end]
            for offset, ref in _repeated_operands(masked[start:end], local, pair).items():
                repeated[start + offset] = (ref, pair.currency)

    for figure in detected:
        unit_index = bisect_right(starts, figure.start) - 1
        unit_start, unit_end = spans[unit_index]
        unit_masked = masked[unit_start:unit_end]
        local_figure = replace(figure, start=figure.start - unit_start, end=figure.end - unit_start)
        marker = attached.get(figure.start)
        # A percentage conversion factor in a formula is a mathematical
        # constant. Other amounts, including an actual 100% return, are claims.
        if (marker is None and figure.start not in backtest and figure.unit == "%" and figure.number == 100
                and re.search(r"涨跌幅[^。；\n]*除以(?:前一交易日)?收盘价后?乘以\s*$", unit_masked[:local_figure.start])):
            continue
        row_ids, row_fields = scopes[unit_index]
        preferred = ()
        if _TABLE_ROW.match(unit_masked):
            cell_start = max(unit_start, markdown.rfind("|", unit_start, figure.start) + 1)
            cell_end = markdown.find("|", figure.end, unit_end)
            if cell_end < 0:
                cell_end = unit_end
            preferred = tuple(
                key for ref in citations if cell_start <= ref.start() < cell_end
                for key in _citation_ids(ref)
            )
        candidates = {key: evidence[key] for key in (*preferred, *row_ids, *row_fields) if key in evidence}
        field_ref = None
        if marker:
            used_fields.add(marker.start())
            field_ref = marker[1], marker[2]
            candidates = {marker[1]: evidence[marker[1]]} if marker[1] in evidence else {}
            if not candidates:
                missing.add(marker[1])
        is_backtest = figure.start in backtest
        sourced = bool(refs_by_unit[unit_index]) or marker is not None
        proof = None if is_backtest else linked_close(markdown, figure, register)
        if proof is not None:
            # A named claim cannot fall through to an unrelated value from a
            # citation elsewhere in the sentence, or become a proposal.
            units_with_figures.add(unit_index)
            if not proof or marker is not None or figure.start in declared:
                figures.append(FigureCheck(markdown[figure.start:figure.end], start=figure.start))
                continue
        elif not is_backtest and not inline and figure.start not in declared:
            proof = declared_close(markdown, figure, pairs)
        if figure.start in local_proofs and figure.start not in declared:
            proof = local_proofs[figure.start]
            if not proof:
                units_with_figures.add(unit_index)
                figures.append(FigureCheck(markdown[figure.start:figure.end], start=figure.start))
                continue
        if proof:
            for reference in proof:
                verified_ids[reference.split(":", 1)[0]] = None
            record_figure(figure, unit_index, proof, marker)
            observed = len(proof) == 1
            figures.append(FigureCheck(
                markdown[figure.start:figure.end], proof[0] if observed else None, False,
                "verified" if observed else "derived-verified", () if observed else proof, figure.start,
            ))
            continue
        if figure.start in repeated:
            ref, currency = repeated[figure.start]
            record_figure(figure, unit_index, (ref,))
            figures.append(FigureCheck(markdown[figure.start:figure.end], ref, False, "verified", start=figure.start))
            operands.setdefault(unit_index, []).append((replace(local_figure, unit=_unit(currency)), (ref,)))
            continue
        if not (is_backtest or decision or marker or figure.start in declared
                or _measurement(masked, figure, price_ranges, candidates)):
            continue
        units_with_figures.add(unit_index)
        if register and not marker and not is_backtest:
            # A registered price needs its own field marker or metric link.
            # A nearby price may refer to a different asset or session.
            candidates = {
                key: record for key, record in candidates.items()
                if record.source != "get_market_data"
            }
        try:
            matches = _bindings(
                unit_masked, local_figure, candidates, field_ref, metric=backtest.get(figure.start),
                is_backtest=is_backtest, presented=presented,
                row_fields=row_fields,
            )
            match = next(matches, None)
            if is_backtest and next(matches, None) is not None:
                match = None
        except (DecimalException, ValueError, RecursionError):
            match = None
        reference, operand = match or (None, None)
        if reference:
            record_figure(figure, unit_index, (reference,), marker)
            if operand is not None:
                operands.setdefault(unit_index, []).append((operand, (reference,)))
        elif marker is None and not is_backtest:
            # A dated historical observation is factual even if an adaptive
            # plan classified the whole section as a decision.
            historical = re.search(r"\d{4}-\d{2}-\d{2}", unit_masked) and re.search(
                r"收盘|涨跌幅|涨幅|跌幅|上涨|下跌|\bclosed?\b|closing price", unit_masked, re.I,
            )
            pending.append((len(figures), local_figure, unit_index, decision and not sourced and not historical))
        removed = is_backtest and reference is None
        if removed:
            edits[figure.start, figure.end] = ""
        figures.append(FigureCheck(
            markdown[figure.start:figure.end], reference, removed,
            "verified" if reference else "unverified", start=figure.start,
        ))

    for marker in inline:
        key = marker[1]
        if marker.start() in used_fields or key not in evidence or not _eligible(evidence[key]):
            continue
        record = evidence[key]
        root = _record_value(record)
        path = _record_path(root, marker[2].strip())
        if not path or not _delivered(key, path, presented):
            continue
        observed = _bound_value(record, root, path)
        if observed is not None:
            unit_index = bisect_right(starts, marker.start()) - 1
            start = starts[unit_index]
            operands.setdefault(unit_index, []).append((
                _Figure(observed.number, Decimal(0), _unit(observed.unit), marker.start() - start, marker.end() - start),
                (f"{key}:{_show_path(path)}",),
            ))

    derived = {}
    for index, figure, unit_index, proposed in pending:
        start, end = spans[unit_index]
        unit_text = masked[start:end]
        local_operands = operands.setdefault(unit_index, [])
        prior = derived.get(unit_index)
        binding = None
        try:
            binding = _derivation(unit_text, figure, sorted(local_operands, key=lambda entry: entry[0].start))
            if not binding and prior is not None:
                displayed, (value, sources) = prior
                if (re.fullmatch(r"[ *]*(?:≈|~=)[ *]*", unit_text[value.end:figure.start])
                        and figure.unit == value.unit and _matches_display(figure, value.number, value.unit)):
                    binding = replace(value, start=figure.start, end=figure.end), sources
                elif (
                    _REPEATED_RESULT.fullmatch(unit_text[value.end:figure.start])
                    and _NEXT_OPERATOR.match(unit_text, figure.end)
                    and (figure.unit is None or _same_dimension(figure, value))
                    and figure.number == displayed.number
                    and figure.number.is_signed() == displayed.number.is_signed()
                ):
                    binding = replace(value, start=figure.start, end=figure.end), sources
        except DecimalException:
            pass
        if binding:
            derived[unit_index] = figure, binding
            local_operands.append(binding)
            figures[index] = replace(figures[index], role="derived-verified", operands=binding[1])
            record_figure(replace(figure, start=figure.start + start, end=figure.end + start), unit_index, binding[1])
        elif proposed:
            figures[index] = replace(figures[index], role="proposed")

    position = 0
    parts = []
    link_spans = []
    for unit_index, local_refs in enumerate(refs_by_unit):
        for ref in local_refs:
            authorized = links_by_ref.get(ref.start(), set())
            if ref.re is _FIELD:
                key, field = ref[1], ref[2].strip()
                record = evidence.get(key)
                if record is not None and ref.start() not in used_fields:
                    root = _record_value(record)
                    path = _record_path(root, field)
                    if path and _delivered(key, path, presented) and _value_at(root, path, missing=_MISSING) is not _MISSING:
                        authorized = {key}
                    elif path := _market_source_path(record, field, presented):
                        authorized = {key}
                    else:
                        missing.add(key)
                    if authorized:
                        field = _show_path(path)
                        fields.append((key, field))
                elif record is None:
                    missing.add(key)
                keys = list(authorized)
            else:
                field = None
                keys = [key for key in _citation_ids(ref) if key in visible]
                if unit_index not in units_with_figures:
                    authorized = set(keys)
            piece = ref.start(), ref.end()
            edits[piece] = " ".join(f"[{key}]" for key in keys)
            for key in keys:
                if key in authorized:
                    verified_ids[key] = None
            link_spans.append((piece, keys, authorized, field))

    edits = sorted(edits.items())
    link_specs = {span: (keys, authorized, field) for span, keys, authorized, field in link_spans}
    shifted = []
    deltas = []
    for (start, end), text in edits:
        parts.append(markdown[position:start])
        new_start = start + (deltas[-1][1] if deltas else 0)
        keys, authorized, field = link_specs.get((start, end), ((), (), None))
        link_start = new_start
        for key in keys:
            link_end = link_start + len(key) + 2
            if key in authorized:
                shifted.append(_Occurrence(link_start, link_end, key, "citation", field))
            link_start = link_end + 1
        parts.append(text)
        deltas.append((end, new_start + len(text) - end))
        position = end
    parts.append(markdown[position:])
    rendered = "".join(parts)
    for figure in figure_links:
        shift = bisect_right(deltas, (figure.start, float("inf"))) - 1
        delta = deltas[shift][1] if shift >= 0 else 0
        shifted.append(replace(figure, start=figure.start + delta, end=figure.end + delta))
        verified_ids[figure.evidence_id] = None
    trim = len(rendered) - len(rendered.lstrip())
    occurrences = tuple(sorted(
        (replace(row, start=row.start - trim, end=row.end - trim) for row in shifted),
        key=lambda row: (row.start, row.end, row.evidence_id),
    ))
    return MarkdownParagraph(
        rendered.strip(), tuple(verified_ids), tuple(figures), tuple(sorted(missing)), tuple(dict.fromkeys(fields)),
        occurrences,
    )


def _close_pairs(evidence, presented, market_intervals, *, window=None):
    return close_pairs({
        key: (interval, evidence[key].value) for key, interval in (market_intervals or {}).items()
        if key in evidence and evidence[key].source == "get_market_data"
        and evidence[key].kind is EvidenceKind.OBSERVATION and _eligible(evidence[key])
        and isinstance(evidence[key].value, Mapping)
    }, presented or {}, window=window, cutoffs={
        key: min(record.retrieved_at, record.available_at or record.retrieved_at)
        for key, record in evidence.items() if key in (market_intervals or {})
    })


def verify_markdown(
    text: str, evidence: Mapping[str, EvidenceRecord], *,
    presented: Mapping[str, set[tuple]] | None = None,
    decision_sections: Sequence[str] = (),
    market_intervals: Mapping[str, str] | None = None,
    window: tuple[date, date] | None = None,
) -> MarkdownOutput:
    """Verify the figures in a final report without changing its section order.

    Args:
        text: Markdown returned by the lead.
        evidence: Evidence available to the lead by short ID.
        presented: Field paths present in the final context of the run’s agents. An empty path denotes
            the entire evidence value. Defaults to treating inputs as delivered.
        decision_sections: Exact headings declared as decisions by the playbook.
        window: Explicit session pair from the research request.
        market_intervals: Original market tool intervals keyed by captured observation ID.

    Returns:
        Checked paragraphs with their figure roles.
    """
    if presented is not None:
        evidence = {key: record for key, record in evidence.items() if presented.get(key)}
    pairs = _close_pairs(evidence, presented, market_intervals, window=window)
    price_ranges = _price_ranges(evidence)
    paragraphs = []
    has_gaps = False
    blocks = tuple(_blocks(text))
    register = close_register(blocks, pairs)
    daily = {}
    for block, backtest, decision, in_gaps in _report_layout(blocks, decision_sections):
        if in_gaps:
            has_gaps |= any(
                line.strip(" -*.。").casefold() not in _NO_GAPS
                for line in block.splitlines() if line.strip()
            )
        paragraphs.append(_paragraph(
            block, evidence, backtest=backtest, presented=presented, price_ranges=price_ranges,
            pairs=pairs, register=register, decision=decision, market_intervals=market_intervals,
            previous=paragraphs[-1] if paragraphs else None, daily=daily,
        ))
    return MarkdownOutput(tuple(paragraphs), has_gaps)


def _report_layout(blocks, decision_sections):
    """Resolve report headings and backtest context for each block."""
    decisions = {heading.casefold() for heading in decision_sections}
    decision_depth = None
    in_gaps = False
    masked = "\n\n".join(_mask_references(block) for block in blocks)
    backtest = {start: metric for start, _, metric, _ in _backtest_figures(masked)}
    offset = 0
    for block in blocks:
        start = offset
        offset += len(block) + 2
        match = _HEADING.fullmatch(block)
        if match:
            heading = match[1].casefold()
            depth = len(block.lstrip()) - len(block.lstrip().lstrip("#"))
            if heading in decisions:
                decision_depth = depth
            elif decision_depth is not None and depth <= decision_depth:
                decision_depth = None
            in_gaps = heading in _GAP_HEADINGS
        local = {position - start: field for position, field in backtest.items() if start <= position < offset}
        yield block, local, decision_depth is not None and match is None, in_gaps and match is None


def _safe_paragraph(text: str, occurrences: list[_Occurrence] | None = None) -> str:
    # Track offsets through HTML, reference-definition and fence escaping.
    def substitute(pattern, replacement):
        nonlocal text
        parts = []
        edits = []
        cursor = delta = 0
        for match in re.finditer(pattern, text):
            value = match.expand(replacement)
            parts.extend((text[cursor:match.start()], value))
            cursor = match.end()
            delta += len(value) - len(match[0])
            edits.append((cursor, delta))
        if edits:
            parts.append(text[cursor:])
            text = "".join(parts)
            if occurrences is not None:
                def shifted(offset):
                    index = bisect_right(edits, (offset, float("inf"))) - 1
                    return offset + (edits[index][1] if index >= 0 else 0)

                occurrences[:] = [replace(row, start=shifted(row.start), end=shifted(row.end))
                                  for row in occurrences]

    substitute(r"<(?=[!?/]|[A-Za-z][A-Za-z0-9-]*(?:[\s/>]|$))", "&lt;")
    substitute(r"(?m)^(?: {0,3})(?=\[[^]\n]+]:)", r"\g<0>\\")
    lines = text.splitlines()
    opening = None
    for line in lines:
        if not (marker := _FENCE.fullmatch(line)):
            continue
        if opening is None:
            opening = marker[1]
        elif marker[1].startswith(opening) and not marker[2].strip():
            opening = None
    if opening or any(re.match(r"^\s*(?:>|[-*+]\s).*[`~]{3}", line) for line in lines):
        substitute(r"(?m)^\s*(?:>\s*|[-*+]\s+)*(?=[`~]{3})", r"\g<0>\\")
    return text


def _literal(value: str) -> str:
    return re.sub(r"([\\`*{}\[\]])", r"\\\1", escape(value))


def render_markdown(
    output: MarkdownOutput, *, labels: Mapping[str, str], chinese: bool, citations: list[dict] | None = None,
) -> str:
    """Render each model block before adding program-generated annotations.

    Args:
        output: Verified final report.
        labels: Localized labels from Desk configuration.
        chinese: Whether the report uses Simplified Chinese.
        citations: If supplied, receives one record per supported figure or reference.
            Offsets are zero-based UTF-16 code units in the rendered Markdown.

    Returns:
        Rendered report with evidence references and verification marks.
    """
    parts = []
    offset = 0

    def append(text, occurrences=()):
        nonlocal offset
        if citations is not None:
            positions = [0]
            for char in text:
                positions.append(positions[-1] + (2 if ord(char) > 0xFFFF else 1))
            for occurrence in occurrences:
                citations.append({
                    "start": offset + positions[occurrence.start], "end": offset + positions[occurrence.end],
                    "kind": occurrence.kind, "evidence_id": occurrence.evidence_id, "field": occurrence.field,
                })
            offset += positions[-1] + 2
        parts.append(text)

    for paragraph in output.paragraphs:
        occurrences = list(paragraph.occurrences)
        if paragraph.text:
            append(_safe_paragraph(paragraph.text, occurrences), occurrences)
        notes = [f"[{evidence_id}]" for evidence_id in paragraph.citations]
        note_occurrences = []
        note_start = 2
        for key, note in zip(paragraph.citations, notes):
            note_occurrences.append(_Occurrence(note_start, note_start + len(note), key, "citation"))
            note_start += len(note) + len(" · ")
        for figure in paragraph.figures:
            if figure.reference is not None:
                evidence_id, field = figure.reference.split(":", 1)
                reference = f"{evidence_id} 的 {field}" if chinese else f"{evidence_id} field {field}"
                notes.append(f"{_literal(figure.display)} = {_literal(reference)}")
            elif figure.role == "proposed":
                notes.append(f"{'建议值' if chinese else 'Proposed'} — {_literal(figure.display)}")
            elif figure.role == "derived-verified":
                fields = ", ".join(figure.operands)
                notes.append(f"{'推导已核实' if chinese else 'Derived (verified)'} — "
                             f"{_literal(figure.display)} ({_literal(fields)})")
            elif figure.removed:
                notes.append(labels["backtest_not_executed"])
            else:
                notes.append(f"{labels['unverified']} — {_literal(figure.display)}")
        notes.extend(f"{labels['unverified']} — `[{key}]`" for key in paragraph.unavailable_citations)
        if notes:
            append("> " + " · ".join(notes), note_occurrences)
    if citations:
        links = [[row["start"], row["end"], row["evidence_id"]] for row in citations if row["kind"] == "citation"]
        parts.append(f"<!-- desk-citations-v2 {json.dumps(links, separators=(',', ':'))} -->")
    return "\n\n".join(parts)
