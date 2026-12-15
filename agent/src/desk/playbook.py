"""Compile Desk authoring definitions into instructions for the research lead."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace

from src.desk.contracts import (
    Allocation, DEFAULT_DEBATE_ROUNDS, ExecutionSettings, DebateSeat, DebateSide, DeskDefinition, DeskNode, NodeKind, RoleCard, RoleMode, validate_definition,
)
from src.desk.definitions import (
    _compile_document, _control_predecessors, _control_stages, _effective, _find_mode, load_role_card,
)
from src.desk.nodes import _RESEARCH_MODULES
from src.tools.redaction import redact_payload

_ROLE_FOR_KIND = {
    NodeKind.DEBATE: "builtin/bull_bear_debate",
    NodeKind.REVIEW: "builtin/independent_review",
    NodeKind.CHAIR: "builtin/chair_decision",
}
_REQUIRED_ROLES = frozenset((_ROLE_FOR_KIND[NodeKind.REVIEW], _ROLE_FOR_KIND[NodeKind.CHAIR]))
_VARIABLE = re.compile(r"(?<!\{)\{([^{}\n]+)\}(?!\})")


@dataclass(frozen=True, slots=True)
class _RoleBinding:
    revision: int
    tools: tuple[str, ...]
    skills: tuple[str, ...]
    requires_compute: bool


def _role_binding(card: RoleCard, mode: RoleMode | None) -> _RoleBinding:
    tools = {need.tool_name for need in _effective(card, mode, "data_requirements")}
    return _RoleBinding(
        card.revision, tuple(sorted(tools & _RESEARCH_MODULES.keys())),
        _effective(card, mode, "skills"), _effective(card, mode, "requires_compute"),
    )


@dataclass(frozen=True)
class PlaybookStep:
    """A delegable research step with suggested ordering and completion criteria.

    Attributes:
        step_id: Stable step identity within the playbook.
        role_id: Namespaced role card for the child agent.
        instruction: Task instructions with research inputs supplied.
        parallel_group: Steps that may be delegated together.
        blind_group: Openings that receive shared evidence without each other's answers.
        required: Whether the lead needs this step for a complete report.
        after: Step IDs whose results are expected to inform this step.
        mode: Selected role-card mode, including the seat of a native debate.
        role_binding: Effective role capabilities captured at compile or submission time.
        requested_by: Seat that initiated this follow-up, or the lead.
        brief: One model request, with tools disabled, for a focused follow-up.
        independent: Withhold earlier opinions during a fresh calculation.
        consulted: Original seat when a follow-up addresses a peer.
        budget_override: Explicit caps independent of the scheduler's allocation.
        budget_node: Source node shared by its seats and follow-up attempts.
    """

    step_id: str
    role_id: str
    instruction: str
    parallel_group: str | None
    blind_group: str | None
    required: bool
    after: tuple[str, ...]
    mode: str | None = None
    role_binding: _RoleBinding | None = None
    execution: ExecutionSettings | None = None
    tool_allowlist: tuple[str, ...] | None = None
    skill_allowlist: tuple[str, ...] | None = None
    handoffs: tuple[dict, ...] = ()
    evidence_handoffs: tuple[dict, ...] = ()
    requested_by: str | None = None
    consulted: str | None = None
    brief: bool = False
    independent: bool = False
    budget_override: Allocation | None = None
    budget_node: str | None = None


@dataclass(frozen=True)
class Playbook:
    """Instructions for the lead to conduct and report a Desk research run.

    Attributes:
        definition_id: Stable source definition identity.
        revision: Revision of the definition used to compile the playbook.
        title: Definition display title.
        goal: Research objective and resolved user inputs.
        steps: Ordered delegation instructions.
        report_sections: Ordered headings for the final report.
        language: Requested output language.
        decision_sections: Exact report section headings declared as decisions.
        final_report_instruction: Caller-supplied requirements for the final report.
        research_task: Resolved objective before a caller adds report instructions.
        identity_request: Original user text and explicit inputs trusted to seed the run's identity.
        adaptive: Allow bounded cooperation and edits to pending dependencies.
        deliver_by: Seat that authors the report after research, or None for the lead.
        synthesis_only: Use the terminal author for judgment without a separate research attempt.
        supplied_only: Limit the team to the task and peer analysis without external tools.
        lead_budget_override: Explicit report node limits for the lead.
        locked: Seats whose connections and scope are protected during research.
    """

    definition_id: str
    revision: int
    title: str
    goal: str
    steps: tuple[PlaybookStep, ...]
    report_sections: tuple[str, ...]
    language: str
    decision_sections: tuple[str, ...] = ()
    final_report_instruction: str = ""
    identity_request: str = ""
    research_task: str = ""
    lead_execution: ExecutionSettings | None = None
    lead_handoffs: tuple[dict, ...] = ()
    lead_evidence_handoffs: tuple[dict, ...] = ()
    adaptive: bool = False
    deliver_by: str | None = None
    locked: tuple[str, ...] = ()
    synthesis_only: bool = False
    supplied_only: bool = False
    lead_budget_override: Allocation | None = None


def _research_steps(book: Playbook) -> dict[str, PlaybookStep]:
    """Resolve research obligations before scheduling or allocating any run resources."""
    steps = {s.step_id: s for s in book.steps}
    author = book.deliver_by
    if book.supplied_only and (
        book.lead_handoffs or book.lead_evidence_handoffs or any(
            s.handoffs or s.evidence_handoffs or s.tool_allowlist or s.skill_allowlist for s in book.steps
        )
    ):
        raise ValueError("supplied_only cannot run explicit tools or artifact handoffs")
    if book.synthesis_only:
        if author not in steps:
            raise ValueError("synthesis_only requires a named report author")
        seat = steps[author]
        if (seat.blind_group or seat.handoffs or seat.evidence_handoffs
                or any(author in s.after for s in book.steps)
                or any(h["source"] == author for h in (*book.lead_handoffs, *book.lead_evidence_handoffs))):
            raise ValueError("synthesis_only needs an individual terminal seat without research handoffs")
        steps[author] = replace(seat, required=False)
        for key in seat.after:
            steps[key] = replace(steps[key], required=True)
        if not any(s.required for s in steps.values()):
            raise ValueError("synthesis_only requires a separate research contributor")
    elif author:
        steps[author] = replace(steps[author], required=True)
    return steps


def _variables(definition: DeskDefinition, user_vars: dict[str, str]) -> dict[str, str]:
    declared = {variable.name for variable in definition.variables}
    if undeclared := user_vars.keys() - declared:
        raise ValueError(f"Undeclared Desk inputs: {', '.join(sorted(undeclared))}")
    values = {}
    for variable in definition.variables:
        if variable.name in user_vars:
            value = user_vars[variable.name]
            if not isinstance(value, str):
                raise ValueError(f"Desk input {variable.name!r} must be a string")
        else:
            value = str(variable.default) if variable.default is not None else None
        if variable.required and (value is None or not value.strip()):
            raise ValueError(f"Missing Desk input {variable.name!r}")
        if value is not None:
            values[variable.name] = value
    return redact_payload(values)


def _render(text: str, values: Mapping[str, str]) -> str:
    # Resolve declared names only. Preserve JSON, code, and unresolved legacy inputs.
    return _VARIABLE.sub(lambda match: values.get(match[1], match[0]), text)


def _card_variables(values: Mapping[str, str]) -> tuple[re.Pattern[str], dict[str, str]]:
    # The shipped cards use human-readable references inherited from swarm.
    phrases = {f"the {prefix} {name.replace('_', ' ').casefold()}": value
               for name, value in values.items() if value.strip() for prefix in ("requested", "stated")}
    if values.get("goal"):
        phrases["the research objective"] = values["goal"]
    alternatives = "|".join(re.escape(phrase) for phrase in sorted(phrases, key=len, reverse=True))
    pattern = re.compile(
        rf"{_VARIABLE.pattern}|\b(?:{alternatives})\b" if alternatives else _VARIABLE.pattern,
        re.IGNORECASE,
    )
    return pattern, phrases


def _heading(name: str) -> str:
    label = name.replace("_", " ").replace("-", " ")
    return label[:1].upper() + label[1:]


def _instructions(node: DeskNode, card: RoleCard, seat: DebateSeat | None, mode: RoleMode | None) -> str:
    methods = list(card.methods)
    if mode and mode.methods:
        methods.extend(mode.methods)
    if node.custom_instructions:
        methods.append(node.custom_instructions)
    lenses = node.lenses + (seat.lenses if seat else ())
    skills = mode.skills if mode and mode.skills is not None else card.skills
    if skills or lenses:
        methods.append("Skills: " + ", ".join(dict.fromkeys((*skills, *(lens.skill for lens in lenses)))))
    if lenses:
        methods.append("Investor lenses: " + ", ".join(lens.ref for lens in lenses))
    if node.parameters.compute:
        methods.append("Declared computations: " + ", ".join(
            f"{job.job} via {job.tool}" + (f" when {job.when}" if job.when else "")
            for job in node.parameters.compute
        ))
    title = f"{card.name_en} ({mode.name.replace('_', ' ')})" if mode else card.name_en
    return "\n\n".join([title, *methods])


def compile_playbook(
    definition: DeskDefinition | Mapping[str, object], user_vars: dict[str, str], language: str,
    *, user_request: str | None = None,
) -> Playbook:
    """Build a research playbook from a template, saved definition or migration.

    Args:
        definition: Authoring document (including optional playbook settings), or
            a compiled Desk graph. Use `load_definition_document` for saved edits.
        user_vars: Run inputs keyed by declared variable name.
        language: Requested language, passed through unchanged.
        user_request: Original user text from a trusted caller. Pass an empty
            string if the user supplied only variables. Omit for agent-authored inputs.

    Returns:
        A playbook with soft prerequisites and explicit delegation groups.

    Raises:
        ValueError: If the definition, referenced cards or input values are invalid.
    """
    if isinstance(definition, DeskDefinition):
        graph = validate_definition(definition)
        options = None
    else:
        graph, options = _compile_document(definition)
    values = _variables(graph, user_vars)
    # A task-only workflow already supplies the literal goal as the objective.
    # Do not repeat it in every assignment and again in the lead's input.
    task_only = graph.definition_id.startswith("user/") and values.keys() == {"goal"} and not (options and options.goal)
    named_inputs = {} if task_only else values
    inputs = "\n".join(f"{name}: {value}" for name, value in named_inputs.items())
    context = f"Research inputs:\n{inputs}" if inputs else ""
    title = (graph.display_name or "").strip() or _heading(graph.definition_id.rsplit("/", 1)[-1])
    objective = options.goal if options and options.goal else values.get("goal") or values.get("analysis_request")
    report = next(node for node in graph.nodes if node.kind is NodeKind.REPORT)
    sections = options.report_sections if options else None
    decisions = options.decision_sections if options else ()
    if sections is None:
        sections = tuple(_heading(port.name) for port in report.inputs)
        decisions = tuple(_heading(port.name) for port in report.inputs if port.schema == "decision/v1")

    nodes = {node.node_id: node for node in graph.nodes if node.kind not in (NodeKind.COLLECT, NodeKind.REPORT)}
    explicit_stages = options.stages if options else None
    stages = explicit_stages if explicit_stages is not None else _control_stages(graph)
    parents = _control_predecessors(graph)
    bindings: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for edge in graph.edges:
        if edge.binding is not None and edge.target in bindings:
            bindings[edge.target].append(edge.source)
    required = (options.required or {}) if options else {}
    pair_by_role = {node_id: pair for pair in (options.blind_pairs if options else ()) for node_id in pair}
    pair_rounds = (options.pair_rounds or {}) if options else {}
    interpolate, card_values = _card_variables(values)
    cards: dict[str, RoleCard] = {}
    completed_by: dict[str, tuple[str, ...]] = {}
    reserved_ids = {node.node_id for node in graph.nodes}
    steps: list[PlaybookStep] = []

    def reserve(base: str) -> str:
        step_id = base
        index = 2
        while step_id in reserved_ids:
            step_id = f"{base}_{index}"
            index += 1
        reserved_ids.add(step_id)
        return step_id

    def after(node_ids: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(step_id for node_id in node_ids for step_id in completed_by.get(node_id, ())))

    def step(
        node_id: str, step_id: str, group: str | None, dependencies: tuple[str, ...],
        *, side: DebateSide | None = None, blind: bool = False,
    ) -> PlaybookStep:
        node = nodes[node_id]
        role_id = node.role_ref.role_id if node.role_ref else _ROLE_FOR_KIND[node.kind]
        if role_id not in cards:
            try:
                cards[role_id] = load_role_card(role_id)
            except OSError as exc:
                raise ValueError(f"Cannot load Desk role {role_id!r}") from exc
        card = cards[role_id]
        if node.role_ref and node.role_ref.revision != card.revision:
            raise ValueError(f"Desk role {role_id!r} no longer has revision {node.role_ref.revision}")
        seat = next((seat for seat in node.parameters.seats if seat.side is side), None)
        mode_name = seat.mode if seat and seat.mode is not None else node.mode
        mode = _find_mode(card, mode_name, f"step {step_id}")
        if mode is None and node.kind is NodeKind.DEBATE and side is not None:
            mode = next((mode for mode in card.modes if mode.name == side.value), None)
        must_do = bool(graph.migrated_from) or node.kind in _ROLE_FOR_KIND or role_id in _REQUIRED_ROLES or side is not None
        # Apply both forms in one pass so inserted user text stays literal.
        instructions = interpolate.sub(
            lambda match: (values.get(match[1], match[0]) if match[1] is not None
                           else card_values.get(match[0].casefold(), match[0])),
            _instructions(node, card, seat, mode),
        )
        if side is not None:
            assignment = (
                f"Present the {side.value} opening independently using only the task and shared evidence."
                if blind else
                f"Write the {side.value} rebuttal using the two sealed openings. Address opposing claims and record concessions."
            )
            instructions = f"{assignment}\n\n{instructions}"
        evidence_handoffs = []
        for handoff in node.evidence_handoffs:
            origins = completed_by.get(handoff["source"], ())
            if blind or len(origins) != 1 or origins[0] not in dependencies:
                raise ValueError(f"Step {step_id} evidence handoff must name a direct, non-blind upstream step")
            evidence_handoffs.append({**handoff, "source": origins[0]})
        handoffs = []
        for handoff in node.handoffs:
            origins = completed_by.get(handoff["source"], ())
            if blind or len(origins) != 1 or origins[0] not in dependencies:
                raise ValueError(f"Step {step_id} handoff must name a direct, non-blind upstream step")
            handoffs.append({**handoff, "source": origins[0]})
        return PlaybookStep(
            step_id, role_id, "\n\n".join(part for part in (instructions, context) if part), group,
            group if blind else None, required.get(node_id, must_do), dependencies, mode=mode.name if mode else None,
            role_binding=_role_binding(card, mode), execution=node.execution,
            budget_override=node.budget_override, budget_node=node_id if node.budget_override else None,
            tool_allowlist=node.tool_allowlist, skill_allowlist=node.skill_allowlist, handoffs=tuple(handoffs),
            evidence_handoffs=tuple(evidence_handoffs),
        )

    for stage_index, stage in enumerate(stages):
        previous = stages[stage_index - 1] if stage_index else ()
        earlier = set(completed_by)
        ordinary = tuple(node_id for node_id in stage if
                         node_id not in pair_by_role and nodes[node_id].kind is not NodeKind.DEBATE)
        group = f"stage:{stage_index + 1}" if len(ordinary) > 1 else None
        for node_id in stage:
            if node_id in completed_by:
                continue
            native_debate = nodes[node_id].kind is NodeKind.DEBATE
            pair = pair_by_role.get(node_id)
            members = pair or (node_id,)
            order_from = previous if explicit_stages is not None else tuple(
                parent for member in members for parent in parents[member]
            )
            evidence_from = tuple(
                source for member in members for source in bindings[member] if source in earlier
            )
            dependencies = after(order_from + evidence_from)
            if not native_debate and pair is None:
                steps.append(step(node_id, node_id, group, dependencies))
                completed_by[node_id] = (node_id,)
                continue
            bull, bear = (node_id, node_id) if pair is None else pair
            openings = (reserve(f"{node_id}_bull"), reserve(f"{node_id}_bear")) if native_debate else (bull, bear)
            rounds = nodes[node_id].parameters.rounds if native_debate else pair_rounds.get(bull)
            batches = [(True, openings, dependencies)]
            if (rounds or DEFAULT_DEBATE_ROUNDS) > 1:
                rebuttals = tuple(reserve(f"{opening}_rebuttal") for opening in openings)
                batches.append((False, rebuttals, openings))
            for blind, batch, prerequisites in batches:
                debate_group = f"{'blind' if blind else 'rebuttal'}:{node_id}"
                steps.extend(step(member, step_id, debate_group, prerequisites, side=side, blind=blind)
                             for member, step_id, side in zip((bull, bear), batch, DebateSide, strict=True))
            for member in members:
                completed_by[member] = batches[-1][1]

    goal = _render(objective, values) if options and options.goal else objective or title
    identity_request = ""
    if user_request is not None:
        trusted_inputs = (redact_payload(user_request), *(values[name] for name in user_vars))
        identity_request = "\n".join(filter(None, trusted_inputs))
    task = "\n\n".join(part for part in (goal, context) if part)
    report = next(node for node in graph.nodes if node.kind is NodeKind.REPORT)
    lead_evidence_handoffs = []
    for handoff in report.evidence_handoffs:
        origins = completed_by.get(handoff["source"], ())
        if len(origins) != 1 or handoff["source"] not in parents[report.node_id]:
            raise ValueError("Report evidence handoff must name a direct upstream step")
        lead_evidence_handoffs.append({**handoff, "source": origins[0]})
    lead_handoffs = []
    for handoff in report.handoffs:
        origins = completed_by.get(handoff["source"], ())
        if len(origins) != 1 or handoff["source"] not in parents[report.node_id]:
            raise ValueError("Report handoff must name a direct upstream step")
        lead_handoffs.append({**handoff, "source": origins[0]})
    writer = options.deliver_by if options else None
    # A debate node expands into two seats. A named pair keeps the selected side.
    if writer and nodes[writer].kind is NodeKind.DEBATE:
        raise ValueError("Choose an individual seat for delivery, not a two-sided debate")
    locked = tuple(dict.fromkeys(
        seat for key in (options.locked if options else ())
        for seat in ((key,) if nodes[key].kind is not NodeKind.DEBATE else ()) + completed_by[key]
    ))
    book = Playbook(
        graph.definition_id, graph.revision, title, task,
        tuple(steps), tuple(_render(section, values) for section in sections), language,
        tuple(_render(section, values) for section in decisions),
        identity_request=identity_request, research_task=task,
        synthesis_only=bool(options and options.synthesis_only), supplied_only=bool(options and options.supplied_only),
        adaptive=bool(options and options.adaptive), deliver_by=writer, locked=locked,
        lead_execution=report.execution, lead_budget_override=report.budget_override, lead_handoffs=tuple(lead_handoffs),
        lead_evidence_handoffs=tuple(lead_evidence_handoffs),
    )
    return replace(book, steps=tuple(_research_steps(book).values()))
