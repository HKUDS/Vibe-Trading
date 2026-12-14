"""Offline checks for shipped Desk YAML and authoring compilation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from src.desk.contracts import NodeKind, RoleRef, validate_definition
from src.desk.definitions import compile_definition, list_definition_ids, list_role_ids, load_definition, load_role_card


PRESETS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "swarm_presets"
_AGENT_DIR = Path(__file__).resolve().parents[2]
_ROLES = {
    "bull_bear_debate", "business_quality", "chair_decision", "commodity_analysis", "company_fundamentals",
    "credit_analysis", "crypto_derivatives", "crypto_onchain", "defi_protocol", "earnings_revision",
    "equity_research", "event_research", "execution_analysis", "factor_research", "fund_selection",
    "independent_review", "macro_analysis", "options_analysis", "performance_attribution", "policy_geopolitics",
    "portfolio_allocation", "portfolio_risk", "rates_fx", "sector_analysis", "sentiment_analysis",
    "statistical_research", "strategy_backtest", "technical_analysis", "valuation",
}


# Role cards store flat, sometimes overlapping source ranges. This pairs each
# mode with the agent(s) it inherits from within those ranges.
_MODE_SOURCES = {
    "bull_bear_debate": {
        "bull": ("investment_committee/bull_advocate",),
        "bear": ("investment_committee/bear_advocate",),
    },
    "business_quality": {
        "moat_governance": ("fundamental_research_team/quality_analyst",),
        "buffett": ("value_investing_committee/buffett",),
        "munger": ("value_investing_committee/munger",),
        "duan": ("value_investing_committee/duan_yongping",),
        "li_lu": ("value_investing_committee/li_lu",),
    },
    "chair_decision": {
        "crypto_alpha": ("crypto_research_lab/alpha_synthesizer",),
        "crypto_risk_decision": ("crypto_trading_desk/desk_risk_manager",),
        "earnings": ("earnings_research_desk/earnings_strategist",),
        "emergency": ("geopolitical_war_room/chief_strategist",),
        "investment": ("investment_committee/portfolio_manager",),
        "macro": ("macro_strategy_forum/chief_strategist",),
        "cio": ("portfolio_review_board/chief_investment_officer",),
        "technical_panel": ("technical_analysis_panel/signal_aggregator",),
        "value": ("value_investing_committee/chair",),
    },
    "commodity_analysis": {
        "supply": ("commodity_research_team/supply_analyst",),
        "demand": ("commodity_research_team/demand_analyst",),
        "balance": ("commodity_research_team/cycle_strategist",),
        "energy_shock": ("geopolitical_war_room/energy_analyst",),
        "inflation": ("macro_rates_fx_desk/commodity_inflation_analyst",),
    },
    "company_fundamentals": {
        "filing_earnings": ("earnings_research_desk/fundamental_analyst",),
        "three_statement": ("fundamental_research_team/financial_analyst",),
    },
    "credit_analysis": {
        "bond_floor": ("convertible_bond_team/bond_analyst",),
        "issuer": ("credit_research_team/credit_analyst",),
        "sector": ("credit_research_team/sector_credit_analyst",),
    },
    "crypto_derivatives": {
        "sentiment": ("crypto_research_lab/crypto_sentiment_analyst",),
        "carry": ("crypto_trading_desk/funding_basis_analyst",),
    },
    "crypto_onchain": {
        "network_cycle": ("crypto_research_lab/onchain_analyst",),
        "stablecoin_flows": ("crypto_trading_desk/flow_analyst",),
        "market_scan": (
            "global_equities_desk/crypto_researcher",
            "global_allocation_committee/crypto_analyst",
        ),
    },
    "defi_protocol": {
        "protocol": ("crypto_research_lab/defi_analyst",),
    },
    "earnings_revision": {
        "consensus": ("earnings_research_desk/revision_tracker",),
    },
    "equity_research": {
        "convertible_underlying": ("convertible_bond_team/equity_analyst",),
        "stock_selection": ("equity_research_team/stock_picker",),
        "china_a": (
            "global_equities_desk/a_share_researcher",
            "global_allocation_committee/a_share_analyst",
        ),
        "us_hk": ("global_equities_desk/us_hk_researcher", "global_allocation_committee/us_hk_analyst",),
        "quant_screen": ("quant_strategy_desk/screener",),
    },
    "event_research": {
        "scout": ("event_driven_task_force/event_scanner",),
        "impact": ("event_driven_task_force/impact_analyst",),
    },
    "execution_analysis": {
        "crypto_liquidations": ("crypto_trading_desk/liquidation_analyst",),
        "pairs_review": ("pairs_research_lab/microstructure_reviewer",),
        "trade_review": ("portfolio_review_board/execution_analyst",),
        "stat_arb_cost": ("statistical_arbitrage_desk/microstructure_analyst",),
    },
    "factor_research": {
        "discovery": ("factor_research_committee/factor_miner",),
        "validation": ("factor_research_committee/factor_validator",),
        "combination": ("factor_research_committee/factor_combiner",),
        "quant_research": ("quant_strategy_desk/factor_miner",),
        "social_alpha": ("social_alpha_team/alpha_synthesizer",),
    },
    "fund_selection": {
        "etf": ("etf_allocation_desk/etf_screener",),
        "active_fund": ("fund_selection_panel/fund_screener",),
    },
    "independent_review": {
        "backtest_bias": ("factor_research_committee/backtest_reviewer",),
        "committee_risk": ("investment_committee/risk_officer",),
        "quant_risk": ("quant_strategy_desk/risk_auditor",),
        "stat_arb_risk": ("statistical_arbitrage_desk/risk_monitor",),
    },
    "macro_analysis": {
        "market": ("equity_research_team/macro_analyst",),
        "asset_returns": ("etf_allocation_desk/macro_allocator",),
        "global": ("macro_strategy_forum/global_economist",),
        "domestic": ("macro_strategy_forum/domestic_economist",),
        "rotation_cycle": ("sector_rotation_team/cycle_analyst",),
    },
    "options_analysis": {
        "embedded": ("convertible_bond_team/option_analyst",),
        "volatility": ("derivatives_strategy_desk/vol_analyst",),
        "strategy": ("derivatives_strategy_desk/strategy_designer",),
        "greeks_review": ("derivatives_strategy_desk/greeks_manager",),
        "earnings_event": ("earnings_research_desk/event_options_analyst",),
    },
    "performance_attribution": {
        "fund": ("fund_selection_panel/attribution_analyst",),
        "portfolio": ("portfolio_review_board/attribution_analyst",),
    },
    "policy_geopolitics": {
        "crisis": ("geopolitical_war_room/geopolitical_analyst",),
        "supply_chain": ("geopolitical_war_room/supply_chain_analyst",),
        "regulation": ("macro_strategy_forum/policy_analyst",),
    },
    "portfolio_allocation": {
        "etf_optimize": ("etf_allocation_desk/portfolio_optimizer",),
        "fof": ("fund_selection_panel/fof_optimizer",),
        "cross_asset": ("global_allocation_committee/allocator",),
        "global_equities": ("global_equities_desk/global_strategist",),
        "macro": ("macro_rates_fx_desk/macro_pm",),
    },
    "portfolio_risk": {
        "risk_budget": ("etf_allocation_desk/risk_budgeter",),
        "position_risk": ("portfolio_review_board/risk_inspector",),
        "drawdown": ("risk_committee/drawdown_analyst",),
        "tail": ("risk_committee/tail_risk_analyst",),
        "regime": ("risk_committee/regime_detector",),
        "risk_consolidation": ("risk_committee/aggregator",),
    },
    "rates_fx": {
        "credit_rates": ("credit_research_team/rate_analyst",),
        "global_rates": ("macro_rates_fx_desk/rates_analyst",),
        "fx": ("macro_rates_fx_desk/fx_strategist",),
    },
    "sector_analysis": {
        "opportunity": ("equity_research_team/sector_analyst",),
        "prosperity": ("sector_rotation_team/prosperity_analyst",),
    },
    "sentiment_analysis": {
        "market_flows": ("sector_rotation_team/flow_analyst", "sentiment_intelligence_team/flow_analyst",),
        "news": ("sentiment_intelligence_team/news_analyst",),
        "community": ("sentiment_intelligence_team/social_analyst",),
        "composite": ("sentiment_intelligence_team/signal_synthesizer",),
        "twitter": ("social_alpha_team/twitter_analyst",),
        "telegram": ("social_alpha_team/telegram_analyst",),
        "reddit": ("social_alpha_team/reddit_analyst",),
    },
    "statistical_research": {
        "ml_features": ("ml_quant_lab/feature_engineer",),
        "ml_model": ("ml_quant_lab/data_scientist",),
        "pair_correlation": ("pairs_research_lab/correlation_scanner",),
        "pair_cointegration": ("pairs_research_lab/cointegration_tester",),
        "requested_calculation": ("research/analyst",),
        "stat_arb_scan": ("statistical_arbitrage_desk/pair_scanner",),
    },
    "strategy_backtest": {
        "convertible": ("convertible_bond_team/cb_strategist",),
        "fixed_income": ("credit_research_team/fixed_income_strategist",),
        "event": ("event_driven_task_force/strategy_builder",),
        "ml_oos": ("ml_quant_lab/backtest_engineer",),
        "pairs": ("pairs_research_lab/pair_strategist",),
        "quant": ("quant_strategy_desk/backtester",),
        "rotation": ("sector_rotation_team/rotation_strategist",),
        "stat_arb": ("statistical_arbitrage_desk/arb_strategist",),
    },
    "technical_analysis": {
        "classic": ("technical_analysis_panel/classic_ta_analyst",),
        "ichimoku": ("technical_analysis_panel/ichimoku_analyst",),
        "harmonic": ("technical_analysis_panel/harmonic_analyst",),
        "wave": ("technical_analysis_panel/wave_analyst",),
        "smc": ("technical_analysis_panel/smc_analyst",),
    },
    "valuation": {
        "multimodel": ("fundamental_research_team/valuation_analyst",),
    },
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


def _referenced_source_prompts(source_refs):
    cited_lines = {}
    for ref in source_refs:
        filename, _, span = ref.rpartition(":")
        first, _, last = span.partition("-")
        path = _AGENT_DIR.parent / filename
        cited_lines.setdefault(path, set()).update(range(int(first), int(last or first) + 1))

    prompts = {}
    for path, lines in cited_lines.items():
        document = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
        agents = next(node for key, node in document.value if key.value == "agents")
        for agent in agents.value:
            fields = {key.value: node for key, node in agent.value}
            prompt = fields["system_prompt"]
            first = prompt.start_mark.line + (2 if prompt.style in ("|", ">") else 1)
            prompt_lines = set(range(first, first + len(prompt.value.splitlines())))
            if lines & prompt_lines:
                source = f"{path.stem}/{fields['id'].value}"
                assert prompt_lines <= lines, (source, sorted(prompt_lines - lines))
                prompts[source] = prompt.value
    return prompts


def _source_prompt_size(prompt):
    # Keep persona and skill text in the denominator. Exclude scheduling-only
    # placeholders and the scheduling clause of a mixed deliverable line.
    return sum(
        len(line.removesuffix(" and save it with write_file.").strip())
        for line in prompt.splitlines()
        if line.strip() != "{upstream_context}"
    )


@pytest.mark.parametrize("role", sorted(_ROLES))
def test_builtin_mode_methods_cover_source_prompts(desk_home, role):
    card = load_role_card(f"builtin/{role}")
    mode_sources = _MODE_SOURCES[role]
    prompts = _referenced_source_prompts(card.source_refs)
    assert {mode.name for mode in card.modes} == set(mode_sources)
    assert {source for sources in mode_sources.values() for source in sources} == set(prompts)

    for mode in card.modes:
        # This checks the authored shared and mode-specific content together.
        methods = (*card.methods, *(mode.methods or ()))
        migrated_size = sum(map(len, methods))
        source_size = sum(_source_prompt_size(prompts[source]) for source in mode_sources[mode.name])
        assert source_size > 0, (role, mode.name)
        assert 2 * migrated_size >= source_size, (role, mode.name, migrated_size, source_size)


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
    assert {"builtin/investment_committee", "builtin/equity_research_team"} <= set(list_definition_ids())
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


@pytest.mark.parametrize(("definition_id", "source", "instructions"), [
    ("builtin/sample", "legacy.yaml", "Use the coverage notes."),
    ("builtin/sample", None, None),
    ("user/sample", None, "Use the coverage notes."),
    ("user/sample", "  ", "Use the coverage notes."),
    ("user/sample", "legacy.yaml\n## Extra", "Use the coverage notes."),
])
def test_definition_rejects_custom_instructions_outside_migrated_users(definition_id, source, instructions):
    document = _authoring_doc({"node_id": "analysis", "kind": "review", "custom_instructions": instructions})
    with pytest.raises(ValueError, match=r"nodes\[1\]\.custom_instructions.*user definition with migrated_from"):
        compile_definition({**document, "definition_id": definition_id, "migrated_from": source})


def test_migrated_user_yaml_keeps_provenance_and_limits_effective_role_needs(desk_home):
    company = {"need_id": "company", "data_surface": "company.profile", "tool_name": "get_stock_profile"}
    prices = {"need_id": "prices", "data_surface": "market.prices", "tool_name": "get_market_data", "required": False}
    supplied = {"need_id": "supplied", "data_surface": "user.supplied"}
    _write_yaml(desk_home / "roles", "analyst", _card(
        data_requirements=[company],
        modes=[{"name": "prices", "data_requirements": [prices, supplied]}],
    ))
    analysis = {
        "node_id": "analysis", "kind": "role", "role_ref": {"role_id": "user/analyst"}, "mode": "prices",
        "custom_instructions": "Use the coverage notes.", "data_requirement_tools": ["get_market_data"],
    }
    document = {**_authoring_doc(analysis), "migrated_from": "legacy.yaml"}
    stored = _write_yaml(desk_home / "definitions", "migrated", document)
    (desk_home / "migration_state.json").write_text(json.dumps({
        "version": 2,
        "presets": {"legacy-digest": {
            "result": {"source": "legacy.yaml", "status": "migrated", "definition_id": "user/migrated",
                       "matches": [], "review": []},
            "output_hash": sha256(stored.read_bytes()).hexdigest(), "committed": True,
        }},
    }), encoding="utf-8")
    definition = load_definition("user/migrated")
    collect, node, _ = definition.nodes
    assert node.migration_source == definition.migrated_from == "legacy.yaml"
    assert node.custom_instructions == analysis["custom_instructions"]
    assert node.data_requirements == collect.data_requirements
    assert [(need.need_id, need.required) for need in node.data_requirements] == [("prices", False), ("supplied", True)]

    analysis["data_requirement_tools"] = []
    narrowed = compile_definition({**document, "definition_id": "user/migrated"})
    assert [need.need_id for need in narrowed.nodes[0].data_requirements] == ["supplied"]
    analysis["data_requirement_tools"] = ["get_stock_profile"]
    with pytest.raises(ValueError, match="data_requirement_tools.*tools outside user/analyst: get_stock_profile"):
        compile_definition({**document, "definition_id": "user/migrated"})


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


def test_compiler_requires_receipt_for_printable_migration_source(desk_home):
    document = _authoring_doc({"node_id": "analysis", "kind": "review", "custom_instructions": "Local notes."})
    document.update(definition_id="user/no-receipt", migrated_from="ordinary.yaml")
    with pytest.raises(ValueError, match="custom_instructions"):
        compile_definition(document)
