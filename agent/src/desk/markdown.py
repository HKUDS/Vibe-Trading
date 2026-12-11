"""Parse Desk Markdown and bind its numeric claims to presented evidence."""

from __future__ import annotations

import json
from html import escape
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException

from .compute import _RATE_METRICS, _unmatched_backtest_figures
from .contracts import EvidenceKind, EvidenceRecord, ProposedKind
from .figures import (
    _ISO, _displayed_figures, _exact_path, _paragraph_figure_matches, _value_at, _window,
)

_CITATION = re.compile(r"\[(E[0-9]+(?:,\s*E[0-9]+)*)\]")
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
        text: Markdown with citation markers and unsupported backtest numbers removed.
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


def _bindings(text, figure, candidates, marker, *, backtest, presented):
    before, after = _window(text, figure)
    count = bool(_COUNT.search(before) or _COUNT.search(after))
    claims_total = count and bool(_COUNT_TOTAL.search(before + after))
    for short_id, record in candidates.items():
        if not _eligible(record) or (backtest and record.source != "backtest"):
            continue
        root = _record_value(record)
        if marker:
            if short_id != marker[0]:
                continue
            path_text = marker[1].strip()
            path = _exact_path(path_text)
            if not path:
                continue
            if isinstance(root, tuple) and path == ("value",):
                path = ()
            raw = _value_at(root, path)
            paths = ((path, raw),)
        else:
            paths = _paths(root)
        for path, raw in paths:
            if presented is not None and not any(
                path[:len(prefix)] == prefix for prefix in presented.get(short_id, ())
            ):
                continue
            if _paragraph_figure_matches(
                text, figure, record, root, path, count=count or (marker is not None and isinstance(raw, (list, tuple))),
                claims_total=claims_total, field_units=_BACKTEST_UNITS if record.source == "backtest" else None,
            ):
                field = _show_path(path)
                yield f"{short_id}:{'len(' + field + ')' if isinstance(raw, (list, tuple)) else field}"


def _paragraph(markdown: str, evidence: Mapping[str, EvidenceRecord], *, port: str, presented) -> MarkdownParagraph:
    inline = tuple(_FIELD.finditer(markdown))
    ids = tuple(dict.fromkeys(
        key for marker in _CITATION.finditer(markdown) for key in re.split(r",\s*", marker[1])
    ))
    visible = {key: evidence[key] for key in ids if key in evidence}
    missing = set(ids) - visible.keys()
    masked = _FIELD.sub(lambda match: " " * len(match[0]), markdown)
    masked = _CITATION.sub(lambda match: " " * len(match[0]), masked)
    backtest_input = f"## {port}\n{masked}"
    prefix_size = len(backtest_input) - len(masked)
    backtest = {
        start - prefix_size for start, _ in _unmatched_backtest_figures(backtest_input, (), ())
        if start >= prefix_size
    }
    edits = [(match.start(), match.end()) for match in (*inline, *_CITATION.finditer(markdown))]
    figures = []
    used_fields = set()
    for figure in _displayed_figures(masked):
        marker = next((
            match for match in inline if match.start() >= figure.end
            and re.fullmatch(r"[ \t]*", markdown[figure.end:match.start()])
        ), None)
        candidates = visible
        field_ref = None
        if marker:
            used_fields.add(marker.start())
            field_ref = marker[1], marker[2]
            candidates = {marker[1]: evidence[marker[1]]} if marker[1] in evidence else {}
            visible.update(candidates)
            if not candidates:
                missing.add(marker[1])
        is_backtest = figure.start in backtest
        has_receipt = any(
            record.source == "backtest" and record.kind is EvidenceKind.COMPUTATION
            and record.execution_receipt is not None for record in candidates.values()
        )
        if is_backtest:
            candidates = {
                key: record for key, record in candidates.items()
                if not _unmatched_backtest_figures(backtest_input, (record.evidence_id,), (record,))
                or figure.start + prefix_size not in {
                    start for start, _ in _unmatched_backtest_figures(backtest_input, (record.evidence_id,), (record,))
                }
            }
        try:
            matches = iter(_bindings(masked, figure, candidates, field_ref, backtest=is_backtest, presented=presented))
            reference = next(matches, None)
            if next(matches, None) is not None:
                reference = None
        except (DecimalException, ValueError, RecursionError):
            reference = None
        removed = is_backtest and not has_receipt
        if removed:
            edits.append((figure.start, figure.end))
        figures.append(FigureCheck("" if removed else markdown[figure.start:figure.end], reference, removed))

    missing.update(match[1] for match in inline if match.start() not in used_fields)
    for start, end in sorted(edits, reverse=True):
        markdown = markdown[:start] + markdown[end:]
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
        presented: Field paths delivered to the lead. An empty path denotes
            the entire evidence value. Defaults to treating inputs as delivered.

    Returns:
        Checked paragraphs and type-checked proposed values.
    """
    paragraphs = []
    proposal_lines = []
    heading = ""
    in_gaps = has_gaps = False
    if presented is not None:
        evidence = {key: record for key, record in evidence.items() if presented.get(key)}
    for block, proposed in _blocks(text):
        if proposed:
            proposal_lines.extend(block.splitlines())
            continue
        if match := _HEADING.fullmatch(block):
            heading = block
            in_gaps = match[1].casefold() in _GAP_HEADINGS
        elif in_gaps:
            has_gaps |= any(
                line.strip(" -*.。").casefold() not in _NO_GAPS
                for line in block.splitlines() if line.strip()
            )
        paragraphs.append(_paragraph(block, evidence, port=heading, presented=presented))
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
