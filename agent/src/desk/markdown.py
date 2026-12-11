"""Parse Desk Markdown and bind its numeric claims to presented evidence."""

from __future__ import annotations

import json
from html import escape
import re
from collections.abc import Iterator, Mapping, Sequence
from bisect import bisect_right
from dataclasses import dataclass, replace
from decimal import Decimal, DecimalException

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

from .compute import _RATE_METRICS, _backtest_figures
from .contracts import EvidenceKind, EvidenceRecord
from .figures import (
    _MISSING, _PRICE_FIELDS, _RATE_SCALES, _YEAR, _Figure, _displayed_figures, _evidence_figure,
    _paragraph_figure_matches, _record_path, _unit, _value_at, _visible_field, _window,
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
_TABLE_ROW = re.compile(r"^ {0,3}\|")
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
class MarkdownParagraph:
    """Verified prose with references and a separate result for every figure.

    Attributes:
        text: Markdown with available citations and supported figures.
        citations: Short IDs available for this paragraph's footnotes.
        figures: Verification results in display order.
        unavailable_citations: Short IDs that were not available in this turn.
        citation_fields: Verified short IDs and their canonical field paths.
    """

    text: str
    citations: tuple[str, ...]
    figures: tuple[FigureCheck, ...]
    unavailable_citations: tuple[str, ...]
    citation_fields: tuple[tuple[str, str], ...] = ()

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


def _units(markdown: str, masked: str) -> list[tuple[int, int, bool]]:
    """Return spans of table rows, list items and prose sentences."""
    spans = []
    offset = prose_start = 0
    in_list = False

    def sentences(start, end):
        for match in _SENTENCE_END.finditer(masked, start, end):
            # Citations immediately after terminal punctuation belong to
            # the preceding sentence. Skip whitespace hidden by masking.
            stop = match.end()
            while stop < end and masked[stop].isspace():
                stop += 1
            if stop > start:
                spans.append((start, stop, True))
            start = stop
        if start < end:
            spans.append((start, end, True))

    for line in markdown.splitlines(keepends=True):
        if _TABLE_ROW.match(line) or _LIST_START.match(line):
            if prose_start < offset:
                if in_list:
                    spans.append((prose_start, offset, False))
                else:
                    sentences(prose_start, offset)
            if _TABLE_ROW.match(line):
                spans.append((offset, offset + len(line), False))
                prose_start = offset + len(line)
                in_list = False
            else:
                prose_start = offset
                in_list = True
        offset += len(line)
    if prose_start < offset:
        if in_list:
            spans.append((prose_start, offset, False))
        else:
            sentences(prose_start, offset)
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
                inferred_unit = None
                if figure.unit in {None, "dollar", "yen_yuan"} and path and path[-1] in _PRICE_FIELDS:
                    observed = _evidence_figure(root, record.unit or record.currency, path)
                    inferred_unit = _unit(observed.unit) if observed else None
                yield f"{short_id}:{'len(' + field + ')' if isinstance(raw, (list, tuple)) else field}", (
                    inferred_unit if figure.unit in {None, "dollar", "yen_yuan"} else figure.unit
                ) or figure.unit


def _citation_ids(match: re.Match[str]) -> list[str]:
    return re.split(r",\s*", match[1] or match[2])


def _expand_fields(markdown: str) -> str:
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
        return replace(claim, unit=claim.unit or target_unit)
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
    separator = text[left.end:right.start].strip()
    operation = _EXPRESSION_OPERATORS.get(separator)
    if operation is None:
        return None
    if right.end < claim.start:
        tail = text[right.end:claim.start]
        if operation == "ratio" and _CHANGE_SUFFIX.fullmatch(tail):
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


def _paragraph(
    markdown: str, evidence: Mapping[str, EvidenceRecord], *,
    backtest, presented, price_ranges, decision: bool = False,
) -> MarkdownParagraph:
    markdown = _expand_fields(markdown)
    inline = tuple(_FIELD.finditer(markdown))
    citations = tuple(_CITATION.finditer(markdown))
    ids = tuple(dict.fromkeys(key for marker in citations for key in _citation_ids(marker)))
    visible = {key: evidence[key] for key in ids if key in evidence}
    missing = set(ids) - visible.keys()
    masked = _mask_references(markdown)
    declarations = tuple(_PROPOSED_ROLE.finditer(markdown))
    edits = [(match.start(), match.end(), "") for match in (*inline, *declarations)]
    fields = []
    operands = {}
    pending = []
    for match in citations:
        keys = [key for key in _citation_ids(match) if key in visible]
        if match[2] or len(keys) != len(_citation_ids(match)):
            edits.append((match.start(), match.end(), " ".join(f"[{key}]" for key in keys)))
    figures = []
    used_fields = set()
    detected = tuple(_displayed_figures(masked))
    attached, paired = _attached_fields(markdown, detected, inline)
    proposals, _ = _attached_fields(markdown, detected, declarations)
    edits.extend((start, end, " ") for start, end in paired)
    spans = _units(markdown, masked)
    starts = [start for start, _, _ in spans]
    refs = sorted((*citations, *inline), key=lambda match: match.start())

    def unit_refs(start, end, prose):
        local = [match for match in refs if start <= match.start() < end]
        return local or (
            [match for match in refs if spans[bisect_right(starts, match.start()) - 1][2]]
            if prose else []
        )

    def sources(refs):
        cited_ids = []
        named_fields = {}
        for ref in refs:
            if ref.re is _CITATION:
                cited_ids.extend(_citation_ids(ref))
            elif ref[1] in evidence:
                named_fields.setdefault(ref[1], []).append(ref[2].strip())
        for key, names in named_fields.items():
            root = _record_value(evidence[key])
            paths = (_record_path(root, name) for name in names)
            # A field-anchored number is still checked against its own
            # field. A valid reference also cites the record for the unit.
            if all(
                path and _delivered(key, path, presented)
                and _value_at(root, path, missing=_MISSING) is not _MISSING
                for path in paths
            ):
                cited_ids.append(key)
        return cited_ids, {key: names for key, names in named_fields.items() if key not in cited_ids}

    scopes = [sources(unit_refs(*span)) for span in spans]
    for figure in detected:
        unit_index = bisect_right(starts, figure.start) - 1
        unit_start, unit_end, _ = spans[unit_index]
        unit_masked = masked[unit_start:unit_end]
        local_figure = replace(figure, start=figure.start - unit_start, end=figure.end - unit_start)
        marker = attached.get(figure.start)
        row_ids, row_fields = scopes[unit_index]
        preferred = ()
        if _TABLE_ROW.match(unit_masked):
            cell_start = markdown.rfind("|", unit_start, figure.start) + 1
            cell_end = markdown.find("|", figure.end, unit_end)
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
        declared = figure.start in proposals and marker is None and not is_backtest
        if not (is_backtest or declared or decision or _measurement(masked, figure, price_ranges, candidates)):
            continue
        if declared:
            figures.append(FigureCheck(markdown[figure.start:figure.end], role="proposed", start=figure.start))
            continue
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
        reference, unit = match or (None, None)
        if reference:
            key, field = reference.split(":", 1)
            fields.append((key, field))
            operands.setdefault(unit_index, []).append((replace(local_figure, unit=unit), (reference,)))
        elif marker is None and not is_backtest:
            pending.append((len(figures), local_figure, unit_index))
        removed = is_backtest and reference is None
        if removed:
            edits.append((figure.start, figure.end, ""))
        if reference and marker:
            key = marker[1]
            visible[key] = evidence[key]
            replacement = f"[{key}]"
            edits.append((marker.start(), marker.end(), replacement))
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
        observed = _evidence_figure(root, record.unit or record.currency, path)
        if observed is not None:
            unit_index = bisect_right(starts, marker.start()) - 1
            start = starts[unit_index]
            operands.setdefault(unit_index, []).append((
                _Figure(observed.number, Decimal(0), _unit(observed.unit), marker.start() - start, marker.end() - start),
                (f"{key}:{_show_path(path)}",),
            ))

    derived = {}
    for index, figure, unit_index in pending:
        start, end, _ = spans[unit_index]
        unit_text = masked[start:end]
        local_operands = operands.setdefault(unit_index, [])
        prior = derived.get(unit_index)
        binding = None
        try:
            binding = _derivation(unit_text, figure, sorted(local_operands, key=lambda entry: entry[0].start))
            if not binding and prior is not None:
                value, sources = prior
                if (
                    _REPEATED_RESULT.fullmatch(unit_text[value.end:figure.start])
                    and _NEXT_OPERATOR.match(unit_text, figure.end)
                    and (figure.unit is None or _same_dimension(figure, value))
                    and figure.number == value.number and figure.number.is_signed() == value.number.is_signed()
                ):
                    binding = replace(figure, unit=figure.unit or value.unit), sources
        except DecimalException:
            pass
        if binding:
            derived[unit_index] = binding
            local_operands.append(binding)
            figures[index] = replace(figures[index], role="derived-verified", operands=binding[1])
        elif decision:
            figures[index] = replace(figures[index], role="proposed")

    for marker in inline:
        if marker.start() in used_fields:
            continue
        key = marker[1]
        if key not in evidence:
            missing.add(key)
            continue
        root = _record_value(evidence[key])
        path = _record_path(root, marker[2].strip())
        if not path or _value_at(root, path, missing=_MISSING) is _MISSING or not _delivered(key, path, presented):
            missing.add(key)
            continue
        visible[key] = evidence[key]
        fields.append((key, _show_path(path)))
        edits.append((marker.start(), marker.end(), f"[{key}]"))
    for (start, end), replacement in sorted({(start, end): value for start, end, value in edits}.items(), reverse=True):
        markdown = markdown[:start] + replacement + markdown[end:]
    citations = tuple(key for key, record in visible.items() if (
        not figures or record.kind is EvidenceKind.ANALYSIS or any(source == key for source, _ in fields)
    ))
    return MarkdownParagraph(markdown.strip(), citations, tuple(figures), tuple(sorted(missing)), tuple(dict.fromkeys(fields)))


def verify_markdown(
    text: str, evidence: Mapping[str, EvidenceRecord], *,
    presented: Mapping[str, set[tuple]] | None = None,
    decision_sections: Sequence[str] = (),
) -> MarkdownOutput:
    """Verify the figures in a final report without changing its section order.

    Args:
        text: Markdown returned by the lead.
        evidence: Evidence available to the lead by short ID.
        presented: Field paths present in the final context of the run’s agents. An empty path denotes
            the entire evidence value. Defaults to treating inputs as delivered.
        decision_sections: Exact headings declared as decisions by the playbook.

    Returns:
        Checked paragraphs with their figure roles.
    """
    if presented is not None:
        evidence = {key: record for key, record in evidence.items() if presented.get(key)}
    price_ranges = _price_ranges(evidence)
    paragraphs = []
    has_gaps = False
    for block, backtest, decision, in_gaps in _report_layout(tuple(_blocks(text)), decision_sections):
        if in_gaps:
            has_gaps |= any(
                line.strip(" -*.。").casefold() not in _NO_GAPS
                for line in block.splitlines() if line.strip()
            )
        paragraphs.append(_paragraph(
            block, evidence, backtest=backtest, presented=presented, price_ranges=price_ranges, decision=decision,
        ))
    return MarkdownOutput(tuple(paragraphs), has_gaps)


def _report_layout(blocks, decision_sections):
    """Resolve report headings and backtest context for each block."""
    decisions = {heading.casefold() for heading in decision_sections}
    decision_depth = None
    in_gaps = False
    masked = "\n\n".join(_mask_references(block) for block in blocks)
    backtest = {start: metric for start, _, metric, _ in _backtest_figures(masked, report=True)}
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


def _safe_paragraph(text: str) -> str:
    # Escape HTML before browser Markdown parsing. Escape every fence marker in
    # an unbalanced block, including nested fence markers in lists and quotes.
    text = re.sub(r"<(?=[!?/]|[A-Za-z][A-Za-z0-9-]*(?:[\s/>]|$))", "&lt;", text)
    text = re.sub(r"(?m)^( {0,3})\[([^]\n]+)](?=:)", r"\1\\[\2]", text)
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
        text = re.sub(r"(?m)^(\s*(?:>\s*|[-*+]\s+)*)(?=[`~]{3})", r"\1\\", text)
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
        citations: If supplied, receives each verified paragraph and its rendered line range.

    Returns:
        Rendered report with evidence references and verification marks.
    """
    parts = []
    line = 1
    for paragraph in output.paragraphs:
        start_part = len(parts)
        if paragraph.text:
            parts.append(_safe_paragraph(paragraph.text))
        notes = [f"[{evidence_id}]" for evidence_id in paragraph.citations]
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
            parts.append("> " + " · ".join(notes))
        end = line + sum(part.count("\n") + 2 for part in parts[start_part:])
        if citations is not None and paragraph.citations:
            citations.append({
                "start_line": line, "end_line": end - 2,
                "references": {key: [path for source, path in paragraph.citation_fields if source == key]
                               for key in paragraph.citations},
            })
        line = end
    if citations:
        # DeskReport already receives the Markdown. Project the same verified
        # ranges into a trusted footer so it can link citations without a second
        # request. Model comments are escaped above.
        links = [[row["start_line"], row["end_line"], list(row["references"])] for row in citations]
        parts.append(f"<!-- desk-citations {json.dumps(links, separators=(',', ':'))} -->")
    return "\n\n".join(parts)
