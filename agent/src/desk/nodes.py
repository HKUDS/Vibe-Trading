"""Prompt construction and the scriptable model boundary for Desk nodes."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Protocol

from .collection import _result_summary
from .contracts import (
    Allocation,
    Claim,
    DebateSide,
    DebateSpeech,
    EvidenceKind,
    DeskNode,
    EvidenceProjection,
    EvidenceRecord,
    NodeGap,
    NumericRole,
    ProposedValue,
    RefetchRequest,
    RoleCard,
    RoleMode,
    _freeze_numeric_fields,
)
from .ledger import _json_value, _record_payload

if TYPE_CHECKING:
    from src.agent.tools import ToolRegistry

# Deliberately local built-ins. Registry membership alone also admits unrelated
# host/MCP tools, and a general-purpose strategy runner executes supplied Python.
_RESEARCH_MODULES = {
    "etf_holdings": "etf_holdings_tool",
    "get_financial_statements": "financial_statements_tool",
    "get_fund_flow": "fund_flow_tool",
    "get_fundamentals": "get_fundamentals_tool",
    "get_institutional_holdings": "institutional_holdings_tool",
    "get_macro_series": "fred_macro_tool",
    "get_margin_trading": "margin_trading_tool",
    "get_market_data": "market_data_tool",
    "get_options_chain": "options_chain_tool",
    "get_sec_filings": "sec_filings_tool",
    "get_stock_news": "stock_news_tool",
    "get_stock_profile": "stock_profile_tool",
    "orderbook_depth": "orderbook_depth_tool",
    "prediction_market": "prediction_market_tool",
    "research_papers": "research_papers_tool",
}
COMPUTE_TOOL_NAME = "quantlib_call"
COMPUTE_TOOLS = {
    COMPUTE_TOOL_NAME: "quantlib_tool",
    "backtest": "backtest_tool",
    "write_file": "write_file_tool",
}


def _registered_tools(
    names: set[str], modules: Mapping[str, str], registry: ToolRegistry,
) -> frozenset[str]:
    return frozenset(
        name for name in names & modules.keys()
        if (tool := registry.get(name)) is not None
        and type(tool).__module__ == f"src.tools.{modules[name]}"
        and type(tool).name == name
        and not registry.policy.denies(name)
    )


def research_tools(node: DeskNode, registry: ToolRegistry) -> frozenset[str]:
    """Select declared local research tools from the authorized registry.

    Args:
        node: Compiled node whose data needs provide the candidate names.
        registry: User-scoped registry and current deny policy.

    Returns:
        Research names available to the node or to its collection adapter.
    """
    names = {need.tool_name for need in node.data_requirements if need.tool_name is not None}
    return _registered_tools(names, _RESEARCH_MODULES, registry)


def model_tools(
    node: DeskNode, card: RoleCard | None, mode: RoleMode | None, registry: ToolRegistry,
) -> frozenset[str]:
    """Select a role's offered tools, including its declared compute capability.

    Args:
        node: Compiled node, with merged needs for a debate.
        card: Pinned role card, if any.
        mode: Mode for this invocation, including the seat mode in a debate.
        registry: User-scoped registry and current deny policy.

    Returns:
        The tool names offered to the model client.
    """
    if card is None:
        return frozenset()
    needs = mode.data_requirements if mode and mode.data_requirements is not None else card.data_requirements
    declared = {need.tool_name for need in needs if need.tool_name is not None}
    tools = research_tools(node, registry) & declared
    compute = mode.requires_compute if mode and mode.requires_compute is not None else card.requires_compute
    if compute:
        tools |= _registered_tools(set(COMPUTE_TOOLS), COMPUTE_TOOLS, registry)
    return tools


@dataclass(frozen=True, slots=True, kw_only=True)
class CitedSegment:
    """A finding with its own evidence IDs and declared numeric role.

    Args:
        text: Markdown paragraph.
        evidence_ids: References in the paragraph's pinned projection.
        role: Meaning of its numbers. Omission denotes an observation.
        proposed_values: Explicit decision values for proposal or judgment.
        list_path: Mapping keys from the cited value to the counted list.
        unverified: Verification result set by the runner.

    Raises:
        ValueError: If the declared numeric role is unknown.
    """

    text: str
    evidence_ids: tuple[str, ...] = ()
    role: NumericRole = NumericRole.OBSERVED
    proposed_values: tuple[ProposedValue, ...] = ()
    list_path: tuple[str, ...] | None = None
    unverified: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", NumericRole(self.role))
        _freeze_numeric_fields(self)


@dataclass
class _SegmentValidation:
    """Collect segment failures only after the provider has tried a correction."""

    degrade: bool = False
    backtest_label: str = ""
    issues: dict[str, list[str]] = field(default_factory=dict)
    presented_evidence_ids: frozenset[str] | None = None
    require_observation_citations: bool = True

    def reject(self, location: str, reason: str) -> None:
        if not self.degrade:
            raise ValueError(f"{location}: {reason}")
        reasons = self.issues.setdefault(location, [])
        if reason not in reasons:
            reasons.append(reason)


def _parse_segment_fields(entry: dict, checks: _SegmentValidation, location: str, *, require_ids: bool) -> dict:
    fields = entry.copy()
    ids = fields.get("evidence_ids", None if require_ids else ())
    if require_ids and "evidence_ids" not in fields:
        checks.reject(location, "missing required fields: evidence_ids")
        fields["evidence_ids"] = []
    elif not isinstance(ids, (list, tuple)) or not all(isinstance(key, str) for key in ids):
        checks.reject(location, "evidence_ids must be a list of strings")
        fields["evidence_ids"] = []
    role = fields.get("role", NumericRole.OBSERVED)
    try:
        NumericRole(role)
    except ValueError:
        checks.reject(location, "unknown numeric role")
        fields.pop("role")
    try:
        CitedSegment(
            text="", role=fields.get("role", NumericRole.OBSERVED),
            proposed_values=fields.get("proposed_values", ()), list_path=fields.get("list_path"),
        )
    except (TypeError, ValueError) as exc:
        reason = str(exc) if str(exc).startswith(("Only ", "proposed_values must", "Each proposed value")) else (
            "invalid proposed_values or list_path"
        )
        checks.reject(location, reason)
        for key in ("role", "proposed_values", "list_path"):
            fields.pop(key, None)
    return fields


@dataclass(frozen=True, slots=True, init=False)
class CitedText:
    """A sequence of findings, also accepting legacy whole-port text.

    Args:
        text: Legacy whole-port text.
        evidence_ids: The shared citations for legacy text.
        segments: Findings with individually declared citations.

    Raises:
        ValueError: If the two forms are mixed or there are no findings.
    """

    segments: tuple[CitedSegment, ...]

    def __init__(
        self, *, text: str | None = None, evidence_ids: tuple[str, ...] = (),
        segments: tuple[CitedSegment, ...] | None = None,
    ) -> None:
        if segments is None and text is not None:
            segments = (CitedSegment(text=text, evidence_ids=evidence_ids),)
        elif not segments or text is not None or evidence_ids:
            raise ValueError("output requires either text or a non-empty sequence of segments")
        object.__setattr__(self, "segments", tuple(segments))

    @classmethod
    def from_payload(
        cls, raw: object, *, stored: bool = False, checks: _SegmentValidation | None = None, port: str = "",
    ) -> CitedText:
        """Read a model or artifact output in its declared wire format.

        Args:
            raw: JSON-decoded output for a single port.
            stored: Accept verification flags from a hash-checked artifact.
            checks: Verification policy for evidence and numeric fields on model output.
            port: Declared output port used in diagnostics.

        Returns:
            Parsed text with its original citation boundaries.

        Raises:
            ValueError: If the output or citation fields are malformed.
        """
        if not isinstance(raw, dict):
            raise ValueError("output must be an object")
        if "segments" in raw:
            entries = raw["segments"]
            if raw.keys() != {"segments"} or not isinstance(entries, list):
                raise ValueError("segmented output requires only a segments list")
        else:
            entries = [raw]
        segments = []
        optional = {"role", "proposed_values", "list_path"} | ({"unverified"} if stored else set())
        for index, entry in enumerate(entries, start=1):
            if checks is not None and isinstance(entry, dict):
                entry = _parse_segment_fields(entry, checks, f"{port} segment {index}", require_ids=True)
            if isinstance(entry, dict):
                missing = {"text", "evidence_ids"} - entry.keys()
                if missing:
                    raise ValueError(f"segment {index} is missing required fields: {', '.join(sorted(missing))}")
            if (
                not isinstance(entry, dict)
                or entry.keys() - {"text", "evidence_ids"} - optional
                or not isinstance(entry["text"], str) or not isinstance(entry["evidence_ids"], list)
                or not all(isinstance(key, str) for key in entry["evidence_ids"])
                or type(entry.get("unverified", False)) is not bool
            ):
                raise ValueError(f"segment {index} requires string text, a list of string evidence_ids, and valid fields")
            segments.append(CitedSegment(
                text=entry["text"], evidence_ids=tuple(entry["evidence_ids"]),
                role=entry.get("role", NumericRole.OBSERVED),
                proposed_values=entry.get("proposed_values", ()),
                list_path=entry.get("list_path"),
                unverified=entry.get("unverified", False),
            ))
        return cls(segments=tuple(segments))

    @property
    def text(self) -> str:
        """Return the plain Markdown body of the findings."""
        return "\n\n".join(segment.text for segment in self.segments)

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        """Return the ordered union used for projection checks and grants."""
        return tuple(dict.fromkeys(key for segment in self.segments for key in segment.evidence_ids))

    def checked(self, visible_ids: set[str]) -> CitedText:
        """Validate the output against the current projection.

        Args:
            visible_ids: Evidence IDs available at the output's pinned snapshot.

        Returns:
            The validated output.

        Raises:
            ValueError: If the text or citations are invalid.
        """
        for segment in self.segments:
            if not isinstance(segment.text, str) or not segment.text.strip() or "[evidence:" in segment.text:
                raise ValueError("output segment must contain text with citations declared separately")
            if (
                not isinstance(segment.evidence_ids, tuple)
                or not all(isinstance(key, str) for key in segment.evidence_ids)
                or not visible_ids.issuperset(segment.evidence_ids)
            ):
                raise ValueError("output segment cites evidence outside its projection")
            if segment.role is NumericRole.COUNT and len(segment.evidence_ids) != 1:
                raise ValueError("count segment requires exactly one evidence citation")
            if segment.role is NumericRole.COUNT and segment.list_path is None:
                raise ValueError("count segment requires an explicit list_path")
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRequest:
    """A pinned model invocation with its exact prompt and offered tools.

    Attributes:
        refetch_continuation: Whether the node has already asked for more evidence.
        refetch_allowed: Whether production has an eligible route, or None for an injected collector.
        preview_prompt: Rebuild the prompt with a bounded evidence preview.
        remaining_input: Return the currently affordable input bytes for a continuation.
        tool_round_limit: Maximum number of responses that may dispatch a tool batch.
    """

    node: DeskNode
    prompt: str
    tools: frozenset[str]
    projection: EvidenceProjection
    inputs: Mapping[str, tuple[CitedText, ...]]
    language: str = "en"
    historical: bool = False
    side: DebateSide | None = None
    round_number: int | None = None
    opponent_claims: tuple[Claim, ...] = ()
    refetch_continuation: bool = False
    refetch_allowed: bool | None = None
    tool_round_limit: int | None = None
    preview_prompt: Callable[[int], str] | None = field(default=None, repr=False, compare=False)
    remaining_input: Callable[[int], int] | None = field(default=None, repr=False, compare=False)
    execute_tool: Callable[[str, dict], str | None] | None = field(default=None, repr=False, compare=False)
    collection_context: Callable[[], str | None] | None = field(default=None, repr=False, compare=False)
    record_presentation: Callable[[frozenset[str]], None] | None = field(default=None, repr=False, compare=False)
    validate_speech: Callable[[ModelResponse, _SegmentValidation], ModelResponse] | None = field(
        default=None, repr=False, compare=False,
    )
    validate_result: Callable[[ModelResponse, _SegmentValidation], ModelResponse] | None = field(
        default=None, repr=False, compare=False,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolRefetchRequest(RefetchRequest):
    """A late selector with concrete tool arguments supplied by the requesting model.

    Attributes:
        arguments: Values for the tool associated with the declared need.
    """

    arguments: Mapping[str, object]


class _OutputPortsError(ValueError):
    """Identify the output ports that need to be sent again."""

    def __init__(self, detail: str, ports: tuple[str, ...]) -> None:
        super().__init__(detail)
        self.ports = ports


class _ModelAdapterError(ValueError):
    """Model failure whose diagnostic has already been sanitized."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelResponse:
    """Model output, optional refetch or debate speech, and measured usage."""

    used: Allocation
    outputs: Mapping[str, CitedText] = field(default_factory=dict)
    claims: tuple[Claim, ...] = ()
    refetch: RefetchRequest | None = None
    speech: DebateSpeech | None = None
    segment_degradations: tuple[tuple[str, str], ...] = ()
    presented_evidence_ids: frozenset[str] | None = None


class ModelClient(Protocol):
    """Trusted adapter for a model or offline script."""

    def estimate(self, request: ModelRequest) -> Allocation:
        """Estimate one submission, including the full input and maximum output.

        Args:
            request: Exact invocation to estimate. Estimation is local and side-effect free.

        Returns:
            Estimated tokens, one request, and optional duration.
        """
        ...

    def complete(self, request: ModelRequest) -> ModelResponse:
        """Execute one model submission within the request's offered tool domain.

        Args:
            request: Invocation for this node or debate turn.

        Returns:
            Structured output and measured usage. The adapter may still be in
            flight after cancellation, and must not publish output itself.
        """
        ...


def _prompt_record(record: EvidenceRecord) -> dict:
    if record.evidence_id.startswith("fetch:") and record.locator.startswith("tool:"):
        return {
            "evidence_id": record.evidence_id, "kind": record.kind, "source": record.source, "field": record.field,
            "value": _result_summary(record.value),
        }
    return _record_payload(record)


def _prompt_records(
    projection: EvidenceProjection, node: DeskNode, cited: set[str], live_bytes: int | None,
) -> list[dict]:
    if live_bytes is None:
        return [_prompt_record(record) for record in projection.records]
    full = []
    required = {need.need_id for need in node.data_requirements if need.required}
    covered = set()
    preferred = []
    for record in sorted(projection.records, key=lambda record: record.retrieved_at, reverse=True):
        primary = record.kind is not EvidenceKind.FAILURE and record.field not in covered
        if primary:
            covered.add(record.field)
        preferred.append((
            (record.evidence_id in cited, record.kind is EvidenceKind.COMPUTATION, primary, record.field in required),
            record,
        ))
    for _, record in sorted(preferred, key=lambda entry: entry[0], reverse=True):
        payload = _prompt_record(record)
        size = len(json.dumps(payload, default=_json_value, ensure_ascii=False, separators=(",", ":")).encode()) + 1
        if size <= live_bytes:
            full.append(payload)
            live_bytes -= size
    return full


def build_prompt(
    node: DeskNode,
    card: RoleCard | None,
    mode: RoleMode | None,
    *,
    variables: Mapping[str, str],
    projection: EvidenceProjection,
    inputs: Mapping[str, tuple[CitedText, ...]],
    side: DebateSide | None = None,
    round_number: int | None = None,
    opponent_claims: tuple[Claim, ...] = (),
    gaps: tuple[NodeGap, ...] = (),
    live_evidence_bytes: int | None = None,
) -> str:
    """Build an evidence-pinned prompt from the card and the selected mode.

    Args:
        node: Graph node declaring available ports.
        card: Role card, or None for the report endpoint.
        mode: Explicit role or seat mode.
        variables: Resolved inputs to the Desk definition.
        projection: Authorized records at the invocation's snapshot.
        inputs: Values passed on named input ports.
        side: Debate side, if applicable.
        round_number: Debate round, if applicable.
        opponent_claims: Sealed opponent claims available in the rebuttal.
        gaps: Known gaps for the report synthesis.
        live_evidence_bytes: Optional byte bound on the live evidence previews.

    Returns:
        Prompt ready for the scriptable client.

    Raises:
        ValueError: If migrated instructions are missing their compiled provenance.
    """
    parts = []
    if card is not None:
        methods = card.methods + ((mode.methods or ()) if mode else ())
        skills = mode.skills if mode and mode.skills is not None else card.skills
        seat = next((seat for seat in node.parameters.seats if seat.side is side), None)
        lenses = node.lenses + (seat.lenses if seat else ())
        parts += [
            card.name_en,
            "## Methods\n" + "\n\n".join(methods),
        ]
    if node.custom_instructions is not None:
        if node.migration_source is None:
            raise ValueError("custom_instructions requires compiled migration provenance")
        parts.append(f"## Migrated step instructions (from {node.migration_source})\n{node.custom_instructions}")
    if card is not None:
        parts.append("## Mounted skills\n" + ", ".join(dict.fromkeys((*skills, *(lens.skill for lens in lenses)))))
        if lenses:
            parts.append("## Lenses\n" + ", ".join(lens.ref for lens in lenses))
    if side is not None:
        parts.append(f"## Debate\n{side.value}, round {round_number}")
        if opponent_claims:
            parts.append("## Sealed opponent claims\n" + json.dumps(
                [asdict(claim) for claim in opponent_claims], ensure_ascii=False, separators=(",", ":"),
            ))
    cited = {key for values in inputs.values() for item in values for key in item.evidence_ids}
    cited.update(key for claim in opponent_claims for key in claim.evidence_ids)
    parts += [
        "Use supplied evidence and executed computation IDs for numeric claims. "
        "Explicitly label backtest results and cite the computation that produced those values.",
        "## Research inputs\n" + json.dumps(dict(variables), ensure_ascii=False),
        "## Input values\n" + json.dumps(
            {port: [asdict(value) for value in values] for port, values in inputs.items()},
            ensure_ascii=False, separators=(",", ":"),
        ),
        "## Evidence\n" + json.dumps(
            {"snapshot": projection.snapshot_id, "projection_hash": projection.projection_hash,
             "as_of": projection.as_of, "records": _prompt_records(projection, node, cited, live_evidence_bytes)},
            default=_json_value, ensure_ascii=False, separators=(",", ":"),
        ),
        "## Output ports\n" + ", ".join(f"{port.name} ({port.schema})" for port in node.outputs),
    ]
    if gaps:
        parts.append("## Known gaps\n" + "\n".join(gap.reason for gap in gaps))
    return "\n\n".join(parts)
