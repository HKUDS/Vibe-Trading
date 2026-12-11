"""Run a compiled Desk graph using the shared Swarm storage and event protocol."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, wait
from contextvars import Context, copy_context
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import ceil, inf
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import parse_qs, urlencode
from uuid import uuid4

import yaml
from jsonschema import Draft7Validator

from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse
from src.providers.llm import uses_responses_api
from src.providers.session_context import bind_llm_session_id, reset_llm_session_id
from src.swarm.models import (
    RunStatus, SwarmAgentSpec, SwarmEvent, SwarmRun, SwarmTask, TaskStatus,
    public_model_metadata, public_provider_metadata, public_reasoning_effort,
)
from src.swarm.node import UsageMeasure
from src.swarm.runtime import _RunUsage, register_active_run, unregister_active_run
from src.swarm.store import SwarmStore
from src.swarm.task_store import topological_layers
from src.tools.redaction import RESULT_SINK, redact_payload, redact_text, redact_tool_result

from .budget import BudgetPool, _BudgetExhausted
from .collection import _collection_outcome, _result_summary, _retry_after, _sample
from .compute import (
    _BACKTEST_CLAIM, _DRAWDOWN_ALIAS, _METRIC_FIELDS, _RATE_METRICS, _Computation, _execute as _execute_compute,
    _local as _compute_path,
    _unmatched_backtest_figures,
)
from .contracts import (
    DEFAULT_BUDGET_PROFILE,
    DEFAULT_DEBATE_ROUNDS,
    Allocation,
    ArtifactRef,
    BudgetProfile,
    Claim,
    DataRequirement,
    DebateOutcome,
    DebateSide,
    DebateSpeech,
    DeskDefinition,
    DeskNode,
    EvidenceKind,
    EvidenceProjection,
    EvidenceRecord,
    NodeGap,
    NodeKind,
    NodeResult,
    NodeStatus,
    NumericRole,
    ProposedKind,
    RefetchRequest,
    RefetchSelector,
    RoleCard,
    RoleMode,
    UsageRecord,
    validate_definition,
)
from .debate import run_debate
from .definitions import load_role_card
from .figures import (
    _count_scope, _displayed_figures, _evidence_figure, _exact_path, _field_refs, _market_price_units, _matching_evidence,
    _observed_date, _subject_name,
)
from .ledger import FileEvidenceLedger, _atomic_write_json, _computation_binding, _digest, _json_value, _trim_record, evidence_content_hash
from .model_client import (
    _RESEARCH_WORKSPACE_ARGS, _actual_token_ceiling, _correction_allowance, _error_detail, _execute_desk_tool,
    _measured_usage, _presented_evidence, _report_language,
    ProviderModelClient,
)
from .nodes import (
    COMPUTE_TOOLS, _RESEARCH_MODULES, CitedSegment, CitedText, ModelClient, ModelRequest, ModelResponse, ToolRefetchRequest,
    _ModelAdapterError, _OutputPortsError, _SegmentValidation, _prompt_record, build_prompt, model_tools, research_tools,
)
from .refetch import (
    DEFAULT_REFETCH_LIMITS, _FROZEN_SCOPED_TOOLS, _SCOPED_TOOLS, _replay_available_at, _scoped_arguments, _scoped_payload,
    InjectedRefetchBatch, RefetchController, RefetchLimits,
)

if TYPE_CHECKING:
    from src.agent.tools import ToolRegistry

InitialFetcher = Callable[
    [DataRequirement, Mapping[str, str], datetime, frozenset[str]], tuple[EvidenceRecord, ...] | None,
]
RefetchFetcher = Callable[[RefetchRequest, frozenset[str]], InjectedRefetchBatch | tuple[()]]
_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
_POLL_SECONDS = 0.1
_CALCULATION_FILES = {"metrics_json": "metrics.json", "compute_script": "compute.py"}
_BACKTEST_UNITS = dict.fromkeys(_RATE_METRICS, "ratio")
_INLINE_CITATION = re.compile(r"\[evidence:[^\]\n]*(?:\]|$)", re.M)
_UNAUTHORIZED = "Tool is not authorized for this need"
_INVALID_SCHEMA = "Tool arguments are outside the declared schema"
_FROZEN_GAP_PREFIX = "Frozen coverage missing for "
_CITATION_PARAMETERS = (
    "symbol", "symbols", "ticker", "code", "codes", "series_id", "start_date", "end_date", "start", "end",
    "interval", "period", "freq", "days", "expiration", "as_of", "market",
)


class _Cancelled(Exception):
    pass


class _DeskRunUsage(_RunUsage):
    def persist_terminal(self, finalize: Callable[[SwarmRun], None]) -> None:
        with self._lock:
            self.store.update_run(self.run, finalize=finalize)
            self._finalized = True


class DeskInputError(ValueError):
    """Signal a rejected Desk launch input with a stable, safe error code.

    Args:
        message: Safe explanation that omits rejected names and values.
    """

    code = "desk_undeclared_user_vars"


class _ToolRefetchController(RefetchController):
    """Retain selector admission and deduplicate the actual production requests."""

    def __init__(self, *args, validate_tool, frozen, **kwargs):
        super().__init__(*args, **kwargs)
        self._validate_tool = validate_tool
        self._frozen = frozen

    def _admit(self, request: RefetchRequest):
        if not isinstance(request, ToolRefetchRequest):
            raise ValueError("Production refetch requires concrete tool arguments")
        request, fetch = super()._admit(request)
        need = next(
            need for need in self._nodes[request.node_id].data_requirements
            if (need.need_id, need.port) == (request.need_id, request.port)
        )
        arguments = dict(request.arguments)
        if error := self._validate_tool(
            need.tool_name, arguments, need=need, allowed=frozenset(fetch.tools), frozen=self._frozen,
        ):
            raise ValueError(error)
        arguments = _scoped_arguments(need.tool_name, arguments, request.selector, frozen=self._frozen)
        request = replace(request, arguments=arguments)
        return request, replace(fetch, fetch_id=_digest([fetch.fetch_id, arguments]))


def _frozen_page(name: str, payload: Mapping) -> Mapping | None:
    key = {"get_market_data": "_paging", "get_sec_filings": "paging"}.get(name)
    if key is None or key not in payload:
        return None
    page = payload[key]
    if name == "get_market_data":
        returned = sum(len(rows) for symbol, rows in payload.items() if not symbol.startswith("_"))
    else:
        data = payload["data"]
        returned = len(data["filings"] if "filings" in data else data["excerpts"])
    if not isinstance(page, Mapping) or page.get("returned") != returned:
        raise ValueError("Frozen page counts differ from the returned rows")
    return page


@dataclass(slots=True)
class _CollectionPages:
    tool: str
    need_id: str
    arguments: dict
    total: int
    ranges: list[tuple[int, int]] = field(default_factory=list)
    received: int = 0
    contiguous: int = 0

    def add(self, page: Mapping, *, offset: int) -> None:
        start, returned, total = (page[key] for key in ("offset", "returned", "total"))
        if any(type(value) is not int for value in (start, returned, total)):
            raise ValueError("Invalid frozen page counts")
        end = start + returned
        if (
            start != offset or total != self.total or not 0 <= start < end <= total
            or page.get("next_offset") != (end if end < total else None)
        ):
            raise ValueError("Invalid frozen page bounds")
        merged = []
        for lower, upper in sorted([*self.ranges, (start, end)]):
            if merged and lower <= merged[-1][1]:
                merged[-1] = merged[-1][0], max(upper, merged[-1][1])
            else:
                merged.append((lower, upper))
        self.ranges = merged
        self.received = sum(upper - lower for lower, upper in merged)
        self.contiguous = merged[0][1] if merged[0][0] == 0 else 0

    @property
    def complete(self) -> bool:
        return self.contiguous == self.total

    def progress(self) -> dict:
        return {
            "tool": self.tool, "need_id": self.need_id, "arguments": self.arguments,
            "received": self.received, "remaining": self.total - self.received,
            "next_offset": None if self.complete else self.contiguous,
        }


def _observed_at(payload: object) -> datetime | None:
    if not isinstance(payload, dict):
        return None
    for key in ("observed_at", "trade_date", "date", "timestamp", "as_of"):
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            continue
        if stamp.utcoffset() is not None:
            return stamp
        if len(value) == 10:
            return stamp.replace(tzinfo=timezone.utc)
    items = payload.get("data")
    return _observed_at(items) if isinstance(items, dict) else None


@dataclass(slots=True)
class _Step:
    outputs: dict[str, CitedText] = field(default_factory=dict)
    claims: tuple[Claim, ...] = ()
    gaps: list[NodeGap] = field(default_factory=list)
    snapshot_id: str | None = None
    debate: DebateOutcome | None = None
    budget_exhausted: bool = False
    files: tuple[ArtifactRef, ...] = ()
    unverified_segments: int = 0


@dataclass(frozen=True, slots=True)
class _Speaker:
    complete: Callable[..., DebateSpeech]
    context: Context = field(default_factory=copy_context)

    def speak(self, **kwargs) -> DebateSpeech:
        return self.context.copy().run(self.complete, **kwargs)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mode(card: RoleCard | None, name: str | None) -> RoleMode | None:
    if card is None or name is None:
        return None
    for mode in card.modes:
        if mode.name == name:
            return mode
    raise ValueError(f"Unknown pinned mode {name!r} on {card.role_id}")


def _budget_shape(request: ModelRequest) -> str:
    if request.side is not None:
        return "debate_opening" if request.round_number == 1 else "debate_rebuttal"
    return request.node.kind.value


def _overlay(base: Allocation, override: Allocation | None) -> Allocation:
    if override is None:
        return base
    return replace(base, **{name: value for name, value in asdict(override).items() if value is not None})


def _has_named_calculation(node: DeskNode) -> bool:
    return node.mode == "requested_calculation" and _CALCULATION_FILES.keys() <= {port.name for port in node.outputs}


def _figures_verified(segment: CitedSegment, records: Mapping[str, EvidenceRecord]) -> bool:
    text, refs = _field_refs(segment.text)
    figures = tuple(_displayed_figures(text))
    if len(refs) != len(figures):
        return False
    for figure, (key, field_ref) in zip(figures, refs):
        record = records.get(key) if key in segment.evidence_ids else None
        if record is None or record.kind is EvidenceKind.FAILURE:
            return False
        scalar = not isinstance(record.value, (Mapping, tuple, list))
        root = (record.field or "value",) if scalar else ()
        path = root if scalar and field_ref == root[0] else _exact_path(field_ref)
        if not path:
            return False
        evidence = _evidence_figure(
            {root[0]: record.value} if scalar else record.value, record.unit or record.currency, path,
            subject=_subject_name(record.subject), observed_on=_observed_date(record.observed_at),
            price_units=_market_price_units() if record.source == "get_market_data" else None,
            field_units=_BACKTEST_UNITS if record.kind is EvidenceKind.COMPUTATION and record.source == "backtest" else None,
        )
        if evidence is None or not _matching_evidence(text, figure, evidence):
            return False
    return True


def _proposal_instrument(records: Sequence[EvidenceRecord]) -> tuple[str, str] | None:
    instruments = set()
    for record in records:
        if record.kind is not EvidenceKind.OBSERVATION:
            continue
        provenance = record.value.get("_provenance", {}) if isinstance(record.value, Mapping) else {}
        if isinstance(provenance, Mapping) and provenance:
            instruments.update((symbol, item.get("quote_currency")) for symbol, item in provenance.items()
                               if isinstance(item, Mapping) and isinstance(item.get("quote_currency"), str))
        elif record.currency and _subject_name(record.subject):
            instruments.add((record.subject, record.currency))
    if len(instruments) == 1:
        symbol, currency = next(iter(instruments))
        if re.fullmatch(r"[A-Z]{3,5}", currency):
            return symbol, currency
    return None


def _accepted_proposals(segment: CitedSegment, currency: str | None) -> tuple:
    bounds = {ProposedKind.POSITION: 100, ProposedKind.SCORE: 10, ProposedKind.PROBABILITY: 100}
    return tuple(proposal for proposal in segment.proposed_values if (
        0 <= proposal.value <= bounds[proposal.kind] if proposal.kind in bounds
        else currency is not None and proposal.value > 0
    ))


def _checked(
    text: CitedText, projection: EvidenceProjection, *, checks: _SegmentValidation | None = None,
    location: str = "",
) -> CitedText:
    records = {record.evidence_id: record for record in projection.records}
    visible = set(records)
    presented = checks.presented_evidence_ids if checks and checks.presented_evidence_ids is not None else visible
    heading = ""
    table_header = ""
    segments = []
    for index, segment in enumerate(text.segments, 1):
        name = location if location and not location.startswith("outputs.") else f"{location} segment {index}"
        if not isinstance(segment.text, str) or not segment.text.strip():
            raise ValueError(f"{name.strip()} requires non-empty text")
        try:
            CitedText(segments=(segment,)).checked(visible)
            if (checks is not None and checks.require_observation_citations
                    and segment.role is NumericRole.OBSERVED and not segment.evidence_ids
                    and next(_displayed_figures(_field_refs(segment.text)[0]), None) is not None):
                raise ValueError("numeric output segment requires its own evidence citation")
        except ValueError as exc:
            if checks is None:
                raise
            checks.reject(name, str(exc))
            segment = replace(
                segment, text=_INLINE_CITATION.sub("", segment.text).strip(),
                evidence_ids=tuple(key for key in segment.evidence_ids if key in visible),
            )
            if segment.role is NumericRole.COUNT and (len(segment.evidence_ids) != 1 or segment.list_path is None):
                segment = replace(segment, role=NumericRole.OBSERVED, list_path=None)
        lines = []
        removed = False
        for line in segment.text.split("\n"):
            if line.startswith("ref:"):
                lines.append(line)
                continue
            if line.lstrip().startswith("#"):
                heading = "# Backtest\n" if _BACKTEST_CLAIM.search(line) or _DRAWDOWN_ALIAS.search(line) else ""
                table_header = ""
            if not line.lstrip().startswith("|"):
                table_header = ""
            # Some supported receipt fields (such as Sortino and win rate)
            # do not carry the word "backtest" on the metric's own line.
            metric = any(pattern.search(line) for pattern, _ in _METRIC_FIELDS)
            prefix = (heading or ("# Backtest\n" if metric else "")) + table_header
            unmatched = _unmatched_backtest_figures(
                prefix + line,
                segment.evidence_ids, projection.records,
            )
            if line.lstrip().startswith("|") and metric and not tuple(_displayed_figures(line)):
                table_header = line + "\n"
            if unmatched:
                reason = "Backtest numbers must match cited, executed computation metrics"
                if checks is None:
                    raise ValueError(reason)
                checks.reject(name, reason)
                for start, end in reversed(unmatched):
                    if start >= len(prefix):
                        line = line[:start - len(prefix)] + line[end - len(prefix):]
                removed = True
            lines.append(line.rstrip())
        if removed:
            segment = replace(
                segment, text="\n".join(lines).rstrip() + f"\n\n**{checks.backtest_label}**",
                role=NumericRole.OBSERVED, proposed_values=(), list_path=None,
            )
        if not segment.text.strip():
            raise ValueError(f"{name.strip()} requires non-empty text after stripping inline citations")
        unverified = (segment.unverified or bool(checks and name in checks.issues)
                      or not presented.issuperset(segment.evidence_ids))
        evidence = {key: records[key] for key in segment.evidence_ids if key in presented}
        if segment.role is NumericRole.COUNT:
            record = evidence.get(segment.evidence_ids[0])
            unverified |= (record is None or record.kind is EvidenceKind.FAILURE
                           or _count_scope(segment.text, record.value, segment.list_path) is None)
        else:
            unverified |= not _figures_verified(segment, evidence)
        instrument = (
            _proposal_instrument(tuple(evidence.values()))
            if segment.proposed_values and presented.issuperset(segment.evidence_ids) else None
        )
        proposals = _accepted_proposals(segment, instrument[1] if instrument else None)
        segments.append(replace(segment, proposed_values=proposals,
                                unverified=unverified or proposals != segment.proposed_values))
    return CitedText(segments=tuple(segments))


def _citation_parameters(arguments: Mapping) -> dict[str, str]:
    summary = {}
    for key in _CITATION_PARAMETERS:
        value = arguments.get(key)
        if key == "days" and type(value) is int:
            value = str(value)
        values = value if isinstance(value, (list, tuple)) else (value,)
        if values and all(isinstance(item, str) and re.fullmatch(r"[\w.,^:/+ -]{1,80}", item) for item in values[:8]):
            summary[key] = ", ".join(values[:8]) + (" …" if len(values) > 8 else "")
    return summary


def _evidence_parameters(record: EvidenceRecord) -> str:
    query = parse_qs(record.locator.partition("?")[2]) if record.locator.startswith("tool:") else {}
    if any(key in query for key in _CITATION_PARAMETERS):
        return ", ".join(f"{key}={query[key][0]}" for key in _CITATION_PARAMETERS if key in query)
    # Historical locators contain hashes. Use only metadata present in their sealed results.
    result = record.value
    if isinstance(result, Mapping):
        coverage = result.get("_coverage")
        if isinstance(coverage, Mapping):
            intervals = [
                f"{symbol} {' … '.join(str(entry[key]) for key in ('requested_start', 'requested_end') if entry.get(key))}"
                .strip()
                for symbol, entry in coverage.items() if isinstance(entry, Mapping)
            ]
            if intervals:
                return ", ".join(intervals)
        params = _citation_parameters(result)
        data = result.get("data")
        if isinstance(data, Mapping):
            params.update({key: value for key, value in _citation_parameters(data).items() if key not in params})
        if params:
            return ", ".join(f"{key}={value}" for key, value in params.items())
    return record.subject


def _markdown_text(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>])", r"\\\1", " ".join(value.split()))


def _model_markdown(text: str) -> str:
    # A reader can drop HTML after the parser has already consumed the block.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    opener = None
    html_opener = re.compile(r"<(?=[!?/]|[A-Za-z][A-Za-z0-9-]*(?:[\s/>]|$))")

    def escape_blocks(line: str) -> str:
        # Numeric link definitions could rebind the report's citation labels.
        return re.sub(r"(?<!\\)\[(\d+)](?=:)", r"\\[\1]", html_opener.sub("&lt;", line))

    for index, line in enumerate(lines):
        fence = re.match(r"^(\x60{3,}|~{3,})(.*)$", line)
        if opener is not None:
            delimiter = opener[1]
            if fence and fence[1].startswith(delimiter) and not fence[2].strip():
                opener = None
            continue
        if fence and (fence[1][0] != '`' or '`' not in fence[2]):
            opener = index, fence[1]
            continue
        lines[index] = re.sub(r"^( {1,3})(?=[`~]{3})", r"\1\\", line)
        lines[index] = escape_blocks(lines[index])
    if opener is not None:
        for index in range(opener[0], len(lines)):
            lines[index] = re.sub(r"^( {0,3})(?=[`~]{3})", r"\1\\", lines[index])
            lines[index] = escape_blocks(lines[index])
    return "\n".join(lines)


def _report_labels(language: str) -> dict[str, str]:
    path = Path(__file__).with_name("desk.yaml")
    labels = yaml.safe_load(path.read_text(encoding="utf-8"))["report_labels"]
    language = language.casefold()
    return {
        **{key: choices.get(language, choices["en"]) for key, choices in labels.items()},
        "suggested_values": "建议值" if language == "zh-cn" else "Suggested values",
    }


class _ReportCitations:
    def __init__(self, projection: EvidenceProjection, labels: Mapping[str, str]) -> None:
        self.records = {record.evidence_id: record for record in projection.records}
        self.labels = labels
        self.numbers: dict[str, int] = {}
        self.proposals: list[str] = []
        self.unverified_segments = 0

    def render(self, value: CitedText, *, verbatim: bool = False) -> str:
        return "\n\n".join(self._render_segment(segment, verbatim=verbatim) for segment in value.segments)

    def _render_segment(self, segment: CitedSegment, *, verbatim: bool) -> str:
        keys = tuple(dict.fromkeys(key for key in segment.evidence_ids if key in self.records))
        suffix = []
        unverified = segment.unverified or len(keys) != len(set(segment.evidence_ids))
        text = segment.text.rstrip() if verbatim else _model_markdown(_field_refs(segment.text)[0])
        if segment.role is NumericRole.COUNT:
            record = self.records[keys[0]] if len(keys) == 1 else None
            scope = _count_scope(segment.text, record.value, segment.list_path) if record and record.kind is not EvidenceKind.FAILURE else None
            if not unverified and scope is not None:
                count, complete = scope
                path = ".".join(segment.list_path) or record.field or record.subject
                text = self.labels["count_total" if complete else "count_page"].format(
                    count=count, path=_markdown_text(path),
                )
        elif segment.role is not NumericRole.OBSERVED:
            suffix.append(f"**{self.labels[segment.role]}**")
        if segment.proposed_values:
            instrument = _proposal_instrument(tuple(self.records[key] for key in keys))
            for proposal in segment.proposed_values:
                kind = proposal.kind
                value = proposal.value
                if kind is ProposedKind.POSITION:
                    shown = f"{value}% NAV"
                elif kind is ProposedKind.SCORE:
                    shown = f"{value}/10"
                elif kind is ProposedKind.PROBABILITY:
                    shown = f"{value}%" if value > 1 else str(value)
                elif instrument is not None:
                    symbol, currency = instrument
                    shown = f"{_markdown_text(symbol)} · {value} {currency}"
                else:
                    continue
                self.proposals.append(f"- {kind.value} — {shown}")
        if unverified:
            self.unverified_segments += 1
            suffix.insert(0, f"**{self.labels['unverified']}**")
        suffix.extend(f"[{self.numbers.setdefault(key, len(self.numbers) + 1)}]" for key in keys)
        last_line = text.split("\n")[-1].lstrip()
        separator = (
            "\n\n<!-- desk-verification -->\n\n" if unverified else
            "\n\n" if last_line.startswith(('`' * 3, "~~~", "|")) else " "
        )
        return text + (separator + " ".join(suffix) if suffix else "")

    def suggested_values(self) -> str:
        """Render the decision fields collected while rendering the report."""
        if not self.proposals:
            return ""
        return f"## {self.labels['suggested_values']}\n\n" + "\n".join(dict.fromkeys(self.proposals))

    def footer(self) -> str:
        rows = []
        for key, number in self.numbers.items():
            record = self.records[key]
            delimiter = "`" * (max((len(run) for run in re.findall(r"`+", key)), default=0) + 1)
            code = f" {key} " if "`" in key or key != key.strip() else key
            rows.append(
                f"- [{number}] {_markdown_text(record.source)} · {_markdown_text(_evidence_parameters(record))} "
                f"· {record.retrieved_at.isoformat()} · {delimiter}{code}{delimiter}"
            )
        return f"<!-- desk-evidence -->\n\n## {self.labels['evidence']}\n\n" + "\n".join(rows) if rows else ""


def _checked_outputs(
    node: DeskNode, response: ModelResponse, projection: EvidenceProjection, checks: _SegmentValidation | None = None,
) -> dict[str, CitedText]:
    if set(response.outputs) - {port.name for port in node.outputs}:
        raise ValueError("Model returned an undeclared output port")
    computed = _CALCULATION_FILES if _has_named_calculation(node) else ()
    outputs = {}
    for name, output in response.outputs.items():
        if name not in computed:
            try:
                outputs[name] = _checked(output, projection, checks=checks, location=f"outputs.{name}")
            except ValueError as exc:
                raise _OutputPortsError(str(exc), (name,)) from exc
    return outputs


def _claims(
    claims: tuple[Claim, ...], projection: EvidenceProjection, checks: _SegmentValidation | None = None,
) -> tuple[Claim, ...]:
    if any(
        not isinstance(claim.claim_id, str) or not claim.claim_id.strip() or redact_text(claim.claim_id) != claim.claim_id
        for claim in claims
    ):
        raise ValueError("claim requires a non-empty ID")
    if len({claim.claim_id for claim in claims}) != len(claims):
        raise ValueError("duplicate claim ID")
    checked = []
    for index, claim in enumerate(claims, 1):
        location = f"claims[{index}]"
        if not claim.evidence_ids:
            if checks is None:
                raise ValueError("claim requires evidence")
            checks.reject(location, "claim requires evidence")
        segment = _checked(
            CitedText(segments=(_speech_segment(claim),)), projection, checks=checks, location=location,
        ).segments[0]
        reversal = _checked(
            CitedText(text=claim.reversal_condition, evidence_ids=claim.evidence_ids),
            projection, checks=checks, location=location,
        ).segments[0]
        checked.append(replace(
            claim, text=redact_text(segment.text), reversal_condition=redact_text(reversal.text),
            role=segment.role, proposed_values=segment.proposed_values, list_path=segment.list_path,
            evidence_ids=segment.evidence_ids, unverified=segment.unverified or reversal.unverified,
        ))
    return tuple(checked)


def _speech_segment(speech) -> CitedSegment:
    return CitedSegment(
        text=speech.text, evidence_ids=speech.evidence_ids, role=speech.role,
        list_path=speech.list_path, proposed_values=speech.proposed_values, unverified=speech.unverified,
    )


def _checked_speech(
    speech: DebateSpeech, projection: EvidenceProjection, checks: _SegmentValidation | None = None,
) -> DebateSpeech:
    claims = _claims(speech.claims, projection, checks)
    replies = []
    for index, rebuttal in enumerate(speech.rebuttals, 1):
        target = rebuttal.target_claim_id
        if isinstance(target, str) and redact_text(target) != target:
            raise ValueError("Rebuttal target contains an unsafe reference")
        segment = _checked(
            CitedText(segments=(_speech_segment(rebuttal),)), projection,
            checks=checks, location=f"rebuttals[{index}]",
        ).segments[0]
        replies.append(replace(
            rebuttal, text=redact_text(segment.text), role=segment.role, proposed_values=segment.proposed_values,
            list_path=segment.list_path, evidence_ids=segment.evidence_ids, unverified=segment.unverified,
        ))
    return replace(
        speech, claims=claims, rebuttals=tuple(replies),
        refetch=replace(speech.refetch, reason=redact_text(speech.refetch.reason)) if speech.refetch else None,
    )


def _validate_speech(
    speech: DebateSpeech | None, request: ModelRequest, checks: _SegmentValidation,
) -> DebateSpeech:
    if speech is None:
        raise ValueError("Missing speech")
    if request.round_number == 1:
        if not speech.claims or speech.rebuttals:
            raise ValueError("Opening must contain claims and no rebuttals")
    else:
        targets = [reply.target_claim_id for reply in speech.rebuttals]
        opponents = {claim.claim_id for claim in request.opponent_claims}
        if (
            speech.claims or speech.refetch or len(targets) != len(opponents)
            or any(not isinstance(target, str) for target in targets) or set(targets) != opponents
        ):
            raise ValueError("Rebuttal must address each sealed opponent claim exactly once")
    return _checked_speech(speech, request.projection, checks)


def _frozen_admission(as_of, model_client, initial_fetch, refetch_fetch) -> tuple[bool, bool]:
    collect = as_of is not None and initial_fetch is None
    refetch = as_of is not None and refetch_fetch is None
    replay = model_client.frozen_replay if isinstance(model_client, ProviderModelClient) else None
    if (collect or refetch) and (replay is None or replay.as_of != as_of):
        raise ValueError("Historical Desk runs require frozen collectors or cutoff-matched replay. Live research tools are disabled.")
    return collect, refetch


def run_desk(
    definition: DeskDefinition,
    *,
    variables: Mapping[str, str],
    store: SwarmStore,
    registry: ToolRegistry,
    initial_fetch: InitialFetcher | None = None,
    refetch_fetch: RefetchFetcher | None = None,
    model_client: ModelClient,
    profile: BudgetProfile = DEFAULT_BUDGET_PROFILE,
    refetch_limits: RefetchLimits = DEFAULT_REFETCH_LIMITS,
    language: str | None = None,
    session_id: str | None = None,
    preset_name: str | None = None,
    preview: bool = True,
    background: bool = False,
    live_callback: Callable[[SwarmEvent], None] | None = None,
    record_usage: Callable[[dict], None] | None = None,
    actual_token_limit: int | None = None,
) -> SwarmRun:
    """Execute a Desk run and publish its streamed state to disk.

    Args:
        definition: Compiled graph and pinned role references.
        variables: Resolved string inputs for the template.
        store: Shared Swarm run storage.
        registry: Currently authorized local tools and deny policy.
        initial_fetch: Optional injected collector. A callback result of None
            defers the need until a downstream node has more information.
        refetch_fetch: Optional injected collector returning timestamped rows
            and their selector field mappings, or an empty tuple for a miss.
        model_client: Adapter that estimates and executes model submissions.
        profile: Run and node-class budget limits.
        refetch_limits: Limits on late collection requests and results.
        language: Optional launch locale for model prose and report labels.
        session_id: Optional owning session for indexed cancellation.
        preset_name: Name supplied to the compatibility entry point.
        preview: Preview marker pinned to this run when it starts.
        background: Return a pending snapshot after starting the coordinator thread.
        live_callback: Optional receiver for events after persistence.
        record_usage: Optional sink for provider usage charged to the parent turn.
        actual_token_limit: Optional tighter provider ceiling on input plus output tokens,
            enforced against settled usage and in-flight provider estimates.

    Returns:
        The persisted pending or terminal snapshot, depending on background.

    Raises:
        ValueError: If the definition, the pinned roles, inputs, language, or budget are invalid.
        OSError: If the run cannot be persisted.
    """
    execution = _Execution(
        validate_definition(definition), variables, store, registry, initial_fetch, refetch_fetch,
        model_client, profile, refetch_limits, session_id, preset_name, preview,
        live_callback, record_usage, language, actual_token_limit=actual_token_limit,
    )
    return execution.start(background=background)


class _Execution:
    def __init__(
        self, definition: DeskDefinition, variables: Mapping[str, str], store: SwarmStore,
        registry: ToolRegistry, initial_fetch: InitialFetcher | None, refetch_fetch: RefetchFetcher | None,
        model_client: ModelClient, profile: BudgetProfile, refetch_limits: RefetchLimits, session_id: str | None,
        preset_name: str | None, preview: bool, live_callback: Callable[[SwarmEvent], None] | None,
        record_usage: Callable[[dict], None] | None, language: str | None = None,
        *, actual_token_limit: int | None = None,
    ) -> None:
        if actual_token_limit is not None and (type(actual_token_limit) is not int or actual_token_limit <= 0):
            raise ValueError("Desk actual token limit must be a positive integer")
        resolved = dict(variables)
        if resolved.keys() - {spec.name for spec in definition.variables}:
            raise DeskInputError("Desk user_vars contains undeclared inputs")
        for spec in definition.variables:
            if spec.name not in resolved and spec.default is not None:
                resolved[spec.name] = str(spec.default)
            if spec.required and not resolved.get(spec.name, "").strip():
                raise ValueError(f"Missing Desk input {spec.name!r}")
        resolved = redact_payload(resolved)
        self.variables = MappingProxyType(resolved)
        self.language = _report_language(language)
        self.language_fallback = language is not None and self.language.casefold() != language.casefold()
        self.report_labels = _report_labels(self.language)
        self.definition = definition
        self.nodes = {node.node_id: node for node in definition.nodes}
        self.cards: dict[str, RoleCard | None] = {}
        pinned: dict[str, RoleCard] = {}
        for node in definition.nodes:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", node.node_id):
                raise ValueError(f"Invalid Desk node ID {node.node_id!r}")
            card = None
            if node.role_ref is not None:
                role_id = node.role_ref.role_id
                if role_id not in pinned:
                    pinned[role_id] = load_role_card(role_id)
                card = pinned[role_id]
                if card.revision != node.role_ref.revision:
                    raise ValueError(f"Role revision changed for {role_id}")
                _mode(card, node.mode)
                for seat in node.parameters.seats:
                    _mode(card, seat.mode)
            self.cards[node.node_id] = card
        self.frozen_collection, self.frozen_refetch = _frozen_admission(
            definition.as_of, model_client, initial_fetch, refetch_fetch,
        )
        self.store = store
        self.registry = registry
        self.initial_fetch = initial_fetch
        self.refetch_fetch = refetch_fetch
        self.client = model_client
        if actual_token_limit is not None and not isinstance(model_client, ProviderModelClient):
            raise ValueError("Desk actual token limit requires provider accounting")
        if isinstance(model_client, ProviderModelClient):
            ceiling = _actual_token_ceiling(frozen=definition.as_of is not None)
            actual_token_limit = ceiling if actual_token_limit is None else min(ceiling, actual_token_limit)
        self.actual_token_limit = actual_token_limit
        self.actual_token_stop: str | None = None
        self.model_submissions: list[dict] = []
        self.call_budgets = (
            model_client._call_budgets
            if isinstance(model_client, ProviderModelClient) and profile is DEFAULT_BUDGET_PROFILE else {}
        )
        self.profile = replace(profile, run=_overlay(profile.run, definition.budget_override))
        started_at = datetime.now(timezone.utc)
        seconds = self.profile.run.seconds
        run_cutoff = datetime.max.replace(tzinfo=timezone.utc) if seconds is None else started_at + timedelta(seconds=seconds)
        self.as_of = definition.as_of or run_cutoff
        self.frozen_exclusions = (
            {item.need_id: item.reason for item in model_client.frozen_replay.exclusions}
            if self.frozen_collection else {}
        )
        self.admission = Lock()
        self.accounting_finalized = False
        self.accounting_error = False
        self.report_step: _Step | None = None
        self.report_completion: tuple[str, str, dict] | None = None
        self.cancel_closed = False
        self.preview = preview
        self.live_callback = live_callback
        self.cancelled = Event()
        self.collect = next(node for node in definition.nodes if node.kind is NodeKind.COLLECT)
        self.report = next(node for node in definition.nodes if node.kind is NodeKind.REPORT)
        self.frozen_rows = {
            spec: set() for spec in model_client.frozen_replay.coverage
        } if self.frozen_collection else {}
        if self.frozen_exclusions.keys() - {need.need_id for need in self.collect.data_requirements}:
            raise ValueError("Frozen exclusion is not bound to a declared collector need")
        if any(
            not any(need.need_id == spec.need_id and need.tool_name == spec.tool for need in self.collect.data_requirements)
            for spec in self.frozen_rows
        ):
            raise ValueError("Frozen coverage is not bound to a declared collector need")
        self.results: dict[str, NodeResult] = {}
        self.latest_computation: dict[str, tuple[EvidenceRecord, _Computation]] = {}
        self.market_inputs: dict[str, tuple[str, Mapping]] = {}
        self.deferred: dict[tuple[str, str | None], DataRequirement] = {}
        self.collection_notes: dict[str, str] = {}
        self.recovered_needs: set[str] = set()
        self.unverified_segments: int | None = None
        self.segment_degradations: list[dict] = []
        self.bindings = defaultdict(list)
        predecessors = defaultdict(list)
        self.successors = defaultdict(set)
        for edge in definition.edges:
            self.successors[edge.source].add(edge.target)
            if edge.binding is None:
                predecessors[edge.target].append(edge.source)
            else:
                self.bindings[edge.target].append(edge)

        tasks = []
        agents = []
        for node in definition.nodes:
            card = self.cards[node.node_id]
            tools = (
                sorted(self._research_domain(node.node_id)) if node.kind in (NodeKind.COLLECT, NodeKind.DEBATE)
                else sorted(model_tools(node, card, _mode(card, node.mode), registry))
            )
            agents.append(SwarmAgentSpec(
                id=node.node_id, role=card.name_en if card else node.kind.value,
                system_prompt="", tools=tools, max_retries=0,
            ))
            tasks.append(SwarmTask(
                id=node.node_id, agent_id=node.node_id, prompt_template="",
                depends_on=predecessors[node.node_id], tools=tools,
            ))
        self.state = SwarmRun(
            id=uuid4().hex, preset_name=preset_name or definition.definition_id,
            kind="desk", created_at=started_at.isoformat(),
            user_vars=resolved, tasks=tasks, agents=agents, session_id=session_id, prefetch_grounding=False,
        )
        if isinstance(self.client, ProviderModelClient):
            snapshot = self.client.snapshot
            self.state.provider = public_provider_metadata(snapshot.provider)
            self.state.model = public_model_metadata(snapshot.model)
            self.state.reasoning_effort = public_reasoning_effort(snapshot.options.langchain_reasoning_effort)
            self.state.use_responses_api = uses_responses_api(
                snapshot.provider, snapshot.options.langchain_use_responses_api,
                snapshot.options.vibe_trading_deepseek_adapter,
            )
        self.usage = _DeskRunUsage(self.state, self.store, record_usage)
        self.tasks = {task.id: task for task in self.state.tasks}
        self.layers = topological_layers(self.state.tasks)
        self.pool = BudgetPool(
            self.profile, node_kinds={key: node.kind for key, node in self.nodes.items()},
            node_limits={key: self._limit(self.nodes[key]) for layer in self.layers for key in layer},
        )
        self.run_dir = store.run_dir(self.state.id)
        self.desk_dir = self.run_dir / "desk"
        self.node_dir = self.desk_dir / "nodes"
        self.ledger = FileEvidenceLedger(self.desk_dir, as_of=self.as_of, node_grants=dict.fromkeys(self.nodes, True),
                                         enforce_row_cutoff=definition.as_of is not None)
        controller = _ToolRefetchController if refetch_fetch is None else RefetchController
        options = (
            {"validate_tool": self._tool_error, "frozen": self.frozen_refetch} if refetch_fetch is None else {}
        )
        self.refetch = controller(
            self.ledger, self._fetch_late, as_of=self.as_of, limits=refetch_limits, nodes=self.nodes,
            tool_domain=self._research_domain, report_node_id=self.report.node_id, **options,
        )

    def _research_domain(self, node_id: str) -> frozenset[str]:
        frozen = self.frozen_collection if node_id == self.collect.node_id else self.frozen_refetch
        if frozen:
            return frozenset(
                need.tool_name for need in self.nodes[node_id].data_requirements
                if need.tool_name in _RESEARCH_MODULES and self._fetch_schema(need.tool_name, frozen=True) is not None
            )
        return research_tools(self.nodes[node_id], self.registry)

    def _fetch_schema(self, name: str, *, frozen: bool) -> dict | None:
        if self.registry.policy.denies(name):
            return None
        tool = self.client._replay_tool(self.as_of, name) if frozen else self.registry.get(name)
        return None if tool is None else tool.parameters

    def _cancel(self) -> bool:
        with self.admission:
            if self.cancel_closed:
                return False
            self.cancelled.set()
            return True

    def _check_cancel(self) -> None:
        if self.cancelled.is_set() or self.store.cancel_requested(self.state.id):
            self.cancelled.set()
            raise _Cancelled

    def _event(self, kind: str, task_id: str | None = None, **data) -> None:
        event = SwarmEvent(
            type=kind, task_id=task_id, agent_id=task_id, timestamp=_now(), data=redact_payload(data, sink=RESULT_SINK),
        )
        self.store.append_event(self.state.id, event)
        if self.live_callback is not None:
            try:
                self.live_callback(event)
            except Exception as exc:
                _LOG.warning("Desk live event callback failed (%s)", redact_text(type(exc).__name__))

    def _heartbeat(self, stop: Event, interval: float) -> None:
        while not stop.wait(interval):
            self._event("run_heartbeat")

    def start(self, *, background: bool) -> SwarmRun:
        self.store.create_run(self.state)
        try:
            self.node_dir.mkdir(parents=True)
            definition = asdict(replace(self.definition, as_of=self.as_of))
            for spec in definition["variables"]:
                name, default = spec["name"], spec["default"]
                if default is not None:
                    spec["default"] = redact_payload({name: default})[name]
            definition = json.loads(json.dumps(definition, default=_json_value))
            _atomic_write_json(
                self.desk_dir / "definition.json",
                redact_payload(definition, sink=RESULT_SINK),
            )
            self._write_run_card()
            register_active_run(self.state.id, self.state.session_id or "", self._cancel)
            if background:
                pending = self.state.model_copy(deep=True)
                context = copy_context()
                Thread(target=context.run, args=(self._run,), name=f"desk-{pending.id}", daemon=True).start()
                return pending
        except Exception:
            unregister_active_run(self.state.id)
            self.state.status = RunStatus.failed
            self.state.completed_at = _now()
            self.usage.persist(final=True)
            raise
        return self._run()

    def _run(self) -> SwarmRun:
        session_token = bind_llm_session_id(self.state.session_id) if self.state.session_id is not None else None
        try:
            return self._execute()
        finally:
            if session_token is not None:
                reset_llm_session_id(session_token)

    def _execute(self) -> SwarmRun:
        stop_heartbeat = Event()
        heartbeat = None
        try:
            self.state.status = RunStatus.running
            self.usage.persist()
            self._event("run_started", preset=self.state.preset_name, kind_name=self.state.kind, preview=self.preview)
            interval = get_env_config().swarm.swarm_heartbeat_interval_s
            if interval > 0:
                heartbeat = Thread(
                    target=copy_context().run, args=(self._heartbeat, stop_heartbeat, interval), daemon=True,
                )
                heartbeat.start()
            for index, layer in enumerate(self.layers):
                self._check_cancel()
                self._event("layer_started", layer=index, tasks=layer)
                for node_id in layer:
                    self._check_cancel()
                    self._run_node(self.nodes[node_id])
            with self.admission:
                self._check_cancel()
                self.state.status = (
                    RunStatus.completed if all(not self._result_incomplete(result) for result in self.results.values())
                    else RunStatus.failed
                )
                self._persist_terminal(check_cancel=True)
        except _Cancelled:
            self.state.status = RunStatus.cancelled
            for task in self.state.tasks:
                if task.status in {TaskStatus.pending, TaskStatus.in_progress}:
                    task.status = TaskStatus.cancelled
                    task.completed_at = _now()
                    self._event("task_cancelled", task.id, status=task.status.value)
        except Exception as exc:
            _LOG.warning("Desk execution failed for run %s (%s)", self.state.id, redact_text(type(exc).__name__))
            self.state.status = RunStatus.failed
            for task in self.state.tasks:
                if task.status in {TaskStatus.pending, TaskStatus.in_progress}:
                    task.status = TaskStatus.failed
                    task.completed_at = _now()
                    task.error = "Desk could not persist or continue execution"
                    self._event("task_failed", task.id, error=task.error)
            self._event("run_error", error="Desk could not persist or continue execution")
        finally:
            stop_heartbeat.set()
            if heartbeat is not None:
                heartbeat.join()
            try:
                self.refetch.stop_pending()
            except OSError:
                _LOG.warning("Could not persist stopped refetches for run %s", self.state.id)

        try:
            with self.admission:
                if not self.accounting_finalized:
                    self.cancel_closed = True
                    self._persist_terminal()
            if self.report_completion is not None:
                kind, task_id, data = self.report_completion
                self._event(kind, task_id, **data)
            if self.accounting_error:
                self._event("run_error", error="Desk could not persist budget accounting")
            report_quality = {}
            self._write_run_card()
            if self.unverified_segments is not None:
                report_quality["unverified_segments"] = self.unverified_segments
            self._event(
                "run_completed", status=self.state.status.value, report_is_partial=self.state.report_is_partial,
                final_report=self.state.final_report, **report_quality,
            )
        finally:
            unregister_active_run(self.state.id)
        return self.state

    def _result_incomplete(self, result: NodeResult) -> bool:
        if result.status is NodeStatus.COMPLETE:
            return False
        return (
            result.node_id != self.collect.node_id or result.status is NodeStatus.BUDGET_EXHAUSTED
            or not result.gaps or any(
                not gap.declared and gap.need_id not in self.recovered_needs for gap in result.gaps
            )
        )

    def _persist_terminal(self, *, check_cancel: bool = False) -> None:
        try:
            self._write_accounting()
        except OSError:
            self.accounting_error = True
            if self.state.status is not RunStatus.cancelled:
                self.state.status = RunStatus.failed
        if check_cancel:
            self._check_cancel()
        self.cancel_closed = True
        self.state.completed_at = _now()
        self.state.report_is_partial = self.state.status is not RunStatus.completed
        self.usage.persist_terminal(self._publish_report)
        self.accounting_finalized = True

    def _publish_report(self, terminal: SwarmRun) -> None:
        step = self.report_step
        if step is None:
            return
        title, body = step.outputs["report_md"].text.split("\n\n", 1)
        label = self.report_labels["incomplete" if terminal.report_is_partial else "complete"]
        markdown = f"{title}\n\n**{label}**\n\n{body}"
        finalized = replace(step, outputs={"report_md": CitedText(text=markdown)})
        result = self._save_step(self.report, finalized)
        markdown = finalized.outputs["report_md"].text
        staged = self.run_dir / f".report-{uuid4().hex}.tmp"
        try:
            staged.write_text(markdown, encoding="utf-8")
            staged.replace(self.run_dir / "report.md")
        finally:
            staged.unlink(missing_ok=True)
        terminal.final_report = markdown
        next(task for task in terminal.tasks if task.id == self.report.node_id).summary = markdown
        self.results[self.report.node_id] = result

    def _release(self, key: str) -> None:
        with self.admission:
            self.pool.release(key)
            self._persist_late_accounting()

    def _persist_late_accounting(self) -> None:
        if self.accounting_finalized:
            try:
                self._write_accounting()
            except OSError:
                _LOG.warning("Could not persist late Desk accounting for run %s", self.state.id)

    def _write_run_card(self) -> None:
        card = {
            "preview": self.preview, "as_of": self.as_of, "language": self.language,
            "historical": self.definition.as_of is not None,
            "degraded_segments": len(self.segment_degradations),
            "segment_degradations": self.segment_degradations,
        }
        if self.language_fallback:
            card["language_fallback"] = "unsupported_locale"
        if self.unverified_segments is not None:
            card["unverified_segments"] = self.unverified_segments
        _atomic_write_json(self.desk_dir / "run_card.json", card)

    def _write_accounting(self) -> None:
        accounting = self.pool.summary()
        _atomic_write_json(self.desk_dir / "budget.summary.json", {
            "total": asdict(accounting.total),
            "settlements": [asdict(usage) for usage in accounting.settlements],
            "overruns": {key: asdict(value) for key, value in accounting.overruns.items()},
            "unfunded": {key: asdict(value) for key, value in accounting.unfunded.items()},
            "model_submissions": self.model_submissions,
            "actual_token_limit": self.actual_token_limit,
            "actual_token_stop": self.actual_token_stop,
            "pending_reservations": [
                {**asdict(reservation), "reserved_at": reserved_at, "status": "unknown"}
                for reserved_at, reservation in accounting.pending
            ],
        })

    def _run_node(self, node: DeskNode) -> None:
        task = self.tasks[node.node_id]
        task.status, task.started_at = TaskStatus.in_progress, _now()
        self.usage.persist()
        self._event("task_started", task.id)
        limit = self._limit(node)
        ends = monotonic() + limit.seconds if limit.seconds is not None else inf
        deadline = min(ends, self.pool.node_deadline(node.node_id))
        try:
            if node.kind is NodeKind.COLLECT:
                step = self._collect(node, deadline)
            elif node.kind is NodeKind.REPORT:
                step = self._report(node, deadline)
            else:
                step = self._research(node, deadline)
        except _BudgetExhausted as exc:
            step = _Step(gaps=[NodeGap(reason=str(exc) or "Research budget exhausted")], budget_exhausted=True)
        except TimeoutError:
            step = _Step(gaps=[NodeGap(reason="Node reached its deadline")], budget_exhausted=True)
        except _ModelAdapterError as exc:
            step = _Step(gaps=[NodeGap(reason=str(exc))])
        except (LookupError, PermissionError, ValueError) as exc:
            _LOG.warning("Invalid Desk inputs or result for node %s: %s", node.node_id, redact_text(exc)[:200])
            step = _Step(gaps=[NodeGap(reason="Could not validate node inputs or output")])

        delivered = node.kind is NodeKind.REPORT and "report_md" in step.outputs
        if not delivered:
            self._check_cancel()
        result = self._save_step(node, step, persist=not delivered)
        self.results[node.node_id] = result
        task.status = TaskStatus.completed if result.status is NodeStatus.COMPLETE or delivered else TaskStatus.failed
        if step.gaps:
            task.error = "; ".join(gap.reason for gap in step.gaps)
        task.completed_at = _now()
        task.worker_iterations = sum(usage.used.requests or 0 for usage in result.usage)
        task.artifacts = list(dict.fromkeys(ref.locator.split("#", 1)[0] for ref in result.artifacts))
        if delivered:
            self.report_step = step
            self.unverified_segments = step.unverified_segments
        # The report and final task status are published with the terminal run snapshot.
        if node.kind is not NodeKind.REPORT:
            self.usage.persist()
        event = f"task_{task.status.value}"
        data = {"status": task.status.value, "iterations": task.worker_iterations}
        if task.error:
            data["error"] = task.error
        if delivered:
            self.report_completion = (event, task.id, data)
        else:
            self._event(event, task.id, **data)

    def _limit(self, node: DeskNode) -> Allocation:
        base = {
            NodeKind.COLLECT: self.profile.collect_branch, NodeKind.ROLE: self.profile.role,
            NodeKind.CHAIR: self.profile.role, NodeKind.REVIEW: self.profile.review,
            NodeKind.DEBATE: self.profile.debate, NodeKind.REPORT: self.profile.report,
        }[node.kind]
        card = self.cards[node.node_id]
        card_budget = card.default_budget if card else None
        overrides = _overlay(card_budget or Allocation(), node.budget_override)
        limit = _overlay(base, overrides)
        if not self.call_budgets:
            return limit
        if node.kind is NodeKind.DEBATE and "debate_opening" in self.call_budgets:
            rounds = [self.call_budgets["debate_opening"]]
            if (node.parameters.rounds or DEFAULT_DEBATE_ROUNDS) == 2:
                rounds.append(self.call_budgets["debate_rebuttal"])
            seats = len(DebateSide)
            return _overlay(replace(
                base, tokens=seats * sum(item.speech_tokens for item in rounds),
                requests=seats * sum(item.speech_requests for item in rounds),
                seconds=sum(item.seconds or self.profile.debate_turn.seconds for item in rounds),
            ), overrides)
        call_budget = self.call_budgets.get(node.kind.value)
        if call_budget is not None:
            return _overlay(replace(
                limit, tokens=call_budget.tokens * limit.requests, seconds=call_budget.seconds or limit.seconds,
            ), overrides)
        return limit

    def _bounded(self, call: Callable[[], _T], deadline: float, *, undispatched: Callable[[], None] | None = None) -> _T:
        future: Future[_T] = Future()

        def invoke() -> None:
            if not future.set_running_or_notify_cancel():
                return
            try:
                try:
                    self._check_cancel()
                    if monotonic() >= deadline:
                        raise TimeoutError
                except (_Cancelled, TimeoutError):
                    if undispatched is not None:
                        undispatched()
                    raise
                future.set_result(call())
            except BaseException as exc:
                future.set_exception(exc)

        try:
            self._check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError
            Thread(target=copy_context().run, args=(invoke,), daemon=True).start()
            while True:
                self._check_cancel()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                done, _ = wait((future,), timeout=min(remaining, _POLL_SECONDS))
                if done:
                    self._check_cancel()
                    if monotonic() >= deadline:
                        raise TimeoutError
                    return future.result()
        finally:
            if future.cancel() and undispatched is not None:
                undispatched()

    def _collect(self, node: DeskNode, deadline: float) -> _Step:
        if self.initial_fetch is None:
            return self._plan_collection(node, deadline)
        step = _Step()
        records: dict[str, EvidenceRecord] = {}
        for need in node.data_requirements:
            tools = self._research_domain(node.node_id)
            if need.tool_name is not None and need.tool_name not in tools:
                if need.required:
                    step.gaps.append(NodeGap(reason=f"Collection tool disabled for {need.need_id}", need_id=need.need_id))
                continue
            try:
                offered = frozenset({need.tool_name}) if need.tool_name is not None else frozenset()
                batch = self._bounded(
                    lambda: self._fetch(node, lambda: self.initial_fetch(need, self.variables, self.as_of, offered)),
                    deadline,
                )
            except _Cancelled:
                raise
            except Exception:
                if need.required:
                    step.gaps.append(NodeGap(reason=f"Collection failed for {need.need_id}", need_id=need.need_id))
                continue
            if batch is None:
                if need.required:
                    self.deferred[(need.data_surface, need.tool_name)] = need
                continue

            consumers = {n.node_id for n in self.nodes.values() if n is not node and any(
                (item.data_surface, item.tool_name) == (need.data_surface, need.tool_name)
                for item in n.data_requirements
            )}
            found = False
            for record in batch:
                if evidence_content_hash(record) != record.content_hash:
                    raise ValueError("unsealed evidence from the collect fetcher")
                scoped = replace(record, visibility=record.visibility & self.nodes.keys())
                prior = records.get(record.evidence_id)
                if prior is not None:
                    if replace(prior, visibility=record.visibility, content_hash=record.content_hash) != record:
                        raise ValueError("conflicting initial evidence IDs")
                    scoped = replace(scoped, visibility=prior.visibility | scoped.visibility)
                records[record.evidence_id] = replace(scoped, content_hash=evidence_content_hash(scoped))
                found |= bool(
                    scoped.visibility & consumers
                    and scoped.kind is EvidenceKind.OBSERVATION and scoped.available_at is not None
                    and (self.definition.as_of is None or _trim_record(scoped, self.as_of) is not None)
                    and scoped.available_at <= self.as_of and (scoped.observed_at is None or scoped.observed_at <= self.as_of)
                )
            if need.required and not found:
                step.gaps.append(NodeGap(reason=f"Evidence missing for {need.need_id}", need_id=need.need_id))
        self._check_cancel()
        snapshot = self.ledger.publish(tuple(records.values()), parent_snapshot_id=None)
        step.snapshot_id = snapshot.snapshot_id
        step.outputs["snapshot"] = CitedText(text="See the evidence projection pinned to this invocation.")
        return step

    def _need_readers(self, need: DataRequirement) -> frozenset[str]:
        return frozenset(
            node.node_id for node in self.nodes.values() if any(
                (item.data_surface, item.tool_name) == (need.data_surface, need.tool_name)
                for item in node.data_requirements
            )
        ) | {self.report.node_id}

    def _tool_error(
        self, name: str, arguments: dict, *, need: DataRequirement | None, allowed: frozenset[str], frozen: bool = False,
    ) -> str | None:
        schema = self._fetch_schema(name, frozen=frozen) if name in allowed else None
        if need is None or need.tool_name != name or schema is None:
            return _UNAUTHORIZED
        if (
            arguments.keys() & _RESEARCH_WORKSPACE_ARGS
            or not Draft7Validator({**schema, "additionalProperties": False}).is_valid(arguments)
        ):
            return _INVALID_SCHEMA
        return None

    def _fetch_tool(
        self, name: str, arguments: dict, *, need: DataRequirement | None, allowed: frozenset[str],
        selector: RefetchSelector | None = None, frozen: bool = False,
    ) -> EvidenceRecord:
        error = self._tool_error(name, arguments, need=need, allowed=allowed, frozen=frozen)
        if error is not None:
            result = json.dumps({"status": "error", "error": error})
        elif frozen:
            try:
                result = self.client._execute_replay(self.as_of, name, arguments, strict_cutoff=True)
            except (LookupError, PermissionError, TypeError, ValueError):
                result = json.dumps({"status": "error", "error": "Frozen replay refused the request"})
        else:
            result = _execute_desk_tool(self.registry, name, arguments)
        return self._tool_record(name, arguments, need, result, selector=selector, frozen=frozen)

    def _tool_record(
        self, name: str, arguments: dict, need: DataRequirement | None, result: str,
        *, selector: RefetchSelector | None = None, frozen: bool = False,
    ) -> EvidenceRecord:
        safe_arguments = redact_payload(arguments)
        arguments_hash = _digest(safe_arguments)
        result = redact_tool_result(result, preserve_format=True)
        retrieved = datetime.now(timezone.utc)
        try:
            payload = json.loads(result)
            _digest(payload)
        except (TypeError, ValueError):
            payload = result
        payload, usable = _collection_outcome(
            name, payload, zero_articles=name == "get_stock_news" and need is not None and need.data_surface == "issuer.events",
        )
        if selector is not None and usable:
            payload = _scoped_payload(name, payload, selector, interval=arguments.get("interval"), frozen=frozen)
            usable = bool(payload)
            if not usable:
                payload = {"error": "Refetch returned no usable observations within the authorized scope"}
        available = retrieved
        observed = None if not usable else _observed_at(payload)
        if frozen and usable:
            try:
                available = observed = _replay_available_at(name, payload)
                if available > self.as_of:
                    raise ValueError("Frozen evidence is later than the run cutoff")
            except (AttributeError, TypeError, ValueError):
                payload, usable, observed, available = (
                    {"error": "Frozen observations lack valid row availability at the cutoff"}, False, None, None,
                )
        failed = not usable
        result_hash = sha256(result.encode("utf-8")).hexdigest()
        locator = urlencode({
            "args_sha256": arguments_hash, "result_sha256": result_hash, **_citation_parameters(safe_arguments),
        })
        record = EvidenceRecord(
            evidence_id=f"fetch:{uuid4().hex}", kind=EvidenceKind.FAILURE if failed else EvidenceKind.OBSERVATION,
            subject=need.data_surface if need else "unrecognized data need", source=name,
            locator=f"tool:{name}?{locator}",
            field=need.need_id if need else None, value=payload, retrieved_at=retrieved,
            available_at=available if usable or not frozen else None, observed_at=observed,
            visibility=self._need_readers(need) if need else frozenset({self.report.node_id}), content_hash="",
        )
        if not failed and name == "get_market_data" and isinstance(payload, dict):
            from src.tools.market_data_tool import _canonicalize_interval

            interval = _canonicalize_interval(str(arguments.get("interval", "1D")))
            if interval is not None:
                self.market_inputs[record.evidence_id] = (interval, payload)
        return replace(record, content_hash=evidence_content_hash(record))

    def _credit_frozen_rows(self, need_id: str, record: EvidenceRecord, interval: str | None) -> None:
        for spec, received in self.frozen_rows.items():
            if spec.need_id == need_id and spec.tool == record.source:
                received.update(spec.delivered(record.value, interval))

    def _missing_frozen_rows(self) -> list[tuple]:
        return [(spec, len(spec.rows) - len(received)) for spec, received in self.frozen_rows.items()
                if len(received) != len(spec.rows)]

    def _frozen_gaps(self) -> list[NodeGap]:
        return [
            NodeGap(need_id=spec.need_id, reason=(
                f"{_FROZEN_GAP_PREFIX}{spec.need_id}: {spec.symbol} {spec.selection}"
                + (f" {spec.start_date} to {spec.end_date}" if spec.start_date else "")
                + f" ({count}/{len(spec.rows)} rows not delivered)"
            ))
            for spec, count in self._missing_frozen_rows()
        ]

    def _plan_collection(self, node: DeskNode, deadline: float) -> _Step:
        offered = self._research_domain(node.node_id)
        frozen = self.frozen_collection
        frozen_needs = {spec.need_id for spec in self.frozen_rows}
        unavailable = {}
        needs = defaultdict(list)
        rows = []
        for need in node.data_requirements:
            declared = False
            if frozen:
                declared = need.need_id in self.frozen_exclusions
                if declared:
                    reason = (f"Unavailable in the frozen pack as of {self.as_of.isoformat()} for "
                              f"{need.need_id} ({need.data_surface}): {self.frozen_exclusions[need.need_id]}")
                elif need.tool_name not in self.client._replay_names(self.as_of):
                    reason = f"No frozen replay handler for {need.need_id} ({need.data_surface})"
                elif need.required and need.need_id not in frozen_needs:
                    reason = f"Frozen coverage unknown for {need.need_id} ({need.data_surface})"
                else:
                    reason = None
            else:
                reason = None
            if reason is not None:
                if need.required:
                    unavailable[need] = NodeGap(reason=reason, need_id=need.need_id, declared=declared)
                continue
            needs[need.need_id].append(need)
            rows.append({
                "need_id": need.need_id, "data_surface": need.data_surface, "tool_name": need.tool_name,
                "required": need.required, "nodes": sorted(self._need_readers(need) - {node.node_id, self.report.node_id}),
            })
        if frozen:
            offered &= {need.tool_name for matches in needs.values() for need in matches}
        records = []
        fulfilled = set()
        budget_exhausted = False
        evidence = {}
        new_evidence = {}
        feedback = {}
        rejected = set()
        completed_calls = {}
        paged_queries = {}
        cooldowns = {}
        round_number = 0
        required = {need for routes in needs.values() for need in routes if need.required}
        optional = {need for need in node.data_requirements if not need.required and need.tool_name in offered}
        attempted = set()
        previous_progress = (0, 0)

        def next_context() -> str | None:
            nonlocal round_number, previous_progress
            round_number += 1
            progress = len(fulfilled), len(attempted)
            pending = [query.progress() for query in paged_queries.values() if not query.complete]
            if not frozen and required <= fulfilled and (optional <= attempted or progress == previous_progress):
                return None
            missing = self._missing_frozen_rows()
            if self.frozen_rows and not missing and all(need in fulfilled or need.tool_name not in offered
                                                       for need in required):
                # Full pack coverage is conclusive. A new model turn cannot
                # supply needs outside the archive or extend its date window.
                return None
            if frozen and not new_evidence and not feedback and not pending:
                return None
            previous_progress = progress
            fresh = {item["evidence_id"] for item in new_evidence.values()}
            summaries = [item for item in evidence.values() if item["evidence_id"] not in fresh]
            summaries.extend(new_evidence.values())
            new_evidence.clear()
            return json.dumps({
                "covered_needs": sorted({need.need_id for need in fulfilled}),
                "evidence": summaries,
                "feedback": list(feedback.values()),
                **({"pending_pages": pending, "missing_coverage": [
                    {"need_id": spec.need_id, "query": spec.query(), "rows_remaining": count}
                    for spec, count in missing
                ]} if frozen else {}),
            }, ensure_ascii=False)

        def execute_page(name: str, arguments: dict) -> str:
            self._check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError
            args = dict(arguments)
            need_id = args.pop("need_id", None)
            routes = needs.get(need_id, ()) if isinstance(need_id, str) else ()
            matching = [need for need in routes if need.tool_name == name]
            need = matching[0] if len(matching) == 1 else routes[0] if len(routes) == 1 else None
            route = need.need_id if need else None
            error = self._tool_error(name, args, need=need, allowed=offered, frozen=frozen)

            def refuse(message: str, **details) -> str:
                # Buckets are limited to declared routes and one unknown route.
                reply = {"tool": name[:120], "need_id": route, "error": message, **details}
                feedback[route] = reply
                return json.dumps(reply, ensure_ascii=False)

            if error is not None:
                key = (name, route, error)
                repeated = key in rejected
                if not repeated:
                    rejected.add(key)
                    records.append(self._tool_record(
                        name, args, need, json.dumps({"status": "error", "error": error}), frozen=frozen,
                    ))
                expected = sorted({item.tool_name for item in routes if item.tool_name in offered})
                schema = self._fetch_schema(name, frozen=frozen) if name in expected else {}
                schema = schema or {}
                return refuse(
                    error, repeated=repeated, allowed_tools=expected or sorted(offered),
                    required_arguments=["need_id", *schema.get("required", ())],
                    allowed_arguments=["need_id", *sorted(schema.get("properties", {}).keys() - _RESEARCH_WORKSPACE_ARGS)],
                )
            key = (need, _digest(args))
            if key in completed_calls:
                return json.dumps(completed_calls[key], ensure_ascii=False)
            until, failed_round = cooldowns.get(name, (0, -1))
            now = monotonic()
            if now < until or failed_round == round_number:
                retry = max(0, ceil(until - now))
                self.collection_notes.setdefault(route, f"{name} was cooling down ({retry}s remaining)")
                return refuse("Tool cooling down", retry_after_seconds=retry)
            attempted.add(need)
            record = self._fetch(node, lambda: self._fetch_tool(name, args, need=need, allowed=offered, frozen=frozen))
            self._check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError
            if record.kind is EvidenceKind.FAILURE:
                records.append(record)
                payload = record.value
                message = payload.get("error", "Tool did not return usable evidence") if isinstance(payload, Mapping) else payload
                retry = _retry_after(payload)
                if retry is not None:
                    cooldowns[name] = (monotonic() + retry, round_number)
                    self.collection_notes[route] = f"{name} returned a cooldown ({ceil(retry)}s)"
                    return refuse(str(message)[:160], evidence_id=record.evidence_id, retry_after_seconds=ceil(retry))
                return refuse(str(message)[:160], evidence_id=record.evidence_id)
            summary = {
                "evidence_id": record.evidence_id, "tool": name, "need_id": route,
                "arguments": {key: _sample(value) for key, value in redact_payload(args).items()},
                **_result_summary(record.value),
            }
            query_key = key
            if frozen:
                try:
                    page = _frozen_page(name, record.value)
                    if page is not None:
                        query_args = {key: value for key, value in args.items() if key != "offset"}
                        query_key = need, _digest(query_args)
                        query = paged_queries.get(query_key)
                        if query is None:
                            query = _CollectionPages(name, route, query_args, page["total"])
                        query.add(page, offset=args.get("offset", 0))
                        paged_queries[query_key] = query
                        summary["page"] = query.progress()
                    if name == "get_sec_filings" and "filings" in record.value.get("data", {}):
                        summary["filings"] = [
                            {"form": row["form"], "accession_number": row["accession_number"]}
                            for row in record.value["data"]["filings"]
                        ]
                except (KeyError, TypeError, ValueError):
                    return refuse("Frozen replay returned invalid page metadata")
            records.append(record)
            self._credit_frozen_rows(route, record, args.get("interval"))
            evidence[need] = summary
            new_evidence[query_key] = summary
            completed_calls[key] = summary
            if (
                need is not None and record.kind is EvidenceKind.OBSERVATION and record.available_at <= self.as_of
                and (record.observed_at is None or record.observed_at <= self.as_of)
            ):
                complete = (
                    not any(spec.need_id == route for spec, _ in self._missing_frozen_rows())
                    if route in frozen_needs else
                    all(query.complete for (owner, _), query in paged_queries.items() if owner == need)
                )
                if complete:
                    fulfilled.add(need)
                else:
                    fulfilled.discard(need)
            if need in fulfilled:
                feedback.pop(route, None)
                self.collection_notes.pop(route, None)
            return json.dumps(summary, ensure_ascii=False)

        def execute_tool(name: str, arguments: dict) -> str:
            reply = execute_page(name, arguments)
            if not self.frozen_rows or arguments.get("offset", 0) != 0:
                return reply
            # A request for an entire registered selection delegates its page
            # traversal to the collector. Narrow or sampled queries keep their
            # own cursor and never authorize the remainder of the archive.
            args = {key: value for key, value in arguments.items() if key not in {"need_id", "offset"}}
            if not any(
                spec.tool == name and spec.need_id == arguments.get("need_id") and spec.query() == args
                for spec in self.frozen_rows
            ):
                return reply
            while (offset := json.loads(reply).get("page", {}).get("next_offset")) is not None:
                if offset <= arguments.get("offset", 0):
                    break
                arguments = {**arguments, "offset": offset}
                reply = execute_page(name, arguments)
            return reply

        planner_error = None
        if offered:
            prompt = json.dumps({
                "variables": dict(self.variables), "as_of": self.as_of, "needs": rows,
                **({"frozen_coverage": [
                    {"need_id": spec.need_id, "tool": spec.tool, "query": spec.query(), "rows": len(spec.rows)}
                    for spec in self.frozen_rows
                ]} if self.frozen_rows else {}),
            }, default=_json_value, ensure_ascii=False)
            projection = EvidenceProjection(
                snapshot_id="", version=0, as_of=self.as_of, projection_hash=_digest([]), records=(),
            )
            try:
                self._model(ModelRequest(
                    node=node, prompt=redact_text(prompt), tools=offered, projection=projection, inputs={},
                    language=self.language, historical=frozen, execute_tool=execute_tool, collection_context=next_context,
                ), deadline)
            except (_BudgetExhausted, TimeoutError):
                budget_exhausted = True
            except _ModelAdapterError as exc:
                planner_error = str(exc)

        self._check_cancel()
        snapshot = self.ledger.publish(tuple(records), parent_snapshot_id=None)
        gaps = self._frozen_gaps()
        if planner_error is not None:
            gaps.append(NodeGap(reason=planner_error))
        if budget_exhausted:
            gaps.append(NodeGap(reason="Collection reached its node budget"))
        for need in node.data_requirements:
            if need.need_id in frozen_needs:
                continue
            if need in unavailable:
                gaps.append(unavailable[need])
                continue
            if need in fulfilled or not (need.required or frozen and any(
                owner == need and not query.complete for (owner, _), query in paged_queries.items()
            )):
                continue
            if need.tool_name is None:
                reason = "No collection tool declared"
            elif need.tool_name not in offered:
                reason = "Collection tool disabled"
            else:
                reason = self.collection_notes.pop(need.need_id, "Evidence missing")
            gaps.append(NodeGap(reason=f"{reason} for {need.need_id} ({need.data_surface})", need_id=need.need_id))
        return _Step(
            outputs={"snapshot": CitedText(text="See the evidence projection pinned to this invocation.")},
            gaps=gaps, snapshot_id=snapshot.snapshot_id, budget_exhausted=budget_exhausted,
        )

    def _fetch(self, node: DeskNode, call: Callable[[], _T]) -> _T:
        self._check_cancel()
        started = monotonic()
        key = uuid4().hex
        allocation = Allocation(tokens=0, requests=0)
        if self.pool.reserve(node.node_id, allocation, reservation_id=key) is None:
            raise _BudgetExhausted
        batch = None
        measured = False
        try:
            batch = call()
            measured = True
            return batch
        finally:
            with self.admission:
                self.pool.settle(UsageRecord(
                    reservation_id=key, node_id=node.node_id,
                    used=replace(allocation, seconds=monotonic() - started),
                    io_requests=int(not measured or batch is not None),
                ))
                self._persist_late_accounting()

    def _fetch_late(self, request: RefetchRequest, tools: frozenset[str]) -> tuple[EvidenceRecord, ...]:
        if not tools.issubset(self._research_domain(request.node_id)):
            raise PermissionError("Refetch tool domain was revoked")
        if self.refetch_fetch is None:
            if not isinstance(request, ToolRefetchRequest):
                raise ValueError("Production refetch requires concrete tool arguments")
            need = next(
                need for need in self.nodes[request.node_id].data_requirements
                if need.need_id == request.need_id and need.port == request.port
            )
            if need.tool_name is None:
                raise ValueError("No research tool is declared for this need")
            record = self._fetch(self.collect, lambda: self._fetch_tool(
                need.tool_name, dict(request.arguments), need=need, allowed=tools, selector=request.selector,
                frozen=self.frozen_refetch,
            ))
            return (record,)
        batch = self._fetch(self.collect, lambda: self.refetch_fetch(request, tools))
        if batch == ():
            return ()
        if not isinstance(batch, InjectedRefetchBatch):
            raise ValueError("Injected refetch must return timestamped rows and selector field mappings")
        return batch._scope(request.selector)

    def _inputs(
        self, node: DeskNode, projection: EvidenceProjection,
    ) -> tuple[dict[str, tuple[CitedText, ...]], list[NodeGap], EvidenceProjection]:
        bound = defaultdict(list)
        gaps = []
        schemas = {port.name: port.schema for port in node.inputs}
        for edge in self.bindings[node.node_id]:
            binding = edge.binding
            result = self.results.get(edge.source)
            ref = next((ref for ref in result.artifacts if ref.port == binding.output_port), None) if result else None
            try:
                output = self._read_output(ref, schemas[binding.input_port]) if ref else None
                if output is not None and output.evidence_ids:
                    snapshot = self.ledger._grant_citations(ref, output.evidence_ids, node_id=node.node_id)
                    projection = self.ledger.project(snapshot.snapshot_id, node_id=node.node_id)
            except (LookupError, OSError, TypeError, ValueError):
                gaps.append(NodeGap(
                    port=binding.input_port, reason=f"Invalid artifact {edge.source}.{binding.output_port}",
                ))
                continue
            if output is not None and {record.evidence_id for record in projection.records}.issuperset(output.evidence_ids):
                bound[binding.input_port].append(output)
            elif binding.required:
                gaps.append(NodeGap(
                    port=binding.input_port, reason=f"Missing authorized {edge.source}.{binding.output_port}",
                ))
        return {name: tuple(values) for name, values in bound.items()}, gaps, projection

    def _read_output(self, ref: ArtifactRef, schema: str) -> CitedText:
        if ref.schema != schema or ref.revision != 1 or ref.snapshot_id is None:
            raise ValueError("Artifact schema or snapshot does not match the input")
        path = self.node_dir / f"{ref.node_id}.json"
        raw = json.loads(path.read_text(encoding="utf-8"))["outputs"][ref.port]
        if _digest(raw) != ref.content_hash:
            raise ValueError("Artifact hash mismatch")
        output = CitedText.from_payload(raw, stored=True)
        snapshot = self.ledger.get_snapshot(ref.snapshot_id)
        if not snapshot.evidence_ids.issuperset(output.evidence_ids):
            raise ValueError("Artifact cites evidence missing from its snapshot")
        return output

    def _request(
        self, node, projection, inputs, *, side=None, round_number=None, opponent_claims=(), gaps=(), refusals=(),
        refetch_continuation=False,
    ) -> ModelRequest:
        card = self.cards[node.node_id]
        seat = next((seat for seat in node.parameters.seats if seat.side is side), None)
        mode = _mode(card, seat.mode if seat and seat.mode is not None else node.mode)
        tools = model_tools(node, card, mode, self.registry)
        # The calibrated request gate covers the complete preview plus sealed claims.
        shape = "debate_opening" if round_number == 1 else "debate_rebuttal"
        token_limit = self.profile.debate_turn.tokens if side is not None and shape not in self.call_budgets else None
        live_bytes = None
        if token_limit is not None:
            opponent_bytes = len(json.dumps([asdict(claim) for claim in opponent_claims]).encode())
            live_bytes = max(0, token_limit // 4 - opponent_bytes)
        suffix = ""
        if isinstance(self.client, ProviderModelClient):
            collected = self.results.get(self.collect.node_id)
            frozen_evidence_ready = (
                self.frozen_collection and not refetch_continuation and projection.records
                and collected is not None and not self._result_incomplete(collected)
            )
            if frozen_evidence_ready:
                suffix += (
                    "\n\nThe frozen collector has already retrieved the available evidence for this task. "
                    "Prefer answering on the first turn from the supplied evidence and prior outputs. "
                    "Follow this instruction when a role method asks for fresh data. "
                    "Use tools only for a specific essential missing input and do not repeat collector queries. "
                    "State declared data gaps as limitations."
                )
                if node.kind is NodeKind.ROLE:
                    suffix += (
                        " Keep reasoning brief. Answer each listed output port with one concise finding or limitation."
                    )
                if side is not None:
                    suffix += (
                        " Deliver the opening in the claims array. Every entry must include claim_id, text, "
                        "evidence_ids and reversal_condition. Use at most three brief claims."
                        if round_number == 1 else
                        " Deliver a rebuttals array only. Include exactly one entry for each sealed opponent ID, "
                        "using stance and text to state the response. If no opponent claims are sealed, "
                        'return {"rebuttals": []}.'
                    )
            if node.kind is NodeKind.REVIEW:
                suffix += (
                    "\n\nUse one short paragraph or up to four short bullets per output port. "
                    "Keep only decision-relevant findings and cite the records they use."
                )
            if not any(
                record.kind is EvidenceKind.COMPUTATION and record.source == "backtest"
                and record.execution_receipt is not None for record in projection.records
            ):
                suffix += (
                    "\n\nNo executed backtest is visible. Omit quantitative simulation or strategy risk results. "
                    "Put evidence-backed observations and any qualitative note about the unexecuted backtest "
                    "in separate segments. Keep the latter free of figures and metric names. "
                    "For observed business growth, use the specific underlying metric, such as annual revenue growth."
                )
                if frozen_evidence_ready and node.kind is NodeKind.REVIEW:
                    suffix += (
                        " Give a concise qualitative risk review using the cited frozen observations. "
                        "Write one or two short, single-sentence segments per port. "
                        "Put each material finding in one port and omit scorecards and repeated arguments. "
                        "Use qualitative scenarios, risk ratings, and limits when supporting calculations are absent. "
                        "Give no proxy or hypothetical numbers for unmeasured metrics. "
                        "If mentioning the missing backtest, use its own segment with no figures or metric names."
                    )
        refetch_allowed = None
        if (
            isinstance(self.client, ProviderModelClient) and self.refetch_fetch is None
            and node.kind in {NodeKind.ROLE, NodeKind.REVIEW, NodeKind.CHAIR, NodeKind.DEBATE}
            and not refetch_continuation and (side is None or round_number == 1)
        ):
            domain = self._research_domain(node.node_id)
            scoped_tools = _FROZEN_SCOPED_TOOLS if self.frozen_refetch else _SCOPED_TOOLS
            excluded_routes = {
                (need.data_surface, need.tool_name) for need in self.collect.data_requirements
                if need.need_id in self.frozen_exclusions
            }
            routes = {}
            for need in node.data_requirements:
                routes.setdefault((need.need_id, need.port), set()).add((need.data_surface, need.tool_name))
            input_ports = {port.name for port in node.inputs}
            needs = [
                {"need_id": need.need_id, "port": need.port, "tool": need.tool_name}
                for need in node.data_requirements
                if need.port in input_ports and need.tool_name in domain & scoped_tools
                and len(routes[need.need_id, need.port]) == 1
                and (need.data_surface, need.tool_name) not in excluded_routes
            ]
            refetch_allowed = bool(needs)
            if needs:
                schemas = {}
                for name in sorted({need["tool"] for need in needs}):
                    params = self._fetch_schema(name, frozen=self.frozen_refetch)
                    properties = params["properties"].keys() - _RESEARCH_WORKSPACE_ARGS
                    required = set(params.get("required", ())) & properties
                    schemas[name] = {
                        "required": sorted(required),
                        "properties": {
                            key: {field: schema[field] for field in ("type", "enum", "items") if field in schema}
                            for key, schema in params["properties"].items() if key in properties
                        },
                    }
                suffix += "\n\n## Refetch routes\n" + json.dumps(
                    {
                        "needs": needs, "tools": schemas,
                        "scope": "Only these exact need_id and port pairs are eligible. Invented pairs are refused. "
                        "No refetch for declared gaps or for evidence already visible. "
                        f"Selectors after {self.as_of.isoformat()} are refused. "
                        "Use the tool's exact argument keys and types. Do not put need_id, port, or selector "
                        "inside arguments. Match selector.subjects to codes or series_id, and selector.start/end "
                        "with UTC offsets to the matching UTC calendar days in arguments.start_date/end_date (YYYY-MM-DD). "
                        "Name the returned data columns in selector.fields (e.g. close for market bars or value for macro). "
                        "Omit max_rows/limit in "
                        "arguments to derive the cap. Omit refetch if the visible evidence is sufficient."
                        + (" Frozen market windows use bar close time. For SEC select ticker and fields "
                           "such as accession_number for index rows or text for excerpts. "
                           "SEC time bounds apply to filing acceptance." if self.frozen_refetch else ""),
                    }, ensure_ascii=False, separators=(",", ":"),
                )
            else:
                suffix += (
                    "\n\nNo refetch routes are available for this role. Omit refetch. Use the visible evidence "
                    "and state remaining limitations qualitatively. A visible ID, ticker or ad hoc query is not a need ID."
                )
        if refusals:
            suffix += "\n\n## Refetch errors\n" + json.dumps(list(refusals), ensure_ascii=False)
        historical = self.definition.as_of is not None
        if historical:
            replay = self.client._replay_names(projection.as_of) if isinstance(self.client, ProviderModelClient) else set()
            tools &= COMPUTE_TOOLS.keys() | replay
        elif self.initial_fetch is None or self.refetch_fetch is None:
            tools -= self._research_domain(node.node_id)

        def prompt_for(evidence_bytes: int | None) -> str:
            return redact_text(build_prompt(
                node, card, mode, variables=self.variables, projection=projection, inputs=inputs, side=side,
                round_number=round_number, opponent_claims=opponent_claims, gaps=tuple(gaps),
                live_evidence_bytes=evidence_bytes,
            ) + suffix)

        request = ModelRequest(
            node=node, projection=projection, inputs=MappingProxyType(inputs.copy()),
            tools=tools, side=side, round_number=round_number, opponent_claims=opponent_claims,
            language=self.language, historical=historical, prompt=prompt_for(live_bytes),
            refetch_continuation=refetch_continuation,
            refetch_allowed=refetch_allowed,
            preview_prompt=prompt_for,
        )
        if not isinstance(self.client, ProviderModelClient):
            return request
        call_budget = self.call_budgets.get(_budget_shape(request))
        if not historical and not refetch_continuation and call_budget is None:
            return request
        limit = self.profile.debate_turn if side is not None else self._limit(node)
        if call_budget is not None:
            input_bytes = call_budget.input_bytes
        elif limit.tokens is not None:
            input_bytes = limit.tokens - self.client._output_limit(max(1, limit.tokens // 4))
        else:
            return request
        if refetch_continuation and side is None and limit.tokens is not None:
            summary = self.pool.summary().by_node.get(node.node_id)
            spent = sum(item.tokens or 0 for item in (summary.actual, summary.pending)) if summary else 0
            output = call_budget.output_tokens if call_budget else max(1, limit.tokens // 4)
            input_bytes = min(input_bytes, limit.tokens - spent - self.client._output_limit(output))
        if side is None or (call_budget and call_budget.speech_requests > 1):
            input_bytes = max(0, input_bytes - _correction_allowance(side is not None))
        if self.client._input_estimate(request) > input_bytes:
            # Only preview the ledger pages that fit the existing input gate.
            # Serialized JSON changes byte counts, so measure the final request.
            low, high = 0, input_bytes
            request = replace(request, prompt=prompt_for(low))
            while low <= high:
                middle = (low + high) // 2
                candidate = replace(request, prompt=prompt_for(middle))
                if self.client._input_estimate(candidate) <= input_bytes:
                    request = candidate
                    low = middle + 1
                else:
                    high = middle - 1
        return request

    def _compute_tool(
        self, request: ModelRequest, deadline: float, name: str, args: dict, issued: list[EvidenceProjection],
    ) -> str | None:
        if name not in COMPUTE_TOOLS:
            return None
        if name not in request.tools or self.registry.policy.denies(name):
            return json.dumps({"status": "error", "error": "Compute tool is not authorized for this node"})
        self._check_cancel()
        if monotonic() >= deadline:
            raise TimeoutError
        node = request.node
        projection = issued[-1] if issued else request.projection
        raw, result = self._fetch(node, lambda: _execute_compute(
            self.run_dir, node.node_id, self.registry, name, args, projection.records, self.as_of,
            market_inputs=self.market_inputs,
        ))
        if result is None:
            return raw
        with self.admission:
            self._check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError
            receipt_path = result.directory / "receipt.json"
            receipt = ArtifactRef(
                node_id=node.node_id, port="execution_receipt", schema="compute_receipt/v1", revision=1,
                locator=str(receipt_path.relative_to(self.run_dir.resolve())),
                snapshot_id=projection.snapshot_id, content_hash="",
            )
            recipients = {node.node_id}
            work = [node.node_id]
            while work:
                new = self.successors[work.pop()] - recipients
                recipients.update(new)
                work.extend(new)
            input_at = max((
                parent.available_at or parent.retrieved_at for parent in projection.records
                if parent.evidence_id in result.parent_ids
            ), default=self.as_of)
            record = EvidenceRecord(
                evidence_id=f"compute:{result.directory.name}", kind=EvidenceKind.COMPUTATION,
                subject=node.node_id, source=name, field=name, locator=receipt.locator,
                value=result.metrics, visibility=frozenset(recipients), parent_evidence_ids=result.parent_ids,
                retrieved_at=input_at, available_at=input_at, execution_receipt=receipt, content_hash="",
            )
            manifest = json.loads(receipt_path.read_text(encoding="utf-8"))
            manifest["evidence"] = _computation_binding(record, projection.snapshot_id)
            _atomic_write_json(receipt_path, manifest)
            receipt = replace(receipt, content_hash=sha256(receipt_path.read_bytes()).hexdigest())
            record = replace(record, execution_receipt=receipt)
            record = replace(record, content_hash=evidence_content_hash(record))
            if _has_named_calculation(node):
                for filename in _CALCULATION_FILES.values():
                    path = _compute_path(result.directory.parent.parent, filename)
                    path.write_bytes((result.directory / filename).read_bytes())
            snapshot = self.ledger._publish_computation(record)
            records = (*projection.records, record)
            issued.append(replace(
                projection, snapshot_id=snapshot.snapshot_id, version=snapshot.version, records=records,
                projection_hash=_digest({"as_of": projection.as_of, "records": [row.content_hash for row in records]}),
            ))
            self.latest_computation[node.node_id] = (record, result)
        return json.dumps({"evidence_id": record.evidence_id, **json.loads(raw)}, ensure_ascii=False)

    def _model(
        self, request: ModelRequest, deadline: float, *, issued: list[EvidenceProjection] | None = None,
    ) -> ModelResponse:
        if issued is None:
            issued = []
        node = request.node
        limit = self._limit(node)
        turn = self.profile.debate_turn if request.side is not None else limit
        shape = _budget_shape(request)
        call_budget = self.call_budgets.get(shape)
        submission_cap = None
        if call_budget is not None:
            submission_cap = call_budget.input_bytes + self.client._output_limit(call_budget.output_tokens)
            if request.side is not None:
                turn = Allocation(
                    tokens=call_budget.speech_tokens, requests=call_budget.speech_requests,
                    seconds=call_budget.seconds or turn.seconds,
                )
        if turn.seconds is not None and request.side is not None:
            deadline = min(deadline, monotonic() + turn.seconds)
        turn_tokens = turn_requests = 0
        if isinstance(self.client, ProviderModelClient):
            def remaining_input(output_tokens: int) -> int:
                caps = [call_budget.input_bytes] if call_budget is not None else []
                if turn.tokens is not None:
                    caps.append(turn.tokens - turn_tokens - output_tokens)
                if limit.tokens is not None:
                    summary = self.pool.summary().by_node.get(node.node_id)
                    spent = sum(item.tokens or 0 for item in (summary.actual, summary.pending)) if summary else 0
                    caps.append(limit.tokens - spent - output_tokens)
                return max(0, min(caps, default=inf))

            request = replace(
                request, remaining_input=remaining_input,
                tool_round_limit=call_budget.tool_rounds if call_budget is not None else None,
            )
        if request.side is not None and isinstance(self.client, ProviderModelClient):
            pinned = request

            def validate_speech(response: ModelResponse, checks: _SegmentValidation) -> ModelResponse:
                checks.backtest_label = self.report_labels["backtest_not_executed"]
                return replace(response, speech=_validate_speech(response.speech, pinned, checks))

            request = replace(request, validate_speech=validate_speech)
        elif isinstance(self.client, ProviderModelClient) and node.kind is not NodeKind.COLLECT and request.side is None:
            pinned = request

            def validate_result(response: ModelResponse, checks: _SegmentValidation) -> ModelResponse:
                checks.backtest_label = self.report_labels["backtest_not_executed"]
                if pinned.refetch_continuation and response.refetch is not None:
                    raise ValueError("Refetch continuation already used. Omit refetch and fill every output port.")
                if node.kind is NodeKind.REPORT:
                    report = response.outputs.get("report_md")
                    if report is None:
                        raise ValueError("Report response must provide report_md")
                    checked = _checked(report, pinned.projection, checks=checks, location="outputs.report_md")
                    return replace(response, outputs={"report_md": checked})
                projection = issued[-1] if issued else pinned.projection
                outputs = _checked_outputs(node, response, projection, checks)
                claims = _claims(response.claims, projection, checks)
                computed = _CALCULATION_FILES if _has_named_calculation(node) else {}
                missing = {port.name for port in node.outputs} - outputs.keys() - computed.keys()
                if missing and response.refetch is None and not checks.degrade:
                    ports = tuple(sorted(missing))
                    raise _OutputPortsError(f"Missing declared output ports: {', '.join(ports)}", ports)
                return replace(response, outputs=outputs, claims=claims)

            request = replace(request, validate_result=validate_result)
        presented = frozenset()

        def record_presentation(ids: frozenset[str]) -> None:
            nonlocal presented
            presented = ids

        if request.tools & COMPUTE_TOOLS.keys():
            def execute_computation(name: str, args: dict) -> str | None:
                result = self._compute_tool(request, deadline, name, args, issued)
                if result is not None and not isinstance(self.client, ProviderModelClient):
                    record_presentation(presented | _presented_evidence([{"role": "tool", "content": result}]))
                return result

            request = replace(request, execute_tool=execute_computation)
        request = replace(request, record_presentation=record_presentation)

        def reserve(estimate: Allocation, sample: dict | None = None) -> str:
            if estimate.tokens is None or estimate.requests != 1:
                raise ValueError("model estimate requires explicit tokens and exactly one request")
            with self.admission:
                self._check_cancel()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if (estimate.seconds or 0) > remaining:
                    raise _BudgetExhausted
                if sample is not None:
                    self.model_submissions.append(sample)
                if sample is not None and submission_cap is not None and estimate.tokens > submission_cap:
                    sample["status"] = "input_limit"
                    _LOG.info("Desk %s %s submission exceeds its input allowance", node.node_id, shape)
                    raise _BudgetExhausted
                accounting = self.pool.summary()
                summary = accounting.by_node.get(node.node_id)
                for name, charged in (("tokens", turn_tokens), ("requests", turn_requests)):
                    cap = getattr(turn, name)
                    requested = getattr(estimate, name)
                    if cap is not None and charged + requested > cap:
                        _LOG.info("Desk %s turn %s budget: charged=%s estimate=%s limit=%s",
                                  node.node_id, name, charged, requested, cap)
                        raise _BudgetExhausted
                    spent = sum((getattr(value, name) or 0) for value in (summary.pending, summary.actual)) if summary else 0
                    cap = getattr(limit, name)
                    if cap is not None and spent + requested > cap:
                        _LOG.info("Desk %s node %s budget: spent=%s estimate=%s limit=%s",
                                  node.node_id, name, spent, requested, cap)
                        raise _BudgetExhausted
                key = uuid4().hex
                if self.pool.reserve(
                    node.node_id, estimate, reservation_id=key, for_report=node.kind is NodeKind.REPORT,
                ) is None:
                    raise _BudgetExhausted
                if sample is not None:
                    sample.update(reservation_id=key, status="pending")
                    if self.actual_token_limit is not None:
                        charged = (accounting.total.actual.tokens or 0) + (accounting.total.pending.tokens or 0)
                        if charged + estimate.tokens > self.actual_token_limit:
                            self.pool.release(key)
                            sample["status"] = "actual_token_limit"
                            self.actual_token_stop = "Next provider reservation would exceed the actual token limit"
                            self.cancelled.set()
                            raise _Cancelled
                return key

        def settle(
            key: str, used: Allocation, raw: dict | None = None, usage: dict | None = None,
            sample: dict | None = None, finish_reason: str | None = None, status: str = "settled",
            token_source: str | None = None,
        ) -> None:
            nonlocal turn_tokens, turn_requests
            turn_tokens += used.tokens or 0
            turn_requests += used.requests or 0
            with self.admission:
                self.pool.settle(UsageRecord(
                    reservation_id=key, node_id=node.node_id, used=used,
                    token_source=token_source,
                ))
                if sample is not None:
                    sample.update(status=status, finish_reason=finish_reason, token_source=token_source)
                    if usage is not None:
                        sample.update(
                            provider_input_tokens=usage["input_tokens"], provider_output_tokens=usage["output_tokens"],
                        )
                if self.actual_token_limit is not None and (
                    self.pool.summary().total.actual.tokens or 0
                ) > self.actual_token_limit:
                    self.actual_token_stop = "Settled provider usage exceeded the actual token limit"
                    self.cancelled.set()
                self._persist_late_accounting()
                unfunded = self.pool.unfunded(key)
            if usage is not None:
                self.usage.record(node.node_id, UsageMeasure(
                    usage["input_tokens"], usage["output_tokens"], usage.get("cache_read_tokens", 0),
                    usage.get("cache_creation_tokens", 0), "provider",
                ), redact_payload(raw, sink=RESULT_SINK))
            if unfunded is not None:
                raise _BudgetExhausted("Actual model usage exceeded available node and shared capacity")

        def submit(estimate: Allocation, call: Callable[[], LLMResponse], output_tokens: int) -> LLMResponse:
            sample = {
                "shape": shape, "node_id": node.node_id, "input_bytes": estimate.tokens - output_tokens,
                "provider_input_tokens": None, "output_allowance": output_tokens, "status": "admission_rejected",
            }
            key = reserve(estimate, sample)
            try:
                self._check_cancel()
                started = monotonic()
                if started >= deadline:
                    raise TimeoutError
            except (_Cancelled, TimeoutError):
                with self.admission:
                    sample["status"] = "undispatched"
                    self.pool.release(key)
                    self._persist_late_accounting()
                raise
            try:
                sample["presented_evidence_ids"] = sorted(presented)
                response = call()
            except Exception as exc:
                raw_usage = getattr(exc, "usage_metadata", None)
                no_response = getattr(exc, "desk_no_response", False)
                estimated = getattr(exc, "desk_estimate_usage", False)
                if self.actual_token_limit is not None or no_response:
                    snapshot = self.client.snapshot
                    _LOG.warning(
                        "Desk %s %s failed before usage settlement: %s (%s) [%s]",
                        node.node_id, shape, type(exc).__name__,
                        _error_detail(exc, snapshot.api_key, snapshot.auth_token),
                        "provider" if _measured_usage(raw_usage) is not None else
                        "no_response" if no_response else "estimated" if estimated else "usage_unknown",
                    )
                account(key, started, raw_usage, sample, status="provider_error", no_response=no_response,
                        estimate=estimate if estimated else None)
                raise
            finish = response.finish_reason
            finish = finish if finish in {"stop", "tool_calls", "length", "end_turn", "tool_use", "max_tokens"} else None
            account(key, started, response.usage_metadata, sample, finish_reason=finish)
            return response

        def account(
            key: str, started: float, raw: dict | None, sample: dict, *,
            finish_reason: str | None = None, status: str = "settled", no_response: bool = False,
            estimate: Allocation | None = None,
        ) -> None:
            elapsed = monotonic() - started
            if no_response:
                settle(
                    key, Allocation(tokens=0, requests=1, seconds=elapsed), sample=sample,
                    status="no_response", token_source="no_response",
                )
                return
            usage = _measured_usage(raw)
            if usage is None and estimate is not None:
                settle(key, replace(estimate, seconds=elapsed), sample=sample,
                       status="provider_error", token_source="estimated")
                return
            if usage is None:
                with self.admission:
                    sample["status"] = "usage_unknown"
                    if self.actual_token_limit is not None:
                        self.actual_token_stop = "Provider usage unavailable; actual token ceiling cannot be verified"
                        self.cancelled.set()
                    self._persist_late_accounting()
                return  # Unknown outcome remains charged at the reservation.
            settle(key, Allocation(
                tokens=usage["total_tokens"], requests=1, seconds=elapsed,
            ), raw, usage, sample, finish_reason, status, token_source="provider")

        try:
            if isinstance(self.client, ProviderModelClient):
                # Keep room for prompt growth and the next call when a tool is used.
                cap = turn.tokens if turn.tokens is not None else DEFAULT_BUDGET_PROFILE.role.tokens
                if node.kind is NodeKind.COLLECT and self.client.max_output is None:
                    # The collect branch is a budget for the full planning conversation.
                    cap = min(cap, DEFAULT_BUDGET_PROFILE.role.tokens)
                max_output = max(1, cap // 4)
                if call_budget is not None:
                    max_output = call_budget.output_tokens
                elif request.side is not None and turn.tokens is not None:
                    # A speech has one submission, so give it the output room left by its pinned input.
                    max_output = max(1, turn.tokens - self.client._input_estimate(request))
                response = self._bounded(lambda: self.client.complete(
                    request, deadline=deadline, max_output=max_output, submit=submit, check_cancel=self._check_cancel,
                ), deadline)
                if response.segment_degradations:
                    with self.admission:
                        self.segment_degradations.extend({
                            "node_id": node.node_id, "location": location, "reason": reason,
                            **({"side": request.side, "round": request.round_number} if request.side else {}),
                        } for location, reason in response.segment_degradations)
                return response

            presented = _presented_evidence([{"role": "system"}, {"role": "user", "content": request.prompt}])
            sample = {"shape": shape, "node_id": node.node_id}
            key = reserve(self.client.estimate(request), sample)

            def complete() -> ModelResponse:
                started = monotonic()
                sample["presented_evidence_ids"] = sorted(presented)
                response = self.client.complete(request)
                sample["presented_evidence_ids"] = sorted(presented)
                settle(key, replace(response.used, seconds=monotonic() - started), sample=sample)
                return replace(response, presented_evidence_ids=presented)

            return self._bounded(complete, deadline, undispatched=lambda: self._release(key))
        except (_Cancelled, _BudgetExhausted, TimeoutError):
            raise
        except Exception as exc:
            snapshot = self.client.snapshot if isinstance(self.client, ProviderModelClient) else None
            detail = _error_detail(exc, snapshot.api_key, snapshot.auth_token) if snapshot else _error_detail(exc)
            reason = f"Model adapter failed ({redact_text(type(exc).__name__)})"
            if detail:
                reason += f": {detail}"
            _LOG.warning("Desk %s: %s", node.node_id, reason)
            raise _ModelAdapterError(reason) from None

    def _projection(self, node: DeskNode) -> EvidenceProjection:
        return self.ledger.project(self.ledger.get_snapshot().snapshot_id, node_id=node.node_id)

    def _refetch(
        self, node: DeskNode, request: RefetchRequest, projection: EvidenceProjection, deadline: float, *, refusals: list,
    ) -> tuple[EvidenceProjection, NodeGap | None]:
        self._check_cancel()
        if request.node_id != node.node_id:
            return projection, NodeGap(reason="Refetch requester does not match the active node")
        if monotonic() >= deadline:
            return projection, NodeGap(reason="Refetch budget exhausted", need_id=request.need_id)
        ticket = self.refetch.submit(request)
        while ticket.status == "pending":
            try:
                self._check_cancel()
            except _Cancelled:
                self.refetch.stop_pending()
                raise
            remaining = deadline - monotonic()
            if remaining <= 0:
                self.refetch.stop_pending()
                return projection, NodeGap(reason="Refetch exceeded the research deadline", need_id=request.need_id)
            ticket = self.refetch.wait(ticket.ticket_id, min(_POLL_SECONDS, remaining))

        if ticket.status != "done" or ticket.snapshot_id is None:
            reason = ticket.reason or "Refetch failed"
            if ticket.status == "refused" and self.refetch_fetch is None:
                refusals.append({
                    "status": "error", "code": "desk_refetch_refused", "need_id": ticket.need_id, "error": reason,
                })
            return projection, NodeGap(reason=reason, need_id=ticket.need_id)
        updated = self.ledger.project(ticket.snapshot_id, node_id=node.node_id)
        seen = {record.evidence_id for record in projection.records}
        published = self.ledger._snapshot_delta(ticket.snapshot_id)
        arrived = tuple(record for record in updated.records
                        if record.evidence_id in published - seen and record.kind is EvidenceKind.OBSERVATION)
        if not arrived:
            return projection, NodeGap(reason="Refetch returned no newly authorized evidence", need_id=request.need_id)
        for need in node.data_requirements:
            if need.need_id == request.need_id and need.port == request.port:
                self.deferred.pop((need.data_surface, need.tool_name), None)
                for item in self.collect.data_requirements:
                    if (item.data_surface, item.tool_name) != (need.data_surface, need.tool_name):
                        continue
                    if any(spec.need_id == item.need_id for spec in self.frozen_rows):
                        for record in arrived:
                            interval = parse_qs(record.locator.partition("?")[2]).get("interval", [None])[0]
                            self._credit_frozen_rows(item.need_id, record, interval)
                    elif not self.frozen_collection:
                        self.recovered_needs.add(item.need_id)
        collected = self.results.get(self.collect.node_id)
        task = self.tasks[self.collect.node_id]
        if collected is not None:
            gaps = tuple(gap for gap in collected.gaps
                         if gap.need_id not in self.recovered_needs and not gap.reason.startswith(_FROZEN_GAP_PREFIX))
            gaps += tuple(self._frozen_gaps())
            if gaps != collected.gaps:
                status = collected.status
                if not gaps and status is NodeStatus.PARTIAL:
                    status = NodeStatus.COMPLETE
                collected = replace(collected, gaps=gaps, status=status)
                path = self.node_dir / f"{self.collect.node_id}.json"
                artifact = json.loads(path.read_text(encoding="utf-8"))
                artifact["result"] = asdict(collected)
                _atomic_write_json(path, artifact)
                self.results[self.collect.node_id] = collected
                task.error = "; ".join(gap.reason for gap in gaps) or None
                if status is NodeStatus.COMPLETE:
                    task.status = TaskStatus.completed
                    self._event("task_completed", task.id, status=task.status.value, recovered=True)
                self.usage.persist()
        return updated, None

    def _research(self, node: DeskNode, deadline: float) -> _Step:
        projection = self._projection(node)
        inputs, gaps, projection = self._inputs(node, projection)
        step = _Step(gaps=gaps, snapshot_id=projection.snapshot_id)
        if gaps:
            return step
        if node.kind is NodeKind.DEBATE:
            return self._debate(node, projection, inputs, deadline)

        issued = []
        response = self._model(self._request(node, projection, inputs), deadline, issued=issued)
        if issued:
            projection = issued[-1]
        if response.refetch is not None:
            refusals = []
            projection, gap = self._refetch(node, response.refetch, projection, deadline, refusals=refusals)
            if gap is not None:
                step.gaps.append(gap)
            if gap is None or refusals:
                step.snapshot_id = projection.snapshot_id
                issued.clear()
                response = self._model(
                    self._request(
                        node, projection, inputs, refusals=refusals, refetch_continuation=True,
                    ), deadline, issued=issued,
                )
                if issued:
                    projection = issued[-1]
                if response.refetch is not None:
                    step.gaps.append(NodeGap(reason="Refetch continuation already used", need_id=response.refetch.need_id))
                    return step
        step.snapshot_id = projection.snapshot_id
        managed = isinstance(self.client, ProviderModelClient)
        offline_checks = _SegmentValidation(
            presented_evidence_ids=response.presented_evidence_ids, require_observation_citations=False,
        )
        outputs = dict(response.outputs) if managed else _checked_outputs(node, response, projection, offline_checks)
        if _has_named_calculation(node):
            computed = self.latest_computation.get(node.node_id)
            if computed is None:
                step.gaps.append(NodeGap(reason="Requested calculation did not produce an execution receipt"))
            else:
                record, result = computed
                files = []
                for port, filename in _CALCULATION_FILES.items():
                    path = _compute_path(result.directory.parent.parent, filename)
                    content = path.read_bytes()
                    outputs[port] = CitedText(text=content.decode("utf-8"), evidence_ids=(record.evidence_id,))
                    files.append(ArtifactRef(
                        node_id=node.node_id, port=filename, schema="compute_output/v1", revision=1,
                        locator=str(path.relative_to(self.run_dir.resolve())), snapshot_id=projection.snapshot_id,
                        content_hash=sha256(content).hexdigest(),
                    ))
                step.files = tuple(files)
        step.gaps.extend(
            NodeGap(reason=f"Missing declared output port {port.name}")
            for port in node.outputs if port.name not in outputs
        )
        step.outputs = outputs
        step.claims = response.claims if managed else _claims(response.claims, projection, offline_checks)
        return step

    def _debate(self, node: DeskNode, projection: EvidenceProjection, inputs: dict, deadline: float) -> _Step:
        card = self.cards[node.node_id]
        modes = {seat.side: seat.mode for seat in node.parameters.seats}
        if any(
            model_tools(node, card, _mode(card, modes.get(side) or node.mode), self.registry) & COMPUTE_TOOLS.keys()
            for side in DebateSide
        ):
            return _Step(snapshot_id=projection.snapshot_id, gaps=[
                NodeGap(reason="Computation during a sealed debate round is unavailable"),
            ])
        gaps = []
        refusals = []

        def speak(*, topic, side, round_number, projection, opponent_claims) -> DebateSpeech:
            request = self._request(
                node, projection, inputs, side=side, round_number=round_number, opponent_claims=opponent_claims,
                refusals=refusals if round_number > 1 else (),
            )
            response = self._model(request, deadline)
            speech = response.speech
            if speech is None:
                raise _ModelAdapterError("Missing speech")
            if isinstance(self.client, ProviderModelClient):
                return speech
            try:
                return _checked_speech(speech, projection, _SegmentValidation(
                    presented_evidence_ids=response.presented_evidence_ids, require_observation_citations=False,
                ))
            except ValueError as exc:
                detail = _error_detail(exc)
                _LOG.info("Desk %s %s round %s validation failed: %s", node.node_id, side, round_number, detail)
                raise _ModelAdapterError(detail) from None

        def refetch(requests, pinned):
            for request in requests:
                latest, gap = self._refetch(node, request, pinned, deadline, refusals=refusals)
                if gap is None:
                    return latest
                gaps.append(gap)
            return None

        topic = self.variables.get("target") or self.variables.get("goal") or node.node_id
        speaker = _Speaker(speak)
        outcome = run_debate(
            topic, projection, speaker, speaker, reserve=lambda _side, _round: not self.cancelled.is_set(),
            refetch=refetch, rounds=node.parameters.rounds or DEFAULT_DEBATE_ROUNDS,
            # Each actual submission uses the bounded per-turn and run deadlines.
            turn_timeout=None,
        )
        self._check_cancel()
        claims = outcome.rounds[0].claims
        rebuttals = outcome.rounds[-1].rebuttals
        issues = outcome.unresolved
        openings = []
        for claim in claims:
            text = f"{claim.side}: {claim.text}"
            reversal = f"Reversal: {claim.reversal_condition}"
            openings.extend((
                _speech_segment(claim) if claim.role is NumericRole.COUNT else replace(_speech_segment(claim), text=text),
                CitedSegment(text=reversal, evidence_ids=claim.evidence_ids, unverified=claim.unverified),
            ))
        responses = tuple(_speech_segment(reply) if reply.role is NumericRole.COUNT else replace(
            _speech_segment(reply), text=f"{reply.side} ({reply.stance}): {reply.text}",
        ) for reply in rebuttals)
        concessions = tuple(_speech_segment(reply)
                            for reply in rebuttals if reply.stance.value == "concede")
        outputs = {
            "blind_openings": CitedText(segments=tuple(openings)) if openings else CitedText(text="No sealed openings."),
            "claim_ids": CitedText(text=", ".join(claim.claim_id for claim in claims) or "No claim IDs."),
            "rebuttals": CitedText(segments=responses) if responses else CitedText(text="No sealed rebuttals."),
            "concessions": CitedText(segments=concessions) if concessions else CitedText(text="No concessions."),
            "unresolved_issues": CitedText(text="\n".join(issue.reason for issue in issues) or "No unresolved issues."),
        }
        gaps.extend(NodeGap(reason=issue.reason) for issue in issues)
        return _Step(
            outputs={port.name: outputs[port.name] for port in node.outputs if port.name in outputs},
            claims=claims, gaps=gaps, snapshot_id=outcome.rounds[-1].snapshot_id, debate=outcome,
        )

    def _is_executed_code(self, value: CitedText, projection: EvidenceProjection) -> bool:
        for record in projection.records:
            if record.evidence_id not in value.evidence_ids or record.execution_receipt is None:
                continue
            try:
                receipt = (self.run_dir / record.execution_receipt.locator).resolve()
                if not receipt.is_relative_to(self.run_dir.resolve()):
                    continue
                manifest = json.loads(receipt.read_text(encoding="utf-8"))
                expected = manifest["outputs"].get(_CALCULATION_FILES["compute_script"])
            except (KeyError, OSError, ValueError):
                continue
            if expected == sha256(value.text.encode("utf-8")).hexdigest():
                return True
        return False

    def _report(self, node: DeskNode, deadline: float) -> _Step:
        projection = self._projection(node)
        inputs, missing, projection = self._inputs(node, projection)
        gaps = [
            (result.node_id, gap) for result in self.results.values() for gap in result.gaps
            if result.node_id != self.collect.node_id or gap.need_id not in self.recovered_needs
        ] + [(node.node_id, gap) for gap in missing]
        gaps.extend(
            (self.collect.node_id, NodeGap(reason=f"Deferred evidence missing for {need.need_id}", need_id=need.need_id))
            for need in self.deferred.values()
        )
        gap_nodes = {name for name, _gap in gaps}
        gaps.extend(
            (result.node_id, NodeGap(reason="Upstream node did not complete"))
            for result in self.results.values() if result.node_id not in gap_nodes and self._result_incomplete(result)
        )
        labels = self.report_labels
        sections = [f"# {labels['title']}"]
        synthesis = None
        try:
            response = self._model(
                self._request(node, projection, inputs, gaps=[gap for _, gap in gaps]), deadline,
            )
            raw = response.outputs["report_md"]
            synthesis = raw if isinstance(self.client, ProviderModelClient) else _checked(
                raw, projection, checks=_SegmentValidation(
                    presented_evidence_ids=response.presented_evidence_ids, require_observation_citations=False,
                ),
            )
        except (_BudgetExhausted, TimeoutError):
            gaps.append((node.node_id, NodeGap(reason="Report synthesis budget exhausted")))
        except _ModelAdapterError as exc:
            gaps.append((node.node_id, NodeGap(reason=str(exc))))
        except (KeyError, ValueError) as exc:
            _LOG.info("Desk report synthesis rejected (%s): %s", type(exc).__name__, redact_text(exc))
            gaps.append((node.node_id, NodeGap(reason="Report synthesis was unavailable")))
        citations = _ReportCitations(projection, labels)
        if synthesis is not None:
            sections.append(citations.render(synthesis))
        schemas = {port.name: port.schema.split("/", 1)[0] for port in node.inputs}
        for index, (port, values) in enumerate(inputs.items(), 1):
            title = labels.get(f"port.{port}") or labels.get(f"port.{schemas[port]}") or f"{labels['analysis']} {index}"
            rendered = []
            for value in values:
                executed_code = schemas[port] == "compute_script" and self._is_executed_code(value, projection)
                if executed_code:
                    delimiter = '`' * max(3, 1 + max(map(len, re.findall(r"`+", value.text)), default=0))
                    value = CitedText(text=f"{delimiter}python\n{value.text.rstrip()}\n{delimiter}",
                                      evidence_ids=value.evidence_ids)
                rendered.append(citations.render(value, verbatim=executed_code))
            sections.append(f"## {title}\n\n" + "\n\n".join(rendered))
        if synthesis is None or not inputs:
            facts = []
            for record in projection.records:
                if record.kind is EvidenceKind.FAILURE:
                    continue
                value = json.dumps(_prompt_record(record)["value"], default=_json_value, ensure_ascii=False)
                unit = f" {record.unit}" if record.unit else ""
                label = record.field or record.kind.value
                facts.append(citations.render(CitedText(
                    text=f"{record.subject} · {label}: {value}{unit}", evidence_ids=(record.evidence_id,),
                ), verbatim=True))
            if facts:
                sections.append(f"## {labels['available_evidence']}\n\n" + "\n".join(f"- {fact}" for fact in facts))
        if gaps:
            for title, is_data in ((labels["data_gaps"], True), (labels["gaps"], False)):
                lines = [
                    f"- {name}: {_model_markdown(' '.join(gap.reason.split()))}"
                    for name, gap in gaps if (gap.need_id is not None) == is_data
                ]
                if lines:
                    sections.append(f"## {title}\n\n" + "\n".join(lines))
        blocking = [(name, gap) for name, gap in gaps if not gap.declared]
        if self.collection_notes:
            sections.append(f"## {labels['optional_data_gaps']}\n\n" + "\n".join(
                f"- {need}: {_model_markdown(' '.join(reason.split()))}" for need, reason in self.collection_notes.items()
            ))
        if proposals := citations.suggested_values():
            sections.append(proposals)
        if footer := citations.footer():
            sections.append(footer)
        markdown = redact_text("\n\n".join(sections) + "\n")
        self._check_cancel()
        return _Step(
            outputs={"report_md": CitedText(text=markdown)}, snapshot_id=projection.snapshot_id,
            unverified_segments=citations.unverified_segments,
            gaps=[gap for name, gap in blocking if name == node.node_id or gap in missing]
            or ([NodeGap(reason="Upstream gaps are listed in the report")] if blocking else []),
        )

    def _save_step(self, node: DeskNode, step: _Step, *, persist: bool = True) -> NodeResult:
        step.outputs = {
            name: CitedText(segments=tuple(replace(segment, text=redact_text(segment.text)) for segment in value.segments))
            for name, value in step.outputs.items()
        }
        step.gaps = [
            replace(gap, reason=redact_text(gap.reason), need_id=redact_text(gap.need_id) if gap.need_id else None)
            for gap in step.gaps
        ]
        locator = f"desk/nodes/{node.node_id}.json"
        ports = {port.name: port for port in node.outputs}
        refs = []
        for name, value in step.outputs.items():
            report = node.kind is NodeKind.REPORT
            snapshot = step.snapshot_id
            if step.debate and name in {"blind_openings", "claim_ids"}:
                snapshot = step.debate.rounds[0].snapshot_id
            refs.append(ArtifactRef(
                node_id=node.node_id, port=name, schema=ports[name].schema, revision=1, snapshot_id=snapshot,
                locator="report.md" if report else f"{locator}#/outputs/{name.replace('~', '~0').replace('/', '~1')}",
                content_hash=sha256(value.text.encode("utf-8")).hexdigest() if report else _digest(asdict(value)),
            ))
        if step.budget_exhausted:
            status = NodeStatus.BUDGET_EXHAUSTED
        elif any(not gap.declared for gap in step.gaps):
            status = NodeStatus.PARTIAL if step.outputs else NodeStatus.FAILED
        else:
            status = NodeStatus.COMPLETE
        result = NodeResult(
            node_id=node.node_id, status=status, claims=step.claims, artifacts=tuple(refs) + step.files,
            gaps=tuple(step.gaps),
            usage=tuple(item for item in self.pool.summary().settlements if item.node_id == node.node_id),
        )
        if persist:
            _atomic_write_json(self.run_dir / locator, {
                "result": asdict(result), "outputs": {key: asdict(value) for key, value in step.outputs.items()},
                "debate": asdict(step.debate) if step.debate else None,
            })
        return result
