"""Check all bundled Desk graphs against their live Swarm presets."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.contracts import Allocation, DebateSide, EvidenceKind, EvidenceRecord, NodeKind
from src.desk.definitions import compile_definition, list_definition_ids, load_definition, load_role_card
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.nodes import CitedText, ModelResponse
from src.desk.runner import run_desk
from src.product.tool_policy import ToolPolicy
from src.swarm.models import RunStatus, SwarmTask, TaskStatus
from src.swarm.presets import PRESETS_DIR
from src.swarm.store import SwarmStore
from src.swarm.task_store import topological_layers
from src.tools.financial_statements_tool import FinancialStatementsTool
from src.tools.get_fundamentals_tool import GetFundamentalsTool
from src.tools.market_data_tool import MarketDataTool
from src.tools.quantlib_tool import QuantlibCallTool
from src.tools.stock_profile_tool import StockProfileTool


from .test_e2e import _fill_ports

_DESK_DIR = PRESETS_DIR.parents[1] / "desk"
_PRESETS = sorted(PRESETS_DIR.glob("*.yaml"))
_FIXTURES = Path(__file__).parent / "fixtures" / "templates"
_CRYPTO = "crypto_research_lab"
_QUANT = "quant_strategy_desk"
_OPTIONS_SURFACE = "crypto.options_published_metrics"
_PILOT_AGENTS = {
    "equity_research_team": {
        "macro_analyst": "macro",
        "sector_analyst": "sector",
        "stock_picker": "stock",
        "aggregator": "report",
    },
    "investment_committee": {
        "bull_advocate": "bull_bear_debate",
        "bear_advocate": "bull_bear_debate",
        "risk_officer": "independent_review",
        "portfolio_manager": "chair_decision",
    },
}
_PIPELINE_AGENTS = {
    ("equity_research_team", "aggregator"): NodeKind.REPORT,
    ("fundamental_research_team", "report_editor"): NodeKind.REPORT,
    (_QUANT, "report_aggregator"): NodeKind.REPORT,
    ("research", "data"): NodeKind.COLLECT,
    ("research", "editor"): NodeKind.REPORT,
}
_REPAIRED_BINDINGS = {
    "factor_research_committee": ("factor_miner", "factor_validator", "factor_specs", "candidate_factors"),
    "pairs_research_lab": ("correlation_scanner", "cointegration_tester", "correlation", "correlation_candidates"),
}


@pytest.fixture
def desk_home(tmp_path, monkeypatch):
    """Redirect Desk and its run store to a temporary home."""
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def _layers(nodes, links):
    tasks = [
        SwarmTask(
            id=node, agent_id=node, prompt_template="",
            depends_on=[source for source, target in links if target == node],
        )
        for node in sorted(nodes)
    ]
    return [set(layer) for layer in topological_layers(tasks)]


def _check_role_sources(preset_path, source_yaml, nodes, agent_nodes):
    document = yaml.compose(source_yaml, Loader=yaml.SafeLoader)
    agents = next(group for key, group in document.value if key.value == "agents")
    for item in agents.value:
        agent = next(value.value for key, value in item.value if key.value == "id")
        node = nodes[agent_nodes[agent]]
        kind = _PIPELINE_AGENTS.get((preset_path.stem, agent))
        if kind is not None:
            assert node.kind is kind
            continue
        assert node.role_ref is not None
        card = load_role_card(node.role_ref.role_id)
        if node.kind is NodeKind.DEBATE:
            side = {"bull_advocate": DebateSide.BULL, "bear_advocate": DebateSide.BEAR}[agent]
            (seat,) = [seat for seat in node.parameters.seats if seat.side is side]
            assert seat.mode == side.value
        else:
            assert node.mode in {mode.name for mode in card.modes}
        start, end = item.start_mark.line + 1, item.end_mark.line
        assert any(
            file.endswith(f"/{preset_path.name}") and start <= int(lines.split("-", 1)[0]) <= end
            for file, lines in (ref.rsplit(":", 1) for ref in card.source_refs)
        ), (agent, card.role_id)


@pytest.mark.parametrize("preset_path", _PRESETS, ids=lambda path: path.stem)
def test_template_preserves_preset_variables_agents_and_topology(preset_path, desk_home):
    """Load the template and compare its role subgraph with the original tasks."""
    name = preset_path.stem
    source_yaml = preset_path.read_text(encoding="utf-8")
    source = yaml.safe_load(source_yaml)
    definition = load_definition(f"builtin/{name}")
    assert definition.definition_id == f"builtin/{name}"
    assert {variable.name: (variable.value_type, variable.required) for variable in definition.variables} == {
        variable["name"]: (
            # The existing investment pilot types its security selector explicitly.
            "instrument" if (name, variable["name"]) == ("investment_committee", "target")
            else variable.get("type", "string"),
            variable["required"],
        )
        for variable in source["variables"]
    }

    nodes = {node.node_id: node for node in definition.nodes}
    agent_nodes = _PILOT_AGENTS.get(name, {agent["id"]: agent["id"] for agent in source["agents"]})
    assert set(agent_nodes) == {agent["id"] for agent in source["agents"]}
    legacy_nodes = set(agent_nodes.values())
    assert legacy_nodes <= nodes.keys()
    if name != "investment_committee":
        assert len(legacy_nodes) == len(agent_nodes)
    for node_id in nodes.keys() - legacy_nodes:
        assert nodes[node_id].kind in {NodeKind.COLLECT, NodeKind.REPORT}
    _check_role_sources(preset_path, source_yaml, nodes, agent_nodes)

    task_nodes = {task["id"]: agent_nodes[task["agent_id"]] for task in source["tasks"]}
    assert set(task_nodes.values()) == legacy_nodes
    original = {
        (task_nodes[dependency], task_nodes[task["id"]])
        for task in source["tasks"] for dependency in task.get("depends_on", ())
    }
    control = {
        (edge.source, edge.target) for edge in definition.edges
        if edge.binding is None and {edge.source, edge.target} <= legacy_nodes
    }
    bindings = {
        (edge.source, edge.target, edge.binding.output_port, edge.binding.input_port)
        for edge in definition.edges if edge.binding is not None and edge.binding.required
    }
    expected = original
    if repair := _REPAIRED_BINDINGS.get(name):
        assert repair[:2] not in original
        assert repair in bindings
        expected = original | {repair[:2]}
        assert len(_layers(legacy_nodes, control)) == len(_layers(legacy_nodes, original)) + 1
    assert control == expected
    assert _layers(legacy_nodes, control) == _layers(legacy_nodes, expected)

    for task in source["tasks"]:
        for port, producer in task.get("input_from", {}).items():
            if name == "investment_committee":
                # The two former opening reports arrive through a single debate port.
                port = "openings" if port in {"bull_report", "bear_report"} else "risk_findings"
            elif name == "research" and port == "data":
                port = "snapshot"
            source_task = producer if isinstance(producer, str) else producer["task"]
            assert any(
                origin == task_nodes[source_task] and target == task_nodes[task["id"]] and input_port == port
                for origin, target, _, input_port in bindings
            ), (source_task, task["id"], port)


def test_builtin_template_ids_and_families_cover_all_presets(desk_home):
    """Require one same-ID built-in template and one approved family for every preset."""
    ids = {path.stem for path in _PRESETS}
    assert len(ids) == 31
    families = yaml.safe_load((_DESK_DIR / "families.yaml").read_text(encoding="utf-8"))
    assert set(list_definition_ids()) == {f"builtin/{name}" for name in ids}
    assert families.keys() == ids
    assert set(families.values()) == {"权益与事件", "机构委员会", "配置与风险", "量化验证", "专题研究"}


def test_desk_routing_yamls_are_declared_as_package_data() -> None:
    """Declare both YAMLs required for routing from an installed wheel."""
    pyproject = Path(__file__).resolve().parents[3] / "pyproject.toml"
    with pyproject.open("rb") as config:
        package_data = tomllib.load(config)["tool"]["setuptools"]["package-data"]["src"]
    assert {"desk/families.yaml", "desk/desk.yaml"} <= set(package_data)


@pytest.mark.parametrize(
    ("port", "schema", "error"),
    [
        ("snapshot", "snapshot/v1", "duplicate port name"),
        ("candidate_factors", "factor_weights/v1", "Incompatible port schemas"),
    ],
)
def test_workflow_inputs_cannot_replace_card_ports_or_bypass_schemas(port, schema, error, desk_home):
    """Keep layered authoring inputs subject to the frozen port contract."""
    path = _DESK_DIR / "templates" / "factor_research_committee.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    validator = next(node for node in document["nodes"] if node["node_id"] == "factor_validator")
    validator["additional_inputs"] = [{"name": port, "schema": schema}]
    with pytest.raises(ValueError, match=error):
        compile_definition(document)


@pytest.fixture
def offline_registry(desk_home, monkeypatch):
    """Register local tool identities that can never execute in these tests."""
    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)

    def forbidden(*args, **kwargs):
        pytest.fail("Offline template scripts cannot execute tools")

    for tool in (
        MarketDataTool(roots=policy.file_roots),
        StockProfileTool(),
        FinancialStatementsTool(),
        GetFundamentalsTool(),
        QuantlibCallTool(roots=policy.file_roots),
    ):
        monkeypatch.setattr(type(tool), "execute", forbidden)
        registry.register(tool)
    return registry


def _record(request, surface):
    return next(record for record in request.projection.records if record.evidence_id == surface)


def _value(request, surface):
    record = _record(request, surface)
    unit = f" {record.unit}" if record.unit else ""
    return CitedText(text=f"{record.field}: {record.value}{unit}.", evidence_ids=(surface,))


def _input(request, port):
    (value,) = request.inputs[port]
    return value


def _crypto_outputs(request):
    match request.node.node_id:
        case "onchain_analyst":
            return {"onchain_cycle_metrics": _value(request, "crypto.network_metrics")}
        case "defi_analyst":
            return {"protocol_comparison": _value(request, "defi.tvl_dex_lending")}
        case "crypto_sentiment_analyst":
            outputs = {"positioning": _value(request, "crypto.funding_oi")}
            outputs["options_sentiment"] = (
                _value(request, _OPTIONS_SURFACE)
                if any(record.evidence_id == _OPTIONS_SURFACE for record in request.projection.records)
                else CitedText(text="Published options indicator unavailable.")
            )
            return outputs
        case "alpha_synthesizer":
            signals = [_input(request, name) for name in ("onchain", "defi", "sentiment")]
            assert {value.evidence_ids for value in signals} == {
                ("crypto.network_metrics",), ("defi.tvl_dex_lending",), ("crypto.funding_oi",),
            }
            options = tuple(value for value in request.inputs.get("options_sentiment", ()) if value.evidence_ids)
            signals.extend(options)
            issues = "Use the published options indicator." if options else "Published options indicator unavailable."
            return {
                "decision": CitedText(text="Keep the example on the watchlist."),
                "rationale": CitedText(
                    text=" ".join(signal.text for signal in signals),
                    evidence_ids=tuple(ref for signal in signals for ref in signal.evidence_ids),
                ),
                "open_issues": CitedText(text=issues),
                "review_triggers": CitedText(text="Review after the next observation."),
            }
        case "report":
            return {"report_md": _input(request, "rationale")}
    pytest.fail(f"Unexpected crypto node {request.node.node_id}")


def _quant_outputs(request):
    price_surface = "quant.price_panel"
    cost_surface = "market.execution_costs"
    match request.node.node_id:
        case "screener":
            return {"ranked_candidates": _value(request, "security.identity")}
        case "factor_miner":
            return {"factor_specs": _value(request, "stock.candidate_statements")}
        case "backtester":
            assert _input(request, "screener_result").evidence_ids == ("security.identity",)
            assert _input(request, "factors").evidence_ids == ("stock.candidate_statements",)
            assert "quantlib_call" in request.tools
            entry, exit_price = _record(request, price_surface).value["DEMO-A"]
            net_pct = (exit_price / entry - 1) * 100 - _record(request, cost_surface).value / 100
            return {
                "metrics": CitedText(
                    text=f"Fixture return after costs: {net_pct:.2f}%.",
                    evidence_ids=(price_surface, cost_surface),
                ),
                "run_card": CitedText(text="Frozen price-panel example for Demo Foundry."),
                "execution_receipt": CitedText(text="Scripted replay over the supplied fixture panel."),
            }
        case "risk_auditor":
            metrics = _input(request, "backtest_result")
            assert metrics.evidence_ids == (price_surface, cost_surface)
            assert _input(request, "backtest_execution").text == "Scripted replay over the supplied fixture panel."
            return {
                "audit_findings": CitedText(text=f"Audit of example. {metrics.text}", evidence_ids=metrics.evidence_ids),
                "review_verdict": CitedText(text="The evidence covers the example period only."),
            }
        case "report_aggregator":
            assert _input(request, "risk_audit").text.startswith("Audit of example.")
            assert _input(request, "backtest_run_card").text.startswith("Frozen price-panel")
            assert _input(request, "review_verdict").text.endswith("example period only.")
            return {"report_md": _input(request, "backtest_result")}
    pytest.fail(f"Unexpected quant node {request.node.node_id}")


class _OfflineModel:
    """Serve explicit script responses at the phase-zero model boundary."""

    def __init__(self, output_script):
        self.output_script = output_script
        self.calls = []

    def estimate(self, request):
        """Reserve a small fixed allocation for one fixture response."""
        return Allocation(tokens=10, requests=1)

    def complete(self, request):
        """Return cited outputs derived from evidence or bound input ports."""
        self.calls.append(request.node.node_id)
        if request.node.kind is NodeKind.REPORT:
            assert not request.tools
        return ModelResponse(used=Allocation(tokens=7, requests=1), outputs=_fill_ports(request, self.output_script(request)))


@pytest.mark.parametrize(
    ("template", "output_script", "include_options"),
    [(_CRYPTO, _crypto_outputs, True), (_CRYPTO, _crypto_outputs, False), (_QUANT, _quant_outputs, False)],
    ids=["crypto", "crypto-without-options", "quant"],
)
def test_template_runs_offline(template, output_script, include_options, desk_home, offline_registry):
    """Execute the real graph and check the saved Markdown and cited ledger entries."""
    fixture = _FIXTURES / f"{template}.json"
    sample = json.loads(fixture.read_text(encoding="utf-8"))
    as_of = datetime.fromisoformat(sample["as_of"])
    definition = replace(load_definition(f"builtin/{template}"), as_of=as_of)
    observations = sample["observations"]
    if not include_options:
        observations.pop(_OPTIONS_SURFACE, None)
    store = SwarmStore(desk_home / ".vibe-trading" / "swarm" / "runs")
    model = _OfflineModel(output_script)
    visibility = frozenset(node.node_id for node in definition.nodes)
    initial_calls = set()

    def initial_fetch(need, variables, cutoff, tools):
        assert cutoff == as_of and variables == sample["variables"]
        assert tools == (frozenset({need.tool_name}) if need.tool_name is not None else frozenset())
        surface = need.data_surface
        initial_calls.add(surface)
        if surface not in observations:
            assert not need.required
            return ()
        record = EvidenceRecord(
            evidence_id=surface, kind=EvidenceKind.OBSERVATION, source="offline-template-fixture",
            locator=f"fixtures/templates/{fixture.name}#{surface}", retrieved_at=cutoff, observed_at=cutoff,
            available_at=cutoff, visibility=visibility, content_hash="", **observations[surface],
        )
        return (replace(record, content_hash=evidence_content_hash(record)),)

    def refetch_fetch(*args):
        pytest.fail("This fixture's evidence should be collected from the initial snapshot")

    run = run_desk(
        definition, variables=sample["variables"], store=store, registry=offline_registry,
        initial_fetch=initial_fetch, refetch_fetch=refetch_fetch, model_client=model,
    )
    assert run.status is RunStatus.completed, [(task.id, task.error) for task in run.tasks]
    assert all(task.status is TaskStatus.completed for task in run.tasks)
    assert sorted(model.calls) == sorted(node.node_id for node in definition.nodes if node.kind is not NodeKind.COLLECT)
    assert observations.keys() <= initial_calls
    report_node = next(node for node in definition.nodes if node.kind is NodeKind.REPORT)
    run_dir = store.run_dir(run.id)
    markdown = (run_dir / "report.md").read_text(encoding="utf-8")
    assert store.load_run(run.id).final_report == markdown == run.final_report
    assert "**Status: complete**" in markdown
    ledger = FileEvidenceLedger(run_dir / "desk", as_of=as_of, node_grants={report_node.node_id: True})
    evidence = ledger.project(ledger.get_snapshot().snapshot_id, node_id=report_node.node_id)
    assert {record.evidence_id for record in evidence.records} == observations.keys()
    body, footer = markdown.split("\n## Evidence\n")
    footnotes = {key: f"[{number}]" for number, key in re.findall(r"(?m)^- \[(\d+)] .+ · `([^`]+)`$", footer)}
    if template == _CRYPTO:
        for surface in ("crypto.network_metrics", "defi.tvl_dex_lending", "crypto.funding_oi"):
            assert footnotes[surface] in body
        assert (_OPTIONS_SURFACE in footnotes) == include_options
        assert ("Published options indicator unavailable." in markdown) == (not include_options)
    else:
        assert (
            "Fixture return after costs: 4.90%.\n\n<!-- desk-verification -->\n\n**Unverified** "
            f"{footnotes['quant.price_panel']} {footnotes['market.execution_costs']}"
        ) in body
        assert "Audit of example." in markdown
        assert "Scripted replay over the supplied fixture panel." in markdown
