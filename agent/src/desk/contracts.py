"""Immutable contracts for the Desk compiler, ledger, debate and budget."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from math import isfinite
from types import MappingProxyType
from typing import Callable, Protocol, TypeAlias, TypeVar


JsonScalar: TypeAlias = str | int | float | bool | None
EvidenceValue: TypeAlias = JsonScalar | tuple["EvidenceValue", ...] | Mapping[str, "EvidenceValue"]

_ROLE_ID = re.compile(r"(?:builtin|user)/([^/\\\s]+)")
DEFAULT_DEBATE_ROUNDS = 2
MAX_CUSTOM_INSTRUCTIONS_LENGTH = 16_384


def _freeze_tuples(instance: object, *, allow_none: bool = False, **item_types: type) -> None:
    for name, item_type in item_types.items():
        values = getattr(instance, name)
        if values is None and allow_none:
            continue
        if not isinstance(values, (tuple, list)) or any(
            not isinstance(item, item_type) for item in values
        ):
            raise ValueError(f"{name} must be a sequence of {item_type.__name__} values")
        object.__setattr__(instance, name, tuple(values))


def _freeze_ids(values: object, field: str) -> frozenset[str]:
    if not isinstance(values, (frozenset, set, tuple, list)) or any(
        not isinstance(value, str) or not value for value in values
    ):
        raise ValueError(f"{field} must contain non-empty identifiers")
    return frozenset(values)


def _freeze_value(value: object) -> EvidenceValue:
    if value is None or type(value) in (str, int, bool):
        return value
    if type(value) is float and isfinite(value):
        return value
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, Mapping) and all(type(key) is str for key in value):
        return MappingProxyType({key: _freeze_value(item) for key, item in value.items()})
    raise ValueError("Evidence value must contain only finite JSON values")


def _check_role_ref(role_id: str, revision: int) -> None:
    match = _ROLE_ID.fullmatch(role_id) if isinstance(role_id, str) else None
    if match is None or match[1] in (".", "..") or not match[1].isprintable():
        raise ValueError("role_id must be a builtin/<id> or user/<id> reference")
    _check_revision(revision)


def _check_revision(revision: int) -> None:
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be a positive integer")


def _check_type(value: object, expected: type, field: str, *, optional: bool = False) -> None:
    if not isinstance(value, expected) and not (optional and value is None):
        raise ValueError(f"{field} must be a {expected.__name__}")


def _finite_number(value: object) -> bool:
    return type(value) is int or (type(value) is float and isfinite(value))


@dataclass(frozen=True, slots=True, kw_only=True)
class Allocation:
    """Token, application request and wall-clock limits or actual usage.

    Attributes:
        tokens: Raw cumulative tokens. None inherits or leaves the dimension uncapped.
        requests: Model submissions at the application boundary, with the same None convention.
        seconds: Elapsed wall seconds, with the same None convention.
    """

    tokens: int | None = None
    requests: int | None = None
    seconds: float | None = None

    def __post_init__(self) -> None:
        for name, value in (("tokens", self.tokens), ("requests", self.requests)):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{name} must be a non-negative integer")
        if self.seconds is not None and (not _finite_number(self.seconds) or self.seconds < 0):
            raise ValueError("seconds must be finite and non-negative")


@dataclass(frozen=True, slots=True, kw_only=True)
class BudgetProfile:
    """Configurable limits for an entire run and its step classes.

    Attributes:
        collect_branch: Per data branch, also used for late collection.
        role: Per ordinary role, including a standalone chair by default.
        debate_turn: Per speech on either side of a debate.
        debate: Whole debate, including any pause for late collection.
        review: Per independent review.
        report: Report node ceiling.
        report_reserve: Portion protected at run start for the report.
        run: Whole-run admission and terminal publication limits.
    """

    collect_branch: Allocation
    role: Allocation
    debate_turn: Allocation
    debate: Allocation
    review: Allocation
    report: Allocation
    report_reserve: Allocation
    run: Allocation

    def __post_init__(self) -> None:
        for name in ("collect_branch", "role", "debate_turn", "debate", "review", "report", "report_reserve", "run"):
            _check_type(getattr(self, name), Allocation, name)


DEFAULT_BUDGET_PROFILE = BudgetProfile(
    # Fund all configured submissions at their per-call ceiling (desk.yaml).
    collect_branch=Allocation(tokens=998_600, requests=20, seconds=180),
    role=Allocation(tokens=299_030, requests=5, seconds=180),
    debate_turn=Allocation(tokens=18_000, requests=1, seconds=60),
    debate=Allocation(tokens=693_264, requests=12, seconds=240),
    review=Allocation(tokens=347_770, requests=5, seconds=216),
    report=Allocation(tokens=115_860, requests=2, seconds=120),
    report_reserve=Allocation(tokens=32_000, requests=1, seconds=120),
    run=Allocation(tokens=3_000_000, seconds=20 * 60),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PortSpec:
    """Named, versioned schema identifier for a port.

    Attributes:
        name: Local port name on its node or card.
        schema: Schema key, including its version when the registry uses versions.
        multiple: Whether an input accepts more than one upstream binding.
    """

    name: str
    schema: str
    multiple: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DataRequirement:
    """One registered requirement considered by the collect plan.

    Attributes:
        need_id: Identifier for bindings and late requests.
        data_surface: Registered data surface for this requirement.
        tool_name: Registered read capability, if a particular tool is declared.
        required: Whether missing data must be reported as a required gap.
        port: Input port authorized for late binding when the need supports it.
    """

    need_id: str
    data_surface: str
    tool_name: str | None = None
    required: bool = True
    port: str | None = None

    def __post_init__(self) -> None:
        _check_type(self.need_id, str, "need_id")
        _check_type(self.data_surface, str, "data_surface")
        _check_type(self.tool_name, str, "tool_name", optional=True)
        _check_type(self.required, bool, "required")
        _check_type(self.port, str, "port", optional=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleMode:
    """Named overrides to the owning card, with None meaning inherit."""

    name: str
    methods: tuple[str, ...] | None = None
    data_requirements: tuple[DataRequirement, ...] | None = None
    skills: tuple[str, ...] | None = None
    input_ports: tuple[PortSpec, ...] | None = None
    output_fields: tuple[PortSpec, ...] | None = None
    requires_compute: bool | None = None

    def __post_init__(self) -> None:
        _freeze_tuples(
            self, allow_none=True, methods=str, data_requirements=DataRequirement, skills=str,
            input_ports=PortSpec, output_fields=PortSpec,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleCard:
    """Versioned methods, evidence needs and outputs for a named Desk role.

    Attributes:
        role_id: Namespaced identity, builtin/<id> or user/<id>.
        revision: Positive revision of the covered methods and declarations.
        name_zh: Chinese display name.
        name_en: English display name.
        group: Role library grouping.
        methods: Default method checklist.
        modes: Named specializations and their overrides.
        data_requirements: Default data surfaces and registered read capabilities.
        skills: Default referenced skill IDs.
        input_ports: Default typed inputs used by the compiler.
        output_fields: Default typed deliverables used as output ports.
        requires_compute: Whether an execution receipt is required.
        default_budget: Optional card budget, resolved over the configured step limits.
        source_refs: Original preset and method references.
    """

    role_id: str
    revision: int
    name_zh: str
    name_en: str
    group: str
    methods: tuple[str, ...] = ()
    modes: tuple[RoleMode, ...] = ()
    data_requirements: tuple[DataRequirement, ...] = ()
    skills: tuple[str, ...] = ()
    input_ports: tuple[PortSpec, ...] = ()
    output_fields: tuple[PortSpec, ...] = ()
    requires_compute: bool = False
    default_budget: Allocation | None = None
    source_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_role_ref(self.role_id, self.revision)
        _check_type(self.default_budget, Allocation, "default_budget", optional=True)
        _freeze_tuples(
            self, methods=str, modes=RoleMode, data_requirements=DataRequirement,
            skills=str, input_ports=PortSpec, output_fields=PortSpec, source_refs=str,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleRef:
    """A role identity pinned to a specific revision."""

    role_id: str
    revision: int

    def __post_init__(self) -> None:
        _check_role_ref(self.role_id, self.revision)


@dataclass(frozen=True, slots=True, kw_only=True)
class LensRef:
    """Named lens entry in the referenced skill."""

    ref: str
    skill: str = "investor-lenses"

    def __post_init__(self) -> None:
        _check_type(self.ref, str, "ref")
        _check_type(self.skill, str, "skill")


class DebateSide(StrEnum):
    """The two seats in a Desk debate."""

    BULL = "bull"
    BEAR = "bear"


@dataclass(frozen=True, slots=True, kw_only=True)
class DebateSeat:
    """Optional role mode and lenses for an individual debate seat."""

    side: DebateSide
    mode: str | None = None
    lenses: tuple[LensRef, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", DebateSide(self.side))
        _check_type(self.mode, str, "mode", optional=True)
        _freeze_tuples(self, lenses=LensRef)


@dataclass(frozen=True, slots=True, kw_only=True)
class ComputeJob:
    """A registered computation and its optional registered gate predicate."""

    job: str
    tool: str
    when: str | None = None

    def __post_init__(self) -> None:
        _check_type(self.job, str, "job")
        _check_type(self.tool, str, "tool")
        _check_type(self.when, str, "when", optional=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionSettings:
    """Optional model, iteration, deadline and safe transport retry settings.

    Args:
        model_name: Model on the run's existing provider connection.
        max_iterations: Maximum agent reasoning iterations.
        timeout_seconds: Aggregate agent execution deadline in seconds.
        max_retries: Retries for transport requests confirmed never sent.

    Raises:
        ValueError: If a setting is empty, nonfinite or outside its domain.
    """

    model_name: str | None = None
    max_iterations: int | None = None
    timeout_seconds: float | None = None
    max_retries: int | None = None

    def __post_init__(self) -> None:
        if self.model_name is not None and (
            not isinstance(self.model_name, str) or not self.model_name.strip()
            or self.model_name != self.model_name.strip() or not self.model_name.isprintable()
            or len(self.model_name) > 256
        ):
            raise ValueError("execution.model_name must be a non-empty printable model ID")
        for name in ("max_iterations", "max_retries"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < (0 if name == "max_retries" else 1)):
                raise ValueError(f"execution.{name} must be {'nonnegative' if name == 'max_retries' else 'positive'}")
        if self.timeout_seconds is not None and (
            type(self.timeout_seconds) not in (int, float) or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("execution.timeout_seconds must be finite and positive")


def _handoff_specs(value) -> tuple[dict, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("handoffs must be a list")
    specs = []
    for entry in value:
        if not isinstance(entry, Mapping) or entry.keys() - {"source", "path", "copy_to", "execution"}:
            raise ValueError("Invalid handoff fields")
        entry = dict(entry)
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            raise ValueError("handoff.source must name an upstream step")
        for key in ("path", "copy_to"):
            path = entry.get(key)
            if key == "path" and path == "*":
                continue
            if (not isinstance(path, str) or not path or not path.isprintable()
                    or path.startswith(("/", "~", "\\")) or "\\" in path or ":" in path
                    or any(c in path for c in "*?[]")
                    or any(part in ("", ".", "..") for part in path.split("/"))):
                raise ValueError(f"handoff.{key} must be a relative file path")
        if type(entry.get("execution", False)) is not bool:
            raise ValueError("handoff.execution must be a boolean")
        entry.setdefault("execution", False)
        specs.append(entry)
    return tuple(specs)


@dataclass(frozen=True, slots=True, kw_only=True)
class NodeParameters:
    """Debate settings and declared computation jobs."""

    rounds: int | None = None
    seats: tuple[DebateSeat, ...] = ()
    compute: tuple[ComputeJob, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, seats=DebateSeat, compute=ComputeJob)


@dataclass(frozen=True, slots=True, kw_only=True)
class LayoutPosition:
    """Canvas coordinates of a node."""

    x: float
    y: float


@dataclass(frozen=True, slots=True, kw_only=True)
class VariableSpec:
    """Name, registered value type, required flag and scalar default."""

    name: str
    value_type: str
    required: bool = True
    default: JsonScalar = None

    def __post_init__(self) -> None:
        if self.default is not None and (
            type(self.default) not in (str, int, float, bool)
            or (type(self.default) is float and not isfinite(self.default))
        ):
            raise ValueError("Variable default must be a finite scalar")


class NodeKind(StrEnum):
    """Execution kinds of normalized Desk nodes."""

    COLLECT = "collect"
    ROLE = "role"
    DEBATE = "debate"
    REVIEW = "review"
    CHAIR = "chair"
    REPORT = "report"


@dataclass(frozen=True, slots=True, kw_only=True)
class DeskNode:
    """One step with resolved port declarations.

    Attributes:
        node_id: Unique node identity within the definition.
        kind: Execution kind, independent of a specific role card.
        role_ref: Optional pinned role identity. Required for a role node.
        mode: Mode selected for this instance.
        lenses: Skill entries assigned to this instance.
        inputs: Resolved input ports.
        outputs: Resolved output ports.
        data_requirements: Evidence needs resolved from the selected role, mode and lenses.
        parameters: Kind-specific settings.
        budget_override: Limits overriding the chosen card and profile dimensions.
        position: Editor coordinates carried with the definition.
        custom_instructions: Original step instructions preserved during migration.
        migration_source: Definition provenance copied onto this compiled step.
    """

    node_id: str
    kind: NodeKind
    role_ref: RoleRef | None = None
    mode: str | None = None
    lenses: tuple[LensRef, ...] = ()
    inputs: tuple[PortSpec, ...] = ()
    outputs: tuple[PortSpec, ...] = ()
    data_requirements: tuple[DataRequirement, ...] = ()
    parameters: NodeParameters = NodeParameters()
    budget_override: Allocation | None = None
    position: LayoutPosition | None = None
    custom_instructions: str | None = None
    migration_source: str | None = None
    execution: ExecutionSettings | None = None
    tool_allowlist: tuple[str, ...] | None = None
    skill_allowlist: tuple[str, ...] | None = None
    handoffs: tuple[dict, ...] = ()
    evidence_handoffs: tuple[dict, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", NodeKind(self.kind))
        _check_type(self.role_ref, RoleRef, "role_ref", optional=True)
        _check_type(self.mode, str, "mode", optional=True)
        _check_type(self.parameters, NodeParameters, "parameters")
        _check_type(self.budget_override, Allocation, "budget_override", optional=True)
        _check_type(self.position, LayoutPosition, "position", optional=True)
        _check_type(self.custom_instructions, str, "custom_instructions", optional=True)
        if self.custom_instructions is not None:
            if not self.custom_instructions.strip():
                raise ValueError("custom_instructions must be a non-empty string")
            if len(self.custom_instructions) > MAX_CUSTOM_INSTRUCTIONS_LENGTH:
                raise ValueError(f"custom_instructions must be at most {MAX_CUSTOM_INSTRUCTIONS_LENGTH} characters")
        _check_type(self.migration_source, str, "migration_source", optional=True)
        _check_type(self.execution, ExecutionSettings, "execution", optional=True)
        if self.tool_allowlist is not None:
            if not isinstance(self.tool_allowlist, (list, tuple)) or any(
                not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                for name in self.tool_allowlist
            ) or len(set(self.tool_allowlist)) != len(self.tool_allowlist):
                raise ValueError("tool_allowlist must contain distinct tool names")
            object.__setattr__(self, "tool_allowlist", tuple(self.tool_allowlist))
        if self.skill_allowlist is not None:
            if not isinstance(self.skill_allowlist, (list, tuple)) or any(
                not isinstance(name, str) or not name.strip() or not name.isprintable()
                for name in self.skill_allowlist
            ) or len(set(self.skill_allowlist)) != len(self.skill_allowlist):
                raise ValueError("skill_allowlist must contain distinct skill names")
            object.__setattr__(self, "skill_allowlist", tuple(self.skill_allowlist))
        object.__setattr__(self, "handoffs", _handoff_specs(self.handoffs))
        evidence = []
        if not isinstance(self.evidence_handoffs, (list, tuple)):
            raise ValueError("evidence_handoffs must be a list")
        for entry in self.evidence_handoffs:
            if (not isinstance(entry, Mapping) or set(entry) != {"source", "kinds"}
                    or not isinstance(entry["source"], str) or not entry["source"].strip()
                    or not isinstance(entry["kinds"], (list, tuple)) or not entry["kinds"]
                    or any(not isinstance(kind, str) or kind not in {"observation", "calculation", "analysis"}
                           for kind in entry["kinds"])
                    or len(set(entry["kinds"])) != len(entry["kinds"])):
                raise ValueError("evidence_handoffs must name a source and distinct valid kinds")
            evidence.append({"source": entry["source"], "kinds": list(entry["kinds"])})
        object.__setattr__(self, "evidence_handoffs", tuple(evidence))
        _freeze_tuples(self, lenses=LensRef, inputs=PortSpec, outputs=PortSpec, data_requirements=DataRequirement)


@dataclass(frozen=True, slots=True, kw_only=True)
class PortBinding:
    """Route a producer's named output to a consumer's named input."""

    output_port: str
    input_port: str
    required: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class DeskEdge:
    """Connect two node IDs. A binding marks data flow over existing ancestry."""

    source: str
    target: str
    binding: PortBinding | None = None

    def __post_init__(self) -> None:
        _check_type(self.binding, PortBinding, "binding", optional=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class DeskDefinition:
    """Normalized, versioned workflow compiled from an authoring definition.

    Attributes:
        definition_id: Stable definition identity.
        revision: Definition revision, independent of the schema version.
        nodes: Steps with resolved port declarations.
        edges: Control dependencies and data bindings.
        variables: Named declarations resolved by the compiler or run launcher.
        schema_version: Version of the contract used to interpret the definition.
        as_of: Pinned observation cutoff, or None to use the run start.
        budget_override: Optional whole-run limits over the chosen profile.
        migrated_from: Original preset filename for a migrated user definition.
        display_name: Optional label shown separately from the definition ID.
    """

    definition_id: str
    revision: int
    nodes: tuple[DeskNode, ...]
    edges: tuple[DeskEdge, ...]
    variables: tuple[VariableSpec, ...] = ()
    schema_version: int = 1
    as_of: datetime | None = None
    budget_override: Allocation | None = None
    migrated_from: str | None = None
    display_name: str | None = None

    def __post_init__(self) -> None:
        _check_revision(self.revision)
        _check_type(self.budget_override, Allocation, "budget_override", optional=True)
        _check_type(self.display_name, str, "display_name", optional=True)
        _freeze_tuples(self, nodes=DeskNode, edges=DeskEdge, variables=VariableSpec)
        if self.migrated_from is not None and (
            not isinstance(self.migrated_from, str)
            or not self.migrated_from.strip()
            or not self.migrated_from.isprintable()
        ):
            raise ValueError("migrated_from must be a non-empty single-line string")
        is_user_definition = isinstance(self.definition_id, str) and self.definition_id.startswith("user/")
        nodes = []
        for node in self.nodes:
            source = None
            if node.custom_instructions is not None:
                if not is_user_definition or self.migrated_from is None:
                    raise ValueError("custom_instructions requires a user definition with migrated_from")
                source = self.migrated_from
            nodes.append(node if node.migration_source == source else replace(node, migration_source=source))
        object.__setattr__(self, "nodes", tuple(nodes))


def _reachable(graph: Mapping[str, set[str]], start: str) -> set[str]:
    seen = {start}
    pending = [start]
    while pending:
        node_id = pending.pop()
        neighbours = graph[node_id] - seen
        seen.update(neighbours)
        pending.extend(neighbours)
    return seen


def _index_ports(ports: tuple[PortSpec, ...], label: str) -> dict[str, PortSpec]:
    indexed = {}
    for port in ports:
        if not isinstance(port.name, str) or not port.name or port.name in indexed:
            raise ValueError(f"{label} contains an empty, invalid or duplicate port name")
        if not isinstance(port.schema, str) or not port.schema or type(port.multiple) is not bool:
            raise ValueError(f"{label}.{port.name} requires a schema and a boolean multiple flag")
        indexed[port.name] = port
    return indexed


def _validate_graph(definition: DeskDefinition) -> None:
    if type(definition.schema_version) is not int or definition.schema_version != 1:
        raise ValueError("Unsupported Desk schema_version")
    if not isinstance(definition.definition_id, str) or not definition.definition_id:
        raise ValueError("definition_id must be a non-empty string")
    if definition.as_of is not None:
        _require_aware(definition.as_of, "as_of")

    variable_names: set[str] = set()
    for variable in definition.variables:
        if not isinstance(variable.name, str) or not variable.name or variable.name in variable_names:
            raise ValueError("variables contains an empty, invalid or duplicate name")
        if not isinstance(variable.value_type, str) or not variable.value_type:
            raise ValueError(f"Variable {variable.name!r} requires a value_type")
        if type(variable.required) is not bool:
            raise ValueError(f"Variable {variable.name!r} requires a boolean required flag")
        variable_names.add(variable.name)

    nodes: dict[str, DeskNode] = {}
    inputs: dict[str, dict[str, PortSpec]] = {}
    outputs: dict[str, dict[str, PortSpec]] = {}
    for node in definition.nodes:
        if not isinstance(node.node_id, str) or not node.node_id or node.node_id in nodes:
            raise ValueError("nodes contains an empty, invalid or duplicate node_id")
        nodes[node.node_id] = node
        inputs[node.node_id] = _index_ports(node.inputs, f"{node.node_id}.inputs")
        outputs[node.node_id] = _index_ports(node.outputs, f"{node.node_id}.outputs")
        _validate_node(node)
        for need in node.data_requirements:
            if need.port is not None and need.port not in inputs[node.node_id]:
                raise ValueError(f"Unknown input port {need.port!r} for {node.node_id!r} need {need.need_id!r}")
    collects = [node.node_id for node in nodes.values() if node.kind is NodeKind.COLLECT]
    reports = [node.node_id for node in nodes.values() if node.kind is NodeKind.REPORT]
    if len(collects) != 1 or len(reports) != 1:
        raise ValueError("A Desk definition must have exactly one collect and one report node")
    collect, report = collects[0], reports[0]

    predecessors: dict[str, set[str]] = {node_id: set() for node_id in nodes}
    successors: dict[str, set[str]] = {node_id: set() for node_id in nodes}
    data_edges: list[DeskEdge] = []
    for edge in definition.edges:
        if any(not isinstance(endpoint, str) or endpoint not in nodes
               for endpoint in (edge.source, edge.target)):
            raise ValueError(f"Unknown edge endpoint in {edge.source!r} -> {edge.target!r}")
        if edge.binding is not None:
            data_edges.append(edge)
            continue
        if edge.source in predecessors[edge.target]:
            raise ValueError(f"Duplicate control edge {edge.source!r} -> {edge.target!r}")
        predecessors[edge.target].add(edge.source)
        successors[edge.source].add(edge.target)
    try:
        TopologicalSorter(predecessors).prepare()
    except CycleError as exc:
        raise ValueError(f"Cycle in Desk dependencies: {' -> '.join(exc.args[1])}") from exc

    unreachable = set(nodes) - _reachable(successors, collect)
    if unreachable:
        raise ValueError(f"Nodes unreachable from collect: {', '.join(sorted(unreachable))}")
    dead_ends = set(nodes) - _reachable(predecessors, report)
    if dead_ends:
        raise ValueError(f"Nodes cannot reach report: {', '.join(sorted(dead_ends))}")
    _validate_bindings(data_edges, inputs, outputs, predecessors)


def _validate_node(node: DeskNode) -> None:
    if node.kind is NodeKind.ROLE and node.role_ref is None:
        raise ValueError(f"Role node {node.node_id!r} requires a role_ref")
    params = node.parameters
    if node.kind is not NodeKind.DEBATE and (params.rounds is not None or params.seats):
        raise ValueError(f"Debate parameters require a debate node: {node.node_id!r}")
    if params.rounds is not None and (
        type(params.rounds) is not int or not 1 <= params.rounds <= DEFAULT_DEBATE_ROUNDS
    ):
        raise ValueError(f"Debate rounds must be between 1 and {DEFAULT_DEBATE_ROUNDS}")
    if len({seat.side for seat in params.seats}) != len(params.seats):
        raise ValueError(f"Debate node {node.node_id!r} repeats a seat")
    if node.position is not None and any(
        not _finite_number(value) for value in (node.position.x, node.position.y)
    ):
        raise ValueError(f"Node {node.node_id!r} requires finite canvas coordinates")


def _validate_bindings(
    edges: list[DeskEdge],
    inputs: Mapping[str, dict[str, PortSpec]],
    outputs: Mapping[str, dict[str, PortSpec]],
    predecessors: Mapping[str, set[str]],
) -> None:
    ancestors: dict[str, set[str]] = {}
    bound: set[tuple[str, str]] = set()
    links: set[tuple[str, str, str, str]] = set()
    for edge in edges:
        binding = edge.binding
        assert binding is not None
        source, target = edge.source, edge.target
        if not isinstance(binding.output_port, str) or binding.output_port not in outputs[source]:
            raise ValueError(f"Unknown output port {binding.output_port!r} on {source!r}")
        if not isinstance(binding.input_port, str) or binding.input_port not in inputs[target]:
            raise ValueError(f"Unknown input port {binding.input_port!r} on {target!r}")
        if type(binding.required) is not bool:
            raise ValueError(f"Binding into {target}.{binding.input_port} requires a boolean required flag")
        output, input_port = outputs[source][binding.output_port], inputs[target][binding.input_port]
        if output.schema != input_port.schema:
            raise ValueError(f"Incompatible port schemas: {source}.{output.name} -> {target}.{input_port.name}")
        if target not in ancestors:
            ancestors[target] = _reachable(predecessors, target) - {target}
        if source not in ancestors[target]:
            raise ValueError(f"Data source {source!r} is not a control ancestor of {target!r}")
        link = (source, output.name, target, input_port.name)
        input_key = (target, input_port.name)
        if link in links or (input_key in bound and not input_port.multiple):
            raise ValueError(f"Duplicate data binding into {target}.{input_port.name}")
        links.add(link)
        bound.add(input_key)


def _require_aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")


class EvidenceKind(StrEnum):
    """The semantic class of a ledger entry."""

    OBSERVATION = "observation"
    COMPUTATION = "computation"
    ANALYSIS = "analysis"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True, kw_only=True)
class ArtifactRef:
    """Identify a versioned node output and its verifying content digest."""

    node_id: str
    port: str
    locator: str
    schema: str
    revision: int
    content_hash: str
    snapshot_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class EvidenceRecord:
    """An attributable, immutable observation, computation, analysis or failure.

    Attributes:
        evidence_id: Stable ID within the run ledger.
        kind: The record's semantic class.
        subject: Canonical instrument, entity or series identity.
        source: Provider, producer or engine identity.
        locator: Original document, tool result or artifact location.
        value: Structured payload using finite JSON values.
        retrieved_at: Time the source was fetched or the record produced.
        content_hash: Digest of the content verified by the publisher.
        visibility: Node IDs allowed to receive this entry. Empty grants no node access.
        observed_at: Time the value describes, if known.
        available_at: Earliest evidenced time the value was available, if known.
        venue: Source market or venue, where relevant.
        field: Source metric or field name.
        unit: Measurement or reporting unit.
        currency: Currency of the value, where relevant.
        adjustment: Adjustment basis, where relevant.
        parent_evidence_ids: Input or supporting evidence IDs.
        execution_receipt: Reference to recorded execution for computations.
    """

    evidence_id: str
    kind: EvidenceKind
    subject: str
    source: str
    locator: str
    value: EvidenceValue
    retrieved_at: datetime
    content_hash: str
    visibility: frozenset[str]
    observed_at: datetime | None = None
    available_at: datetime | None = None
    venue: str | None = None
    field: str | None = None
    unit: str | None = None
    currency: str | None = None
    adjustment: str | None = None
    parent_evidence_ids: frozenset[str] = frozenset()
    execution_receipt: ArtifactRef | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", EvidenceKind(self.kind))
        object.__setattr__(self, "value", _freeze_value(self.value))
        object.__setattr__(self, "visibility", _freeze_ids(self.visibility, "visibility"))
        object.__setattr__(
            self, "parent_evidence_ids", _freeze_ids(self.parent_evidence_ids, "parent_evidence_ids"),
        )
        _require_aware(self.retrieved_at, "retrieved_at")
        for name, value in (("observed_at", self.observed_at), ("available_at", self.available_at)):
            if value is not None:
                _require_aware(value, name)


@dataclass(frozen=True, slots=True, kw_only=True)
class Snapshot:
    """Immutable membership of one published ledger version, with its lineage."""

    snapshot_id: str
    version: int
    evidence_ids: frozenset[str]
    parent_snapshot_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_ids", _freeze_ids(self.evidence_ids, "evidence_ids"))


@dataclass(frozen=True, slots=True, kw_only=True)
class EvidenceProjection:
    """Authorized records projected for one or more authorized consumers.

    Attributes:
        snapshot_id: Backing snapshot identity.
        version: Backing snapshot revision.
        as_of: Cutoff for point-in-time evidence.
        projection_hash: Digest of the exact projected evidence, shared by both debate seats.
        records: Only the records selected for the consumer.
    """

    snapshot_id: str
    version: int
    as_of: datetime
    projection_hash: str
    records: tuple[EvidenceRecord, ...]

    def __post_init__(self) -> None:
        _require_aware(self.as_of, "as_of")
        _freeze_tuples(self, records=EvidenceRecord)


@dataclass(frozen=True, slots=True, kw_only=True)
class RefetchSelector:
    """Finite subjects, fields and result cap for a registered late-bound data need.

    Time and market qualifiers refine the registered data surface. The collect
    controller applies the port's own subject, time, pagination and permission
    limits to this selection. Time bounds are inclusive instants.
    """

    subjects: tuple[str, ...]
    fields: tuple[str, ...]
    limit: int
    as_of: datetime | None = None
    start: datetime | None = None
    end: datetime | None = None
    venue: str | None = None
    interval: str | None = None
    currency: str | None = None
    adjustment: str | None = None

    def __post_init__(self) -> None:
        _freeze_tuples(self, subjects=str, fields=str)
        for values in (self.subjects, self.fields):
            if not values or not all(values):
                raise ValueError("A refetch requires explicit, non-empty subjects and fields")
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("A refetch requires a positive result limit")
        for name, value in (("as_of", self.as_of), ("start", self.start), ("end", self.end)):
            if value is not None:
                _require_aware(value, name)
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("Refetch start must not follow end")


@dataclass(frozen=True, slots=True, kw_only=True)
class RefetchRequest:
    """Request registered data through one of the requesting node's input ports."""

    need_id: str
    node_id: str
    port: str
    selector: RefetchSelector
    reason: str


class EvidenceLedger(Protocol):
    """Run-scoped ledger with controller-only writes and authorized node projections."""

    def publish(self, records: tuple[EvidenceRecord, ...], *, parent_snapshot_id: str | None) -> Snapshot:
        """Validate a batch and atomically publish a successor to the current head.

        Args:
            records: New evidence the collect controller has verified.
            parent_snapshot_id: Expected head, or None for the first publication.

        Returns:
            Published snapshot, with prior evidence retained.

        Raises:
            ValueError: If the parent is stale or evidence cannot be appended.
        """
        ...

    def get_snapshot(self, snapshot_id: str | None = None) -> Snapshot:
        """Look up a published version for the controller.

        Args:
            snapshot_id: Pinned snapshot ID, or None for the current head.

        Returns:
            Stored snapshot membership.

        Raises:
            LookupError: If the requested snapshot has not been published.
        """
        ...

    def project(self, snapshot_id: str, *, node_id: str) -> EvidenceProjection:
        """Return a pinned evidence view for an authorized node.

        Args:
            snapshot_id: Published snapshot to read.
            node_id: Consumer selected by the controller.

        Returns:
            Projection filtered by current grants, evidence visibility and the run's
            point-in-time cutoff. Unknown availability cannot establish a historical fact.

        Raises:
            LookupError: If the snapshot or node is unknown.
            PermissionError: If the consumer is not authorized to request a projection.
        """
        ...

    def submit_refetch(self, request: RefetchRequest) -> None:
        """Queue an authorized request for the collect controller, idempotently.

        Args:
            request: Request scoped to a registered need and the consumer's bound port.

        Raises:
            ValueError: If the request falls outside its declared selector or refetch limits.
            PermissionError: If the requesting node cannot request data at that port.
        """
        ...


class NumericRole(StrEnum):
    """Declare how to interpret numbers in a paragraph."""

    OBSERVED = "observed"
    COUNT = "count"
    PROPOSED = "proposed"
    JUDGMENT = "judgment"


class ProposedKind(StrEnum):
    """Supported kinds of explicitly declared decision values."""

    TARGET = "target"
    POSITION = "position"
    STOP = "stop"
    SCORE = "score"
    PROBABILITY = "probability"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposedValue:
    """Declare a decision value in the same units and scale as its display.

    Args:
        value: Finite number as displayed. For example, use 5 for 5%.
        kind: Decision use of this value.

    Raises:
        ValueError: If the number or kind is invalid.
    """

    value: int | float
    kind: ProposedKind

    def __post_init__(self) -> None:
        if type(self.value) not in (int, float) or (type(self.value) is float and not isfinite(self.value)):
            raise ValueError("A proposed value must be a finite JSON number")
        object.__setattr__(self, "kind", ProposedKind(self.kind))


def _freeze_numeric_fields(instance) -> None:
    if not isinstance(instance.proposed_values, (tuple, list)):
        raise ValueError("proposed_values must be a list of declared values")
    try:
        proposals = tuple(
            ProposedValue(**item) if isinstance(item, dict) else item for item in instance.proposed_values
        )
    except TypeError as exc:
        raise ValueError("Each proposed value requires value and kind") from exc
    if any(not isinstance(item, ProposedValue) for item in proposals):
        raise ValueError("Each proposed value requires value and kind")
    if proposals and instance.role not in {NumericRole.PROPOSED, NumericRole.JUDGMENT}:
        raise ValueError("Only proposal and judgment segments can declare proposed values")
    object.__setattr__(instance, "proposed_values", proposals)
    _freeze_tuples(instance, list_path=str, allow_none=True)
    if instance.list_path is not None and instance.role is not NumericRole.COUNT:
        raise ValueError("Only a count can declare list_path")


@dataclass(frozen=True, slots=True, kw_only=True)
class Claim:
    """Evidence-backed assertion and the condition that would reverse it.

    A claim outside debate may leave its side unset.
    """

    claim_id: str
    side: DebateSide | None
    text: str
    evidence_ids: tuple[str, ...]
    reversal_condition: str
    role: NumericRole = NumericRole.OBSERVED
    proposed_values: tuple[ProposedValue, ...] = ()
    list_path: tuple[str, ...] | None = None
    unverified: bool = False

    def __post_init__(self) -> None:
        if self.side is not None:
            object.__setattr__(self, "side", DebateSide(self.side))
        object.__setattr__(self, "role", NumericRole(self.role))
        _freeze_tuples(self, evidence_ids=str)
        _freeze_numeric_fields(self)


class RebuttalStance(StrEnum):
    """Permitted responses to an opponent's sealed claim."""

    SUPPORT = "support"
    CHALLENGE = "challenge"
    CONCEDE = "concede"
    INSUFFICIENT = "insufficient"


@dataclass(frozen=True, slots=True, kw_only=True)
class Rebuttal:
    """An attributed response with references to supporting evidence."""

    target_claim_id: str
    side: DebateSide
    stance: RebuttalStance
    text: str
    evidence_ids: tuple[str, ...] = ()
    role: NumericRole = NumericRole.OBSERVED
    proposed_values: tuple[ProposedValue, ...] = ()
    list_path: tuple[str, ...] | None = None
    unverified: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", DebateSide(self.side))
        object.__setattr__(self, "stance", RebuttalStance(self.stance))
        object.__setattr__(self, "role", NumericRole(self.role))
        _freeze_tuples(self, evidence_ids=str)
        _freeze_numeric_fields(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class DebateSpeech:
    """One seat's submission and optional request for shared evidence."""

    claims: tuple[Claim, ...] = ()
    rebuttals: tuple[Rebuttal, ...] = ()
    refetch: RefetchRequest | None = None

    def __post_init__(self) -> None:
        _freeze_tuples(self, claims=Claim, rebuttals=Rebuttal)


@dataclass(frozen=True, slots=True, kw_only=True)
class DebateRound:
    """Sealed round material and the shared evidence version used by both seats."""

    number: int
    snapshot_id: str
    projection_hash: str
    claims: tuple[Claim, ...] = ()
    rebuttals: tuple[Rebuttal, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, claims=Claim, rebuttals=Rebuttal)


@dataclass(frozen=True, slots=True, kw_only=True)
class UnresolvedIssue:
    """An unanswered claim or a missed contribution from a seat."""

    reason: str
    claim_id: str | None = None
    side: DebateSide | None = None

    def __post_init__(self) -> None:
        if self.side is not None:
            object.__setattr__(self, "side", DebateSide(self.side))


@dataclass(frozen=True, slots=True, kw_only=True)
class DebateOutcome:
    """Published rounds and unresolved items forwarded to review and report."""

    rounds: tuple[DebateRound, ...]
    unresolved: tuple[UnresolvedIssue, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, rounds=DebateRound, unresolved=UnresolvedIssue)


class DebateSpeaker(Protocol):
    """Model-independent interface for one seat, with read-only evidence."""

    def speak(
        self,
        *,
        topic: str,
        side: DebateSide,
        round_number: int,
        projection: EvidenceProjection,
        opponent_claims: tuple[Claim, ...],
    ) -> DebateSpeech:
        """Submit a seat's material for one round.

        Args:
            topic: Question fixed by the controller for both seats.
            side: Speaking seat.
            round_number: One-based round number.
            projection: The authorized evidence shared by both seats.
            opponent_claims: Empty in the opening round. Later rounds receive the
                other side's sealed claims only after the opening barrier.

        Returns:
            Proposed claims, responses and any request for shared evidence.
        """
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Reservation:
    """Admitted request identified across retries and recovery."""

    reservation_id: str
    node_id: str
    allocation: Allocation


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRecord:
    """One settlement's observed usage, kept distinct from its reservation.

    Attributes:
        reservation_id: Stable identity of the associated reservation.
        node_id: Node charged by this settlement.
        used: Actual raw tokens, application submissions and elapsed seconds.
        physical_attempts: Transport attempts, including retries, when known.
        io_requests: Deterministic data or computation requests, when known.
        io_bytes: Deterministic data or computation bytes transferred, when known.
        billed_tokens: Provider's billed token count, when known.
        billed_amount: Provider's monetary charge, when known.
        billing_currency: Currency of the monetary charge.
        token_source: Provenance for the raw counts, such as provider or estimated.
    """

    reservation_id: str
    node_id: str
    used: Allocation
    physical_attempts: int | None = None
    io_requests: int | None = None
    io_bytes: int | None = None
    billed_tokens: int | None = None
    billed_amount: Decimal | None = None
    billing_currency: str | None = None
    token_source: str | None = None


class BudgetPool(Protocol):
    """Atomic run-wide admission and accounting with a protected report reserve.

    Implementations initialize from a BudgetProfile. Concurrent research
    reservations cannot consume the report's hold or its final time window.
    Wall-clock limits use elapsed time and the run deadline, including when
    reservations overlap.
    """

    def reserve(
        self,
        node_id: str,
        allocation: Allocation,
        *,
        reservation_id: str,
        for_report: bool = False,
    ) -> Reservation | None:
        """Atomically reserve resources before submitting work.

        Args:
            node_id: Node requesting execution.
            allocation: Concrete request estimate, including full input and maximum output.
            reservation_id: Idempotency key for this submission. A new
                application submission, including a retry, needs a new key.
            for_report: Trusted caller identifies the fixed report node as the consumer.

        Returns:
            The reservation on admission, or None when limits bar admission.

        Raises:
            ValueError: If the request is invalid or the key is reused for different work.
        """
        ...

    def settle(self, usage: UsageRecord) -> None:
        """Atomically charge actual usage and reconcile the unused reservation.

        Late results may settle usage after publication. Charge measured usage
        even if it exceeded the estimate. Replaying the same settlement does
        not charge twice.

        Args:
            usage: Observed usage for the matching reservation.

        Raises:
            LookupError: If the reservation is unknown.
            ValueError: If the settlement conflicts with the reservation or its prior terminal state.
        """
        ...

    def release(self, reservation_id: str) -> None:
        """Atomically return a reservation which incurred no usage.

        Unknown in-flight outcomes keep their hold; an already released key
        may be released again without restoring its allocation twice.

        Args:
            reservation_id: Identity returned by reserve.

        Raises:
            LookupError: If the reservation is unknown.
            ValueError: If the reservation has already been charged.
        """
        ...


class NodeStatus(StrEnum):
    """Terminal status of a Desk node."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    BUDGET_EXHAUSTED = "budget_exhausted"


@dataclass(frozen=True, slots=True, kw_only=True)
class NodeGap:
    """Missing or invalid input or output, with its reason and traceable references."""

    reason: str
    port: str | None = None
    need_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    declared: bool = False  # Verified absence from the bound historical pack.

    def __post_init__(self) -> None:
        _freeze_tuples(self, evidence_ids=str)


@dataclass(frozen=True, slots=True, kw_only=True)
class NodeResult:
    """Terminal node status, inspectable outputs, gaps and settled usage."""

    node_id: str
    status: NodeStatus
    artifacts: tuple[ArtifactRef, ...] = ()
    claims: tuple[Claim, ...] = ()
    gaps: tuple[NodeGap, ...] = ()
    usage: tuple[UsageRecord, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", NodeStatus(self.status))
        _freeze_tuples(self, artifacts=ArtifactRef, claims=Claim, gaps=NodeGap, usage=UsageRecord)


_Struct = TypeVar("_Struct")


def _read_struct(
    cls: type[_Struct], value: object, **converters: Callable[[object], object],
) -> _Struct:
    if isinstance(value, cls):
        return value
    if not isinstance(value, Mapping):
        raise ValueError(f"{cls.__name__} requires a mapping")
    values = dict(value)
    for key, convert in converters.items():
        if key in values and values[key] is not None:
            values[key] = convert(values[key])
    try:
        return cls(**values)
    except TypeError as exc:
        raise ValueError(f"Invalid {cls.__name__} fields: {exc}") from exc


def _read_many(value: object, parse: Callable[[object], _Struct]) -> tuple[_Struct, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("Expected a list or tuple in Desk definition")
    return tuple(parse(item) for item in value)


def _read_node(value: object) -> DeskNode:
    def lenses(items: object) -> tuple[LensRef, ...]:
        return _read_many(items, lambda item: _read_struct(LensRef, item))

    def ports(items: object) -> tuple[PortSpec, ...]:
        return _read_many(items, lambda item: _read_struct(PortSpec, item))

    def parameters(raw: object) -> NodeParameters:
        return _read_struct(
            NodeParameters, raw,
            seats=lambda items: _read_many(
                items, lambda item: _read_struct(DebateSeat, item, lenses=lenses),
            ),
            compute=lambda items: _read_many(items, lambda item: _read_struct(ComputeJob, item)),
        )

    return _read_struct(
        DeskNode, value,
        role_ref=lambda raw: _read_struct(RoleRef, raw), lenses=lenses,
        inputs=ports, outputs=ports, parameters=parameters,
        data_requirements=lambda items: _read_many(items, lambda item: _read_struct(DataRequirement, item)),
        budget_override=lambda raw: _read_struct(Allocation, raw),
        position=lambda raw: _read_struct(LayoutPosition, raw),
        execution=lambda raw: _read_struct(ExecutionSettings, raw),
    )


def _read_edge(value: object) -> DeskEdge:
    return _read_struct(DeskEdge, value, binding=lambda raw: _read_struct(PortBinding, raw))


def _read_as_of(value: object) -> object:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


def validate_definition(definition: DeskDefinition | Mapping[str, object]) -> DeskDefinition:
    """Validate a normalized Desk workflow, constructing immutable types if needed.

    A mapping uses the dataclass field names at every level. Authoring syntax,
    role catalog resolution and runtime authorization belong to the caller.

    Args:
        definition: A constructed definition or equivalent nested mapping.

    Returns:
        A validated immutable definition.

    Raises:
        ValueError: If fields, dependencies, endpoints or port bindings are invalid.
    """
    checked = _read_struct(
        DeskDefinition, definition,
        nodes=lambda items: _read_many(items, _read_node),
        edges=lambda items: _read_many(items, _read_edge),
        variables=lambda items: _read_many(items, lambda item: _read_struct(VariableSpec, item)),
        as_of=_read_as_of, budget_override=lambda raw: _read_struct(Allocation, raw),
    )
    _validate_graph(checked)
    return checked
