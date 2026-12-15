"""Check all bundled Desk graphs against the archived Swarm presets."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml

from src.desk.contracts import DebateSide, NodeKind
from src.desk.definitions import compile_definition, list_definition_ids, load_definition, load_role_card
from src.run_store.models import SwarmTask
from src.run_store.task_store import topological_layers



PRESETS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "swarm_presets"
_DESK_DIR = Path(__file__).resolve().parents[2] / "src" / "desk"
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
