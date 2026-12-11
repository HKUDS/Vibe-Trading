"""Construction, immutability and graph validation of Desk Phase 0 contracts."""

from dataclasses import FrozenInstanceError, asdict, replace
from datetime import datetime, timezone

import pytest

from src.desk.contracts import (
    DEFAULT_BUDGET_PROFILE,
    MAX_CUSTOM_INSTRUCTIONS_LENGTH,
    Allocation,
    ArtifactRef,
    Claim,
    DataRequirement,
    DebateOutcome,
    DebateRound,
    DebateSide,
    DebateSpeech,
    DeskDefinition,
    DeskEdge,
    DeskNode,
    EvidenceKind,
    EvidenceProjection,
    EvidenceRecord,
    NodeGap,
    NodeKind,
    NodeResult,
    NodeStatus,
    PortSpec,
    Rebuttal,
    RebuttalStance,
    RefetchRequest,
    RefetchSelector,
    Reservation,
    RoleCard,
    RoleMode,
    RoleRef,
    Snapshot,
    UnresolvedIssue,
    UsageRecord,
    validate_definition,
)


@pytest.fixture
def raw_definition():
    """Return a branching normalized graph in wire form."""
    return {
        "definition_id": "committee",
        "revision": 3,
        "as_of": "2026-12-10T12:00:00Z",
        "budget_override": {"tokens": 100_000},
        "variables": [{"name": "target", "value_type": "instrument"}],
        "nodes": [
            {"node_id": "collect", "kind": "collect",
             "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]},
            {"node_id": "debate", "kind": "debate",
             "role_ref": {"role_id": "builtin/bull_bear_debate", "revision": 2},
             "inputs": [{"name": "facts", "schema": "snapshot/v1"}],
             "data_requirements": [{"need_id": "quotes", "data_surface": "market.quotes", "port": "facts"}],
             "outputs": [{"name": "findings", "schema": "findings/v1"}],
             "parameters": {"rounds": 2, "seats": [
                 {"side": "bull", "mode": "bull", "lenses": [{"ref": "quality"}]},
                 {"side": "bear", "mode": "bear"},
             ]}, "position": {"x": 250, "y": 80}},
            {"node_id": "review", "kind": "review",
             "inputs": [{"name": "facts", "schema": "snapshot/v1"}],
             "outputs": [{"name": "findings", "schema": "findings/v1"}],
             "parameters": {"compute": [{"job": "verify_risk", "tool": "quantlib_call"}]}},
            {"node_id": "report", "kind": "report",
             "inputs": [{"name": "research", "schema": "findings/v1", "multiple": True},
                        {"name": "snapshot", "schema": "snapshot/v1"}]},
        ],
        "edges": [
            {"source": "collect", "target": "debate"},
            {"source": "collect", "target": "review"},
            {"source": "debate", "target": "report"},
            {"source": "review", "target": "report"},
            {"source": "debate", "target": "report", "binding": {
                "output_port": "findings", "input_port": "research",
            }},
            {"source": "review", "target": "report", "binding": {
                "output_port": "findings", "input_port": "research", "required": False,
            }},
            {"source": "collect", "target": "report", "binding": {
                "output_port": "snapshot", "input_port": "snapshot",
            }},
        ],
    }


def test_role_card_pins_methods_modes_and_budget():
    """Card collections are owned by the card and modes can inherit or override them."""
    need = DataRequirement(need_id="bars", data_surface="market.bars", tool_name="get_market_data", required=False)
    methods = ["discounted cash flow"]
    mode = RoleMode(name="relative", methods=["trading multiples"], data_requirements=[])
    card = RoleCard(
        role_id="builtin/valuation", revision=2, name_zh="估值", name_en="Valuation", group="equities",
        methods=methods, modes=[mode], data_requirements=[need], skills=("valuation-model",),
        output_fields=(PortSpec(name="range", schema="valuation/v1"),),
        requires_compute=True, default_budget=Allocation(tokens=18_000), source_refs=("fundamental_research_team",),
    )
    methods.clear()
    assert card.methods == ("discounted cash flow",)
    assert card.modes[0].data_requirements == ()
    assert card.modes[0].output_fields is None
    assert card.data_requirements == (need,)
    assert card.default_budget == Allocation(tokens=18_000)
    with pytest.raises(FrozenInstanceError):
        card.revision = 3


@pytest.mark.parametrize("role_id", ["valuation", "plugin/valuation", "builtin/", "user/a/b", "user/..", "user/a\\b"])
def test_role_ref_rejects_invalid_namespaces(role_id):
    """Reject unnamespaced references and path-like identifiers."""
    with pytest.raises(ValueError, match="builtin/<id> or user/<id>"):
        RoleRef(role_id=role_id, revision=1)
    assert RoleRef(role_id="user/valuation-v2", revision=1).role_id == "user/valuation-v2"


def test_validate_role_node_mode_and_lens(raw_definition):
    """Keep the compiler's pinned role selection on a normalized role node."""
    raw_definition["nodes"][1].update({
        "kind": "role", "role_ref": {"role_id": "user/Valuation.v2", "revision": 4},
        "mode": "relative", "lenses": [{"ref": "quality", "skill": "investor-lenses"}], "parameters": {},
    })
    node = validate_definition(raw_definition).nodes[1]
    assert node.role_ref == RoleRef(role_id="user/Valuation.v2", revision=4)
    assert node.mode == "relative"
    assert node.lenses[0].ref == "quality"


@pytest.mark.parametrize("instructions", ["", " \n\t", 17, "样" * (MAX_CUSTOM_INSTRUCTIONS_LENGTH + 1)])
def test_custom_instructions_must_be_nonempty_bounded_text(instructions):
    """Reject invalid migrated instructions at node construction."""
    with pytest.raises(ValueError, match="custom_instructions"):
        DeskNode(node_id="analysis", kind=NodeKind.REVIEW, custom_instructions=instructions)


def test_migrated_instructions_round_trip_with_definition_provenance(raw_definition):
    """A serialized run definition derives the node source from its definition."""
    raw_definition.update(definition_id="user/migrated", migrated_from="legacy.yaml")
    instructions = "样" * MAX_CUSTOM_INSTRUCTIONS_LENGTH
    raw_definition["nodes"][1]["custom_instructions"] = instructions
    definition = validate_definition(raw_definition)
    assert definition.migrated_from == "legacy.yaml"
    assert definition.nodes[1].custom_instructions == instructions
    assert definition.nodes[1].migration_source == "legacy.yaml"
    assert definition.nodes[0].migration_source is None
    persisted = asdict(definition)
    persisted["nodes"][1]["migration_source"] = "different.yaml"
    assert validate_definition(persisted) == definition


def test_validate_branches_and_transitive_bindings(raw_definition):
    """Parallel roles, fan-in and transitive data bindings are accepted."""
    definition = validate_definition(raw_definition)
    assert isinstance(definition, DeskDefinition)
    assert validate_definition(definition) is definition
    assert definition.as_of == datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    assert definition.nodes[1].kind is NodeKind.DEBATE
    assert definition.nodes[1].parameters.seats[0].lenses[0].skill == "investor-lenses"
    assert definition.nodes[1].position.x == 250
    assert definition.nodes[2].parameters.compute[0].job == "verify_risk"
    assert definition.edges[5].binding.required is False
    assert definition.variables[0].name == "target"
    assert definition.budget_override == Allocation(tokens=100_000)
    raw_definition["nodes"][1]["parameters"]["seats"].clear()
    assert len(definition.nodes[1].parameters.seats) == 2
    with pytest.raises(FrozenInstanceError):
        definition.nodes[1].parameters.rounds = 1


def test_minimal_fixed_endpoints():
    """No intermediate role is required for a structurally valid graph."""
    collect = DeskNode(node_id="start", kind=NodeKind.COLLECT)
    report = DeskNode(node_id="end", kind=NodeKind.REPORT)
    definition = DeskDefinition(
        definition_id="minimal", revision=1, nodes=(collect, report),
        edges=(DeskEdge(source="start", target="end"),),
    )
    assert validate_definition(definition) == definition


@pytest.mark.parametrize(("nodes_to_update", "replacement", "pattern"), [
    (0, None, "exactly one collect"),
    (3, None, "exactly one collect and one report"),
    (1, {"node_id": "other-collect", "kind": "collect"}, "exactly one collect"),
    (2, {"node_id": "other-report", "kind": "report"}, "exactly one collect and one report"),
    (1, {"node_id": "unbound", "kind": "role"}, "requires a role_ref"),
    (1, {"node_id": "review", "kind": "role",
         "role_ref": {"role_id": "builtin/valuation", "revision": 1}}, "duplicate node_id"),
])
def test_validate_bad_node_shapes(raw_definition, nodes_to_update, replacement, pattern):
    """Enforce endpoint count, node identity and role reference presence."""
    if replacement is None:
        raw_definition["nodes"].pop(nodes_to_update)
    else:
        raw_definition["nodes"][nodes_to_update] = replacement
    with pytest.raises(ValueError, match=pattern):
        validate_definition(raw_definition)


@pytest.mark.parametrize(("source", "target", "pattern"), [
    ("report", "collect", "Cycle in Desk dependencies"),
    ("debate", "debate", "Cycle in Desk dependencies"),
    ("collect", "missing", "Unknown edge endpoint"),
    ("collect", "debate", "Duplicate control edge"),
])
def test_validate_bad_control_edges(raw_definition, source, target, pattern):
    """Detect cycles, unknown nodes and repeated dependencies."""
    raw_definition["edges"].append({"source": source, "target": target})
    with pytest.raises(ValueError, match=pattern):
        validate_definition(raw_definition)


@pytest.mark.parametrize(("control", "pattern"), [
    ([], "unreachable from collect: chair"),
    ([{"source": "collect", "target": "chair"}], "cannot reach report: chair"),
    ([{"source": "chair", "target": "report"}], "unreachable from collect: chair"),
])
def test_validate_requires_both_reachability_directions(raw_definition, control, pattern):
    """Catch isolated nodes and nodes linked on only one side."""
    raw_definition["nodes"].append({"node_id": "chair", "kind": "chair"})
    raw_definition["edges"].extend(control)
    with pytest.raises(ValueError, match=pattern):
        validate_definition(raw_definition)


@pytest.mark.parametrize(("port", "pattern"), [
    ("output_port", "Unknown output port"),
    ("input_port", "Unknown input port"),
])
def test_validate_bad_ports(raw_definition, port, pattern):
    """Each bound port must exist on the correct end of its data edge."""
    raw_definition["edges"][4]["binding"][port] = "missing"
    with pytest.raises(ValueError, match=pattern):
        validate_definition(raw_definition)


def test_validate_refetch_need_port(raw_definition):
    """Late evidence needs must refer to declared input ports."""
    raw_definition["nodes"][1]["data_requirements"][0]["port"] = "missing"
    with pytest.raises(ValueError, match="Unknown input port .* need 'quotes'"):
        validate_definition(raw_definition)


def test_validate_incompatible_port_schemas(raw_definition):
    """Schema identifiers must agree across a binding."""
    raw_definition["nodes"][3]["inputs"][0]["schema"] = "findings/v2"
    with pytest.raises(ValueError, match="Incompatible port schemas"):
        validate_definition(raw_definition)


def test_validate_rejects_two_sources_for_single_value_port(raw_definition):
    """A fan-in requires a multi-value input."""
    raw_definition["nodes"][3]["inputs"][0]["multiple"] = False
    with pytest.raises(ValueError, match="Duplicate data binding"):
        validate_definition(raw_definition)


def test_validate_does_not_treat_data_edges_as_dependencies(raw_definition):
    """Even when a data source has compatible ports, a sibling is unscheduled."""
    raw_definition["nodes"][2]["inputs"].append({"name": "research", "schema": "findings/v1"})
    raw_definition["edges"].append({
        "source": "debate", "target": "review", "binding": {"output_port": "findings", "input_port": "research"},
    })
    with pytest.raises(ValueError, match="not a control ancestor"):
        validate_definition(raw_definition)


@pytest.mark.parametrize("path", [
    (), ("nodes", 1), ("edges", 4), ("edges", 4, "binding"), ("variables", 0),
    ("nodes", 1, "parameters"), ("nodes", 1, "parameters", "seats", 0, "lenses", 0),
    ("nodes", 1, "role_ref"), ("nodes", 1, "position"), ("nodes", 1, "inputs", 0),
    ("nodes", 1, "data_requirements", 0), ("budget_override",),
])
def test_validate_unknown_fields_at_every_structural_level(raw_definition, path):
    """Unknown keys are errors at the root and within compiled structures."""
    mapping = raw_definition
    for item in path:
        mapping = mapping[item]
    mapping["typo_field"] = True
    with pytest.raises(ValueError, match="typo_field"):
        validate_definition(raw_definition)


@pytest.mark.parametrize(("value", "pattern"), [
    (None, "parameters must be a NodeParameters"),
    ({"rounds": 3}, "Debate rounds must be between 1 and 2"),
    ({"rounds": True}, "Debate rounds must be between 1 and 2"),
    ({"seats": [{"side": "bull"}, {"side": "bull"}]}, "repeats a seat"),
])
def test_validate_invalid_debate_parameters(raw_definition, value, pattern):
    """Reject invalid round count or duplicate seat settings."""
    raw_definition["nodes"][1]["parameters"] = value
    with pytest.raises(ValueError, match=pattern):
        validate_definition(raw_definition)


def test_evidence_projection_and_debate_hold_immutable_inputs():
    """Nested evidence values and both players' contributions remain sealed."""
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    value = {"series": [{"value": 17.2}]}
    visibility = {"debate"}
    evidence = EvidenceRecord(
        evidence_id="e1", kind=EvidenceKind.OBSERVATION, subject="DEMO", source="fixture",
        locator="report#1", value=value, unit="percent", observed_at=now, available_at=now,
        retrieved_at=now, content_hash="digest", visibility=visibility,
    )
    snapshot = Snapshot(snapshot_id="s2", version=2, evidence_ids={"e1"}, parent_snapshot_id="s1")
    projection = EvidenceProjection(
        snapshot_id="s2", version=2, as_of=now, records=[evidence], projection_hash="projected",
    )
    value["series"][0]["value"] = 0
    visibility.add("other")
    assert snapshot.parent_snapshot_id == "s1"
    assert projection.records[0].value["series"][0]["value"] == 17.2
    assert evidence.visibility == frozenset({"debate"})
    with pytest.raises(TypeError):
        evidence.value["series"][0]["value"] = 0

    selector = RefetchSelector(subjects=["DEMO"], fields=["close"], limit=5, as_of=now)
    request = RefetchRequest(need_id="prices", node_id="debate", port="facts", selector=selector, reason="cross-check")
    claim = Claim(claim_id="bull-1", side="bull", text="Growing", evidence_ids=["e1"], reversal_condition="Below 10%")
    response = Rebuttal(target_claim_id=claim.claim_id, side="bear", stance="insufficient", text="Short window")
    speech = DebateSpeech(claims=[claim], rebuttals=[response], refetch=request)
    rounds = [DebateRound(number=1, snapshot_id=snapshot.snapshot_id, projection_hash=projection.projection_hash,
                          claims=speech.claims, rebuttals=())]
    outcome = DebateOutcome(rounds=rounds, unresolved=[UnresolvedIssue(claim_id=claim.claim_id, reason="insufficient")])
    rounds.clear()
    assert selector.subjects == ("DEMO",)
    assert claim.side is DebateSide.BULL
    assert response.stance is RebuttalStance.INSUFFICIENT
    assert outcome.rounds[0].claims == (claim,)
    assert outcome.unresolved[0].claim_id == claim.claim_id


@pytest.mark.parametrize("changes", [
    {"subjects": []}, {"fields": ""}, {"limit": 0},
    {"start": datetime(2026, 1, 1)},
    {"start": datetime(2026, 2, 1, tzinfo=timezone.utc), "end": datetime(2026, 1, 1, tzinfo=timezone.utc)},
])
def test_refetch_selector_rejects_unbounded_or_invalid_values(changes):
    """A late request can name only an explicit finite query."""
    with pytest.raises(ValueError):
        RefetchSelector(**({"subjects": ("DEMO",), "fields": ("close",), "limit": 2} | changes))


def test_configurable_pilot_budgets_and_node_result():
    """The trial profile is tunable and results distinguish allocation, settlement and gaps."""
    profile = DEFAULT_BUDGET_PROFILE
    assert profile.collect_branch == Allocation(tokens=998_600, requests=20, seconds=180)
    assert profile.role == Allocation(tokens=299_030, requests=5, seconds=180)
    assert profile.debate_turn == Allocation(tokens=18_000, requests=1, seconds=60)
    assert profile.debate == Allocation(tokens=693_264, requests=12, seconds=240)
    assert profile.review == Allocation(tokens=347_770, requests=5, seconds=216)
    assert profile.report == Allocation(tokens=115_860, requests=2, seconds=120)
    assert profile.report_reserve == Allocation(tokens=32_000, requests=1, seconds=120)
    assert profile.run == Allocation(tokens=3_000_000, seconds=1_200)
    assert replace(profile, run=replace(profile.run, requests=20)).run.requests == 20
    assert profile.run.requests is None
    allocation = Allocation(tokens=400, requests=1, seconds=30)
    reservation = Reservation(reservation_id="report-1", node_id="report", allocation=allocation)
    used = Allocation(tokens=216, requests=1, seconds=1.5)
    usage = UsageRecord(reservation_id=reservation.reservation_id, node_id=reservation.node_id, used=used)
    artifact = ArtifactRef(
        node_id="report", port="md", locator="report.md", schema="report/v1", revision=1, content_hash="digest",
    )
    result = NodeResult(node_id="report", status="partial", artifacts=[artifact], usage=[usage],
                        gaps=[NodeGap(port="facts", need_id="prices", reason="Missing price")])
    assert result.status is NodeStatus.PARTIAL
    assert result.artifacts == (artifact,)
    assert result.usage[0].used == used
    assert result.gaps[0].need_id == "prices"
    with pytest.raises(FrozenInstanceError):
        result.status = NodeStatus.COMPLETE


@pytest.mark.parametrize("kwargs", [{"tokens": -1}, {"requests": True}, {"seconds": float("inf")}])
def test_invalid_allocation(kwargs):
    """Reject invalid or non-finite resource values."""
    with pytest.raises(ValueError):
        Allocation(**kwargs)
