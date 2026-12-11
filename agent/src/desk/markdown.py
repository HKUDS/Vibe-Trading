"""Parse Desk Markdown and bind its numeric claims to presented evidence."""

from __future__ import annotations

import json
from html import escape
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

from .compute import _RATE_METRICS, _backtest_figures
from .contracts import EvidenceKind, EvidenceRecord, ProposedKind
from .figures import (
    _ISO, _MISSING, _PRICE_FIELDS, _YEAR, _displayed_figures, _evidence_figure, _paragraph_figure_matches,
    _record_path, _value_at, _window,
)

_CITATION_IDS = r"E[0-9]+(?:,\s*E[0-9]+)*"
_CITATION = re.compile(rf"\[({_CITATION_IDS})\]|\{{({_CITATION_IDS})\}}")
_FIELD_ATTACHMENT = re.compile(
    r"(?:[ \t]+(?:on|at|as of)[ \t]+(?:\d{4}-\d{2}-\d{2}|the same date))?[ \t]*", re.I,
)
_RANGE_SEPARATOR = re.compile(r"[ \t]*[–—~][ \t]*")
_FIELD_PAIR_SEPARATOR = re.compile(r"[ \t]*[–—~/][ \t]*")
_FIELD = re.compile(r"\{(E[0-9]+):([^{}\r\n]+)\}")
_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$")
_PROPOSAL_HEADINGS = {"suggested values", "proposed values", "proposed_values", "建议值"}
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
_PROPOSAL = re.compile(
    r"^\s*[-*]\s+([a-z_]+)\s*:\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(.*?)\s*$"
)
_BACKTEST_UNITS = dict.fromkeys(_RATE_METRICS, "ratio")
_PROPOSAL_BOUNDS = {ProposedKind.POSITION: 100, ProposedKind.PROBABILITY: 100, ProposedKind.SCORE: 10}
_PROPOSAL_UNITS = {
    ProposedKind.POSITION: ("%", "% NAV"),
    ProposedKind.PROBABILITY: ("%",),
    ProposedKind.SCORE: ("/10",),
}


@dataclass(frozen=True, slots=True)
class FigureCheck:
    """One displayed number and its verification result.

    Attributes:
        display: Original number and measurement unit.
        reference: Short evidence ID and matching field, or None if unverified.
        removed: Whether an unsupported backtest figure was removed.
    """

    display: str
    reference: str | None = None
    removed: bool = False


@dataclass(frozen=True, slots=True)
class MarkdownParagraph:
    """Verified prose with references and a separate result for every figure.

    Attributes:
        text: Markdown with available citations and supported figures.
        citations: Short IDs available for this paragraph's footnotes.
        figures: Verification results in display order.
        unavailable_citations: Short IDs that were not available in this turn.
    """

    text: str
    citations: tuple[str, ...]
    figures: tuple[FigureCheck, ...]
    unavailable_citations: tuple[str, ...]

    @property
    def unverified(self) -> bool:
        """Return whether the paragraph needs a visible verification annotation.

        Returns:
            True if a reference is unavailable or any figure failed verification.
        """
        return bool(self.unavailable_citations or any(check.reference is None for check in self.figures))


@dataclass(frozen=True, slots=True)
class MarkdownProposal:
    """A validated decision value in its display unit.

    Attributes:
        kind: Type of decision value.
        value: Number as displayed to the reader.
        unit: Explicit display unit.
    """

    kind: ProposedKind
    value: Decimal
    unit: str


@dataclass(frozen=True, slots=True)
class MarkdownOutput:
    """Report paragraphs and validated values ready for rendering.

    Attributes:
        paragraphs: Verified report paragraphs in source order.
        proposals: Valid values extracted from the dedicated proposal section.
        invalid_proposals: Count of invalid lines removed from that section.
        has_gaps: Whether the report explicitly records an evidence gap.
    """

    paragraphs: tuple[MarkdownParagraph, ...]
    proposals: tuple[MarkdownProposal, ...]
    invalid_proposals: int
    has_gaps: bool

    @property
    def unverified_count(self) -> int:
        """Return the count of unsupported figures, citations and proposals."""
        return self.invalid_proposals + sum(
            len(part.unavailable_citations) + sum(figure.reference is None for figure in part.figures)
            for part in self.paragraphs
        )


def _blocks(text: str) -> Iterator[tuple[str, bool]]:
    """Group Markdown lines without letting an open fence swallow the report."""
    lines = text.splitlines()
    block = []
    fence_end = -1
    proposed = False
    for index, line in enumerate(lines):
        if index <= fence_end:
            block.append(line)
            continue
        if heading := _HEADING.fullmatch(line):
            if block:
                yield "\n".join(block), proposed
                block = []
            proposed = heading[1].casefold() in _PROPOSAL_HEADINGS
            if not proposed:
                yield line, False
        elif not line.strip():
            if block:
                yield "\n".join(block), proposed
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
        yield "\n".join(block), proposed


def _paths(value: object, path: tuple[str | int, ...] = ()) -> Iterator[tuple[tuple[str | int, ...], object]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not key.startswith("_") and key not in {"paging", "pagination", "provenance"}:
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
    if isinstance(record.value, (Mapping, tuple)):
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


def _bindings(text, figure, candidates, marker, *, metric, is_backtest, presented):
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
                yield f"{short_id}:{'len(' + field + ')' if isinstance(raw, (list, tuple)) else field}"


def _citation_ids(match: re.Match[str]) -> list[str]:
    return re.split(r",\s*", match[1] or match[2])


def _mask_references(markdown: str) -> str:
    for pattern in (_FIELD, _CITATION):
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
    if figure.unit is not None or "." in raw:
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
    attached = {
        figure.start: marker
        for figure in figures
        if (marker := next((field for field in fields if field.start() >= figure.end
                            and _FIELD_ATTACHMENT.fullmatch(markdown[figure.end:field.start()])), None))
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


def _paragraph(markdown: str, evidence: Mapping[str, EvidenceRecord], *, backtest, presented, price_ranges) -> MarkdownParagraph:
    inline = tuple(_FIELD.finditer(markdown))
    citations = tuple(_CITATION.finditer(markdown))
    ids = tuple(dict.fromkeys(key for marker in citations for key in _citation_ids(marker)))
    visible = {key: evidence[key] for key in ids if key in evidence}
    missing = set(ids) - visible.keys()
    masked = _mask_references(markdown)
    edits = [(match.start(), match.end(), "") for match in inline]
    for match in citations:
        keys = [key for key in _citation_ids(match) if key in visible]
        if match[2] or len(keys) != len(_citation_ids(match)):
            edits.append((match.start(), match.end(), " ".join(f"[{key}]" for key in keys)))
    figures = []
    used_fields = set()
    detected = tuple(_displayed_figures(masked))
    attached, paired = _attached_fields(markdown, detected, inline)
    edits.extend((start, end, " ") for start, end in paired)
    for figure in detected:
        marker = attached.get(figure.start)
        row_start = markdown.rfind("\n", 0, figure.start) + 1
        row_end = markdown.find("\n", figure.end)
        row_ids = [
            key for match in citations if row_start <= match.start() and (row_end < 0 or match.end() <= row_end)
            for key in _citation_ids(match)
        ]
        candidates = {key: visible[key] for key in row_ids if key in visible} if row_ids else visible
        field_ref = None
        if marker:
            used_fields.add(marker.start())
            field_ref = marker[1], marker[2]
            candidates = {marker[1]: evidence[marker[1]]} if marker[1] in evidence else {}
            if not candidates:
                missing.add(marker[1])
        is_backtest = figure.start in backtest
        if not is_backtest and not _measurement(masked, figure, price_ranges, candidates):
            continue
        try:
            matches = iter(_bindings(
                masked, figure, candidates, field_ref, metric=backtest.get(figure.start),
                is_backtest=is_backtest, presented=presented,
            ))
            reference = next(matches, None)
            if next(matches, None) is not None:
                reference = None
        except (DecimalException, ValueError, RecursionError):
            reference = None
        removed = is_backtest and reference is None
        if removed:
            edits.append((figure.start, figure.end, ""))
        if reference and marker:
            key = marker[1]
            visible[key] = evidence[key]
            replacement = "" if key in row_ids else f"[{key}]"
            edits.append((marker.start(), marker.end(), replacement))
        figures.append(FigureCheck(markdown[figure.start:figure.end], reference, removed))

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
        edits.append((marker.start(), marker.end(), f"[{key}]"))
    for (start, end), replacement in sorted({(start, end): value for start, end, value in edits}.items(), reverse=True):
        markdown = markdown[:start] + replacement + markdown[end:]
    return MarkdownParagraph(markdown.strip(), tuple(visible), tuple(figures), tuple(sorted(missing)))


def _proposals(lines: Sequence[str], evidence: Mapping[str, EvidenceRecord]) -> tuple[tuple[MarkdownProposal, ...], int]:
    proposals = []
    invalid = 0
    currencies = {
        record.currency.upper() for record in evidence.values()
        if record.kind is EvidenceKind.OBSERVATION and record.currency
    }
    for line in filter(str.strip, lines):
        try:
            match = _PROPOSAL.fullmatch(line)
            if not match:
                raise ValueError
            kind, value, unit = ProposedKind(match[1]), Decimal(match[2]), match[3].upper()
            if kind in _PROPOSAL_BOUNDS:
                if not 0 <= value <= _PROPOSAL_BOUNDS[kind] or unit not in _PROPOSAL_UNITS[kind]:
                    raise ValueError
                unit = _PROPOSAL_UNITS[kind][-1]
            elif value <= 0 or not re.fullmatch(_ISO, unit) or (currencies and unit not in currencies):
                raise ValueError
            proposals.append(MarkdownProposal(kind, value, unit))
        except (ValueError, DecimalException):
            invalid += 1
    return tuple(proposals), invalid


def verify_markdown(
    text: str, evidence: Mapping[str, EvidenceRecord], *,
    presented: Mapping[str, set[tuple]] | None = None,
) -> MarkdownOutput:
    """Verify the figures in a final report without changing its section order.

    Args:
        text: Markdown returned by the lead.
        evidence: Evidence available to the lead by short ID.
        presented: Field paths present in the final context of the run’s agents. An empty path denotes
            the entire evidence value. Defaults to treating inputs as delivered.

    Returns:
        Checked paragraphs and type-checked proposed values.
    """
    paragraphs = []
    proposal_lines = []
    in_gaps = has_gaps = False
    if presented is not None:
        evidence = {key: record for key, record in evidence.items() if presented.get(key)}
    blocks = tuple(_blocks(text))
    masked = "\n\n".join(_mask_references(block) for block, _ in blocks)
    backtest = {start: metric for start, _, metric, _ in _backtest_figures(masked, report=True)}
    price_ranges = _price_ranges(evidence)
    offset = 0
    for block, proposed in blocks:
        start = offset
        offset += len(block) + 2
        if proposed:
            proposal_lines.extend(block.splitlines())
            continue
        if match := _HEADING.fullmatch(block):
            in_gaps = match[1].casefold() in _GAP_HEADINGS
        elif in_gaps:
            has_gaps |= any(
                line.strip(" -*.。").casefold() not in _NO_GAPS
                for line in block.splitlines() if line.strip()
            )
        local = {position - start: field for position, field in backtest.items() if start <= position < offset}
        paragraphs.append(_paragraph(block, evidence, backtest=local, presented=presented, price_ranges=price_ranges))
    proposals, invalid = _proposals(proposal_lines, evidence)
    return MarkdownOutput(tuple(paragraphs), proposals, invalid, has_gaps)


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


def render_markdown(output: MarkdownOutput, *, labels: Mapping[str, str], chinese: bool) -> str:
    """Render each model block before adding program-generated annotations.

    Args:
        output: Verified final report.
        labels: Localized labels from Desk configuration.
        chinese: Whether the report uses Simplified Chinese.

    Returns:
        Rendered report with evidence references and verification marks.
    """
    parts = []
    for paragraph in output.paragraphs:
        if paragraph.text:
            parts.append(_safe_paragraph(paragraph.text))
        notes = [f"[{evidence_id}]" for evidence_id in paragraph.citations]
        for figure in paragraph.figures:
            if figure.reference is not None:
                evidence_id, field = figure.reference.split(":", 1)
                reference = f"{evidence_id} 的 {field}" if chinese else f"{evidence_id} field {field}"
                notes.append(f"{_literal(figure.display)} = {_literal(reference)}")
            elif figure.removed:
                notes.append(labels["backtest_not_executed"])
            else:
                notes.append(f"{labels['unverified']} — {_literal(figure.display)}")
        notes.extend(f"{labels['unverified']} — [{key}]" for key in paragraph.unavailable_citations)
        if notes:
            parts.append("> " + " · ".join(notes))
    if output.proposals or output.invalid_proposals:
        parts.append("## 建议值" if chinese else "## Suggested values")
        parts.extend(f"- {value.kind.value}: {value.value} {value.unit}" for value in output.proposals)
        if output.invalid_proposals:
            parts.append(f"> {labels['unverified']} — " + (
                "无效建议值已移除" if chinese else "Invalid suggested values removed"
            ))
    return "\n\n".join(parts)
