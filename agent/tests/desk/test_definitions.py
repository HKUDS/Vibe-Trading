"""Offline checks for shipped Desk YAML and authoring compilation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from src.desk.contracts import NodeKind, RoleRef, validate_definition
from src.desk.definitions import compile_definition, list_definition_ids, list_role_ids, load_definition, load_role_card
from src.swarm.presets import PRESETS_DIR


_AGENT_DIR = Path(__file__).resolve().parents[2]
_ROLES = {
    "bull_bear_debate", "business_quality", "chair_decision", "commodity_analysis", "company_fundamentals",
    "credit_analysis", "crypto_derivatives", "crypto_onchain", "defi_protocol", "earnings_revision",
    "equity_research", "event_research", "execution_analysis", "factor_research", "fund_selection",
    "independent_review", "macro_analysis", "options_analysis", "performance_attribution", "policy_geopolitics",
    "portfolio_allocation", "portfolio_risk", "rates_fx", "sector_analysis", "sentiment_analysis",
    "statistical_research", "strategy_backtest", "technical_analysis", "valuation",
}


@pytest.fixture
def desk_home(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path / ".vibe-trading" / "desk"


def _write_yaml(directory, name, value):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.yaml"
    path.write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")
    return path


def _card(**changes):
    return {"revision": 3, "name_zh": "测试", "name_en": "Test", "group": "Research", **changes}


def test_all_builtin_cards_load_and_reference_shipped_skills(desk_home):
    ids = list_role_ids()
    assert set(ids) == {f"builtin/{name}" for name in _ROLES}
    for role_id in ids:
        card = load_role_card(role_id)
        assert card.role_id == role_id
        assert card.methods and card.skills and card.source_refs and card.output_fields and card.modes
        for skill in (*card.skills, *(skill for mode in card.modes for skill in mode.skills or ())):
            assert (_AGENT_DIR / "src" / "skills" / skill / "SKILL.md").is_file(), (role_id, skill)
        for ref in card.source_refs:
            filename, _, span = ref.rpartition(":")
            start, _, end = span.partition("-")
            source = _AGENT_DIR.parent / filename
            assert source.parent == PRESETS_DIR
            lines = source.read_text(encoding="utf-8").splitlines()
            assert 1 <= int(start) <= int(end or start) <= len(lines), (role_id, ref)


def test_card_tools_are_registered_in_a_clean_interpreter(desk_home):
    env = dict(os.environ)
    for gate in ("GILDATA_TOKEN", "VIBE_TRADING_IWENCAI_KEY", "VIBE_TW_STOCK_DB"):
        env.pop(gate, None)
    # FRED checks presence at registration. No tool is executed in this process.
    env["FRED_API_KEY"] = "offline-test-key"
    proc = subprocess.run(
        [sys.executable, "-c", """
import json
import sys

events = []

def prohibit_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        events.append(event)
        raise AssertionError(f"Unexpected network event: {event}")

sys.addaudithook(prohibit_network)
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.tools import build_registry

registry = build_registry(policy=ToolPolicy.from_config(get_env_config()))
assert not events, events
print(json.dumps(registry.tool_names))
"""],
        cwd=_AGENT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, proc.stderr
    registered = set(json.loads(proc.stdout.strip().splitlines()[-1]))
    for role_id in list_role_ids():
        card = load_role_card(role_id)
        for variant in (card, *card.modes):
            for need in variant.data_requirements or ():
                if need.tool_name is not None:
                    assert need.tool_name in registered, (role_id, need.need_id, need.tool_name, proc.stderr)


@pytest.mark.parametrize(
    "name,order,bindings",
    [
        (
            "investment_committee",
            ("collect", "bull_bear_debate", "independent_review", "chair_decision", "report"),
            {("bull_bear_debate", "blind_openings", "independent_review", "openings"),
             ("independent_review", "review_verdict", "chair_decision", "risk_verdict"),
             ("chair_decision", "decision", "report", "main_result")},
        ),
        (
            "equity_research_team",
            ("collect", "macro", "sector", "stock", "report"),
            {("macro", "market_transmission", "report", "macro"), ("sector", "sector_ranking", "report", "sector"),
             ("stock", "ranked_candidates", "report", "stock")},
        ),
    ],
)
def test_builtin_templates_keep_required_variables_and_topology(desk_home, name, order, bindings):
    definition = load_definition(f"builtin/{name}")
    assert validate_definition(definition) is definition
    assert set(list_definition_ids()) == {"builtin/investment_committee", "builtin/equity_research_team"}
    source = yaml.safe_load((PRESETS_DIR / f"{name}.yaml").read_text(encoding="utf-8"))
    assert [(item.name, item.required) for item in definition.variables] == [
        (item["name"], item["required"]) for item in source["variables"]
    ]
    assert definition.as_of is None
    assert {node.node_id for node in definition.nodes} == set(order)
    assert {(edge.source, edge.target) for edge in definition.edges if edge.binding is None} == set(zip(order, order[1:]))
    assert {
        (edge.source, edge.binding.output_port, edge.target, edge.binding.input_port)
        for edge in definition.edges if edge.binding is not None and edge.binding.required
    } >= bindings
    for node in definition.nodes:
        if node.role_ref:
            card = load_role_card(node.role_ref.role_id)
            assert node.role_ref.revision == card.revision
            assert node.inputs and node.outputs


def test_committee_debate_seat_needs_share_one_collect_plan(desk_home):
    definition = load_definition("builtin/investment_committee")
    nodes = {node.kind: node for node in definition.nodes}
    debate = nodes[NodeKind.DEBATE]
    assert debate.parameters.rounds == 2
    assert [(seat.side.value, seat.mode) for seat in debate.parameters.seats] == [("bull", "bull"), ("bear", "bear")]
    for seat in debate.parameters.seats:
        for lens in seat.lenses:
            assert (_AGENT_DIR / "src" / "skills" / lens.skill / "references" / f"{lens.ref}.md").is_file()
    collect_needs = nodes[NodeKind.COLLECT].data_requirements
    assert [(need.need_id, need.required) for need in collect_needs].count(("security.price_history", True)) == 1
    assert [(need.need_id, need.required) for need in collect_needs].count(("security.us_option_quotes", False)) == 1


def _authoring_doc(*roles):
    nodes = [{"node_id": "collect", "kind": "collect"}, *roles, {"node_id": "report", "kind": "report"}]
    ids = [node["node_id"] for node in nodes]
    return {
        "revision": 1,
        "nodes": nodes,
        "edges": [{"source": source, "target": target} for source, target in zip(ids, ids[1:])],
    }


def test_collect_unions_effective_modes_and_preserves_required_flag(desk_home):
    snapshot = {"name": "snapshot", "schema": "snapshot/v1"}
    base = {"need_id": "base", "data_surface": "base_only", "tool_name": "get_market_data", "port": "snapshot"}
    market = {
        "need_id": "bars", "data_surface": "market.bars",
        "tool_name": "get_market_data", "port": "snapshot", "required": False,
    }
    _write_yaml(desk_home / "roles", "one", _card(
        data_requirements=[base],
        input_ports=[snapshot],
        modes=[{"name": "special", "data_requirements": [market], "output_fields": [snapshot]}],
    ))
    _write_yaml(desk_home / "roles", "two", _card(
        input_ports=[snapshot],
        data_requirements=[
            {**market, "need_id": "alternate_id", "required": True},
            {**market, "need_id": "crosscheck", "tool_name": "get_br_market_data"},
        ],
    ))
    document = _authoring_doc(
        {"node_id": "one", "kind": "role", "mode": "special", "role_ref": {"role_id": "user/one"}},
        {"node_id": "two", "kind": "role", "role_ref": {"role_id": "user/two", "revision": 3}},
    )
    definition = compile_definition({**document, "definition_id": "user/test"})
    collect, one, two, _ = definition.nodes
    assert one.role_ref == RoleRef(role_id="user/one", revision=3)
    assert [port.name for port in one.outputs] == ["snapshot"]
    assert [(need.need_id, need.required, need.port) for need in collect.data_requirements] == [
        ("bars", True, None), ("crosscheck", False, None),
    ]
    assert [(need.need_id, need.required, need.port) for need in one.data_requirements] == [
        ("bars", False, "snapshot"),
    ]
    assert two.data_requirements[0].need_id == "alternate_id"


def test_debate_seat_mode_inherits_card_needs_when_node_has_its_own_mode(desk_home):
    shared = {"need_id": "shared", "data_surface": "market.shared"}
    chair = {"need_id": "moderator", "data_surface": "market.moderator"}
    _write_yaml(desk_home / "roles", "debate", _card(
        data_requirements=[shared],
        modes=[{"name": "moderator", "data_requirements": [chair]}, {"name": "analyst"}],
    ))
    document = _authoring_doc({
        "node_id": "debate", "kind": "debate", "mode": "moderator", "role_ref": {"role_id": "user/debate"},
        "parameters": {"seats": [{"side": "bull", "mode": "analyst"}]},
    })
    definition = compile_definition({**document, "definition_id": "user/debate"})
    assert {need.need_id for need in definition.nodes[0].data_requirements} == {"shared", "moderator"}


def test_same_name_user_files_do_not_override_builtin(desk_home):
    _write_yaml(desk_home / "roles", "macro_analysis", _card(name_en="Local Macro"))
    _write_yaml(desk_home / "definitions", "equity_research_team", _authoring_doc({
        "node_id": "local", "kind": "role", "role_ref": {"role_id": "user/macro_analysis"},
    }))
    assert {"builtin/macro_analysis", "user/macro_analysis"} <= set(list_role_ids())
    assert {"builtin/equity_research_team", "user/equity_research_team"} <= set(list_definition_ids())
    assert load_role_card("user/macro_analysis").name_en == "Local Macro"
    assert load_role_card("builtin/macro_analysis").name_en == "Macro Analyst"
    local = load_definition("user/equity_research_team")
    builtin = load_definition("builtin/equity_research_team")
    assert local.nodes[1].role_ref == RoleRef(role_id="user/macro_analysis", revision=3)
    assert builtin.nodes[1].role_ref == RoleRef(role_id="builtin/macro_analysis", revision=1)
    _write_yaml(desk_home / "roles", "macro_analysis", _card(role_id="builtin/macro_analysis"))
    with pytest.raises(ValueError, match=r"macro_analysis\.yaml: role_id"):
        load_role_card("user/macro_analysis")
    assert load_definition(builtin.definition_id) == builtin


def test_runtime_root_override_is_used_at_lookup_time(desk_home, tmp_path, monkeypatch):
    runtime = tmp_path / "override"
    _write_yaml(runtime / "desk" / "roles", "local", _card())
    monkeypatch.setenv("VIBE_TRADING_HOME", str(runtime))
    assert load_role_card("user/local").revision == 3
    monkeypatch.delenv("VIBE_TRADING_HOME")
    with pytest.raises(FileNotFoundError):
        load_role_card("user/local")


def test_rejects_mismatched_pinned_revision(desk_home):
    _write_yaml(desk_home / "roles", "macro", _card())
    _write_yaml(desk_home / "definitions", "stale", _authoring_doc({
        "node_id": "macro", "kind": "role", "role_ref": {"role_id": "user/macro", "revision": 2},
    }))
    with pytest.raises(ValueError, match=r"stale\.yaml: nodes\[1\]\.role_ref\.revision: .*revision 3, requested 2"):
        load_definition("user/stale")


def test_invalid_card_field_names_the_file_and_nested_field(desk_home):
    path = _write_yaml(desk_home / "roles", "bad", _card(modes=[{
        "name": "sample", "data_requirements": [
            {"need_id": "bars", "data_surface": "market.bars", "required": "yes"},
        ],
    }]))
    with pytest.raises(ValueError, match=r"modes\[0\]\.data_requirements\[0\]: required must be a bool") as error:
        load_role_card("user/bad")
    assert str(path) in str(error.value)


def test_invalid_yaml_names_the_file_and_yaml_mark(desk_home):
    path = _write_yaml(desk_home / "definitions", "bad", {})
    path.write_text("nodes: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"line 1, column 8") as error:
        load_definition("user/bad")
    assert str(path) in str(error.value)
    assert "nodes: [unclosed" in str(error.value)
