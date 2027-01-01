"""Playbook contract, template snapshots, and authoring mutations."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest

from src.desk.definitions import compile_definition, list_definition_ids, load_definition_document
from src.desk.playbook import compile_playbook

from .test_definitions import desk_home as desk_home


# In order: required step IDs, then each parallel batch as an ordered list of IDs.
TEMPLATE_STEPS = {
    "commodity_research_team": ("", ("supply_analyst demand_analyst",)),
    "convertible_bond_team": ("", ("bond_analyst equity_analyst option_analyst",)),
    "credit_research_team": ("", ("credit_analyst rate_analyst sector_credit_analyst",)),
    "crypto_research_lab": ("alpha_synthesizer", ("onchain_analyst defi_analyst crypto_sentiment_analyst",)),
    "crypto_trading_desk": ("desk_risk_manager", ("funding_basis_analyst liquidation_analyst flow_analyst",)),
    "derivatives_strategy_desk": ("strategy_designer greeks_manager", ()),
    "earnings_research_desk": ("earnings_strategist", ("fundamental_analyst revision_tracker event_options_analyst",)),
    "equity_research_team": ("stock", ()),
    "etf_allocation_desk": ("", ("etf_screener macro_allocator risk_budgeter",)),
    "event_driven_task_force": ("", ()),
    "factor_research_committee": ("backtest_reviewer", ()),
    "fund_selection_panel": ("", ()),
    "fundamental_research_team": ("", ("financial_analyst valuation_analyst quality_analyst",)),
    "geopolitical_war_room": ("chief_strategist", ("geopolitical_analyst energy_analyst supply_chain_analyst",)),
    "global_allocation_committee": ("", ("a_share_analyst crypto_analyst us_hk_analyst",)),
    "global_equities_desk": ("", ("a_share_researcher us_hk_researcher crypto_researcher",)),
    "investment_committee": (
        "bull_bear_debate_bull bull_bear_debate_bear bull_bear_debate_bull_rebuttal "
        "bull_bear_debate_bear_rebuttal independent_review chair_decision",
        ("bull_bear_debate_bull bull_bear_debate_bear", "bull_bear_debate_bull_rebuttal bull_bear_debate_bear_rebuttal"),
    ),
    "macro_rates_fx_desk": ("", ("rates_analyst fx_strategist commodity_inflation_analyst",)),
    "macro_strategy_forum": ("chief_strategist", ("global_economist domestic_economist policy_analyst",)),
    "ml_quant_lab": ("", ("feature_engineer data_scientist",)),
    "pairs_research_lab": ("microstructure_reviewer", ()),
    "portfolio_review_board": ("chief_investment_officer", ("attribution_analyst risk_inspector execution_analyst",)),
    "quant_strategy_desk": ("risk_auditor", ("screener factor_miner",)),
    "research": ("", ()),
    "risk_committee": ("", ("drawdown_analyst tail_risk_analyst regime_detector",)),
    "sector_rotation_team": ("", ("cycle_analyst prosperity_analyst flow_analyst",)),
    "sentiment_intelligence_team": ("", ("news_analyst social_analyst flow_analyst",)),
    "social_alpha_team": ("", ("twitter_analyst telegram_analyst reddit_analyst",)),
    "statistical_arbitrage_desk": ("risk_monitor", ("pair_scanner microstructure_analyst",)),
    "technical_analysis_panel": (
        "signal_aggregator", ("classic_ta_analyst ichimoku_analyst harmonic_analyst wave_analyst smc_analyst",),
    ),
    "value_investing_committee": ("chair", ("buffett munger duan_yongping li_lu",)),
}

# Only templates whose explicitly pinned original-reading roles moved to v3.
ORIGINAL_READER_TEMPLATE_V3 = {
    "earnings_research_desk", "factor_research_committee", "fundamental_research_team",
    "investment_committee", "quant_strategy_desk", "statistical_arbitrage_desk",
}


def test_snapshots_cover_all_packaged_templates(desk_home):
    assert len(TEMPLATE_STEPS) == 31
    assert set(list_definition_ids()) == {f"builtin/{name}" for name in TEMPLATE_STEPS}


@pytest.mark.parametrize("name", TEMPLATE_STEPS)
def test_template_step_snapshots(name, desk_home):
    document = load_definition_document(f"builtin/{name}")
    values = {variable["name"]: f"fixture:{variable['name']}" for variable in document["variables"]}
    playbook = compile_playbook(document, values, "zh-Hant")
    revision = 3 if name in ORIGINAL_READER_TEMPLATE_V3 else 1
    assert (playbook.definition_id, playbook.revision, playbook.language) == (document["definition_id"], revision, "zh-Hant")
    source_roles = [node for node in document["nodes"] if node["kind"] not in ("collect", "report")]
    steps_by_id = {step.step_id: step for step in playbook.steps}
    for node in source_roles:
        if node["kind"] != "debate":
            assert steps_by_id[node["node_id"]].mode == node.get("mode")
    assert len(playbook.steps) == len(source_roles) + 3 * sum(node["kind"] == "debate" for node in source_roles)
    assert all(value in playbook.goal for value in values.values())
    report = next(node for node in document["nodes"] if node["kind"] == "report")
    assert tuple(section.lower().replace(" ", "_") for section in playbook.report_sections) == tuple(
        port["name"] for port in report["inputs"]
    )
    seen = set()
    groups = defaultdict(list)
    for step in playbook.steps:
        assert step.step_id not in seen and set(step.after) <= seen
        assert step.role_id.startswith("builtin/")
        assert all(value in step.instruction for value in values.values())
        seen.add(step.step_id)
        if step.parallel_group:
            groups[step.parallel_group].append(step.step_id)
    assert (
        " ".join(step.step_id for step in playbook.steps if step.required),
        tuple(" ".join(group) for group in groups.values()),
    ) == TEMPLATE_STEPS[name]


def test_native_debate_seals_two_openings_before_one_rebuttal_round(desk_home):
    document = load_definition_document("builtin/investment_committee")
    assert document["nodes"][1]["parameters"]["rounds"] == 2
    graph = compile_definition(document)
    playbook = compile_playbook(graph, {"target": "DEMO", "market": "TEST-MARKET"}, "ja")
    bull, bear, bull_reply, bear_reply, review, chair = playbook.steps
    assert [step.mode for step in playbook.steps] == ["bull", "bear", "bull", "bear", "committee_risk", "investment"]
    assert bull.blind_group == bull.parallel_group == bear.blind_group == bear.parallel_group
    assert bull.blind_group
    assert bull.after == bear.after == ()
    assert "For DEMO (market: TEST-MARKET)" in bull.instruction
    assert "buffett-quality-franchise" in bull.instruction
    assert "munger-inversion" not in bull.instruction
    assert "munger-inversion" in bear.instruction
    assert "For DEMO (market: TEST-MARKET)" in bear.instruction
    assert bull_reply.blind_group is None and bear_reply.blind_group is None
    assert bull_reply.parallel_group == bear_reply.parallel_group != bull.parallel_group
    assert bull_reply.after == bear_reply.after == (bull.step_id, bear.step_id)
    assert review.after == (bull_reply.step_id, bear_reply.step_id)
    assert chair.after == (review.step_id, bull_reply.step_id, bear_reply.step_id)
    with pytest.raises(FrozenInstanceError):
        review.required = False


@pytest.fixture
def edited(desk_home):
    document = load_definition_document("builtin/fundamental_research_team")
    document.update(definition_id="user/edited", revision=4, display_name="自定义研究")
    document["variables"].append({"name": "horizon", "value_type": "number", "default": 90})
    document["playbook"] = {
        "stages": [["quality_analyst"], ["valuation_analyst", "financial_analyst"]],
        "required": {"quality_analyst": True, "valuation_analyst": False},
        "blind_pairs": [["financial_analyst", "valuation_analyst"]],
        "goal": "Assess {target} over {horizon} days",
        "report_sections": ["Thesis on {target}", "Decision and open issues"],
    }
    return document


def test_edited_steps_override_graph_and_preserve_user_pair_order(edited):
    values = {"target": "DEMO {horizon}", "market": "TEST-MARKET"}
    before = deepcopy(edited)
    playbook = compile_playbook(edited, values, "zh-CN")
    first, bull, bear, bull_reply, bear_reply = playbook.steps
    assert [(step.step_id, step.required) for step in playbook.steps] == [
        ("quality_analyst", True), ("financial_analyst", True), ("valuation_analyst", False),
        ("financial_analyst_rebuttal", True), ("valuation_analyst_rebuttal", False),
    ]
    assert bull.after == bear.after == (first.step_id,)
    assert bull.blind_group == bear.blind_group == bull.parallel_group
    assert bull_reply.after == bear_reply.after == (bull.step_id, bear.step_id)
    assert bull_reply.blind_group is None and bear_reply.blind_group is None
    assert "bull opening" in bull.instruction and "bear opening" in bear.instruction
    assert playbook.goal.startswith("Assess DEMO {horizon} over 90 days\n")
    assert playbook.report_sections == ("Thesis on DEMO {horizon}", "Decision and open issues")
    assert (playbook.title, playbook.revision, playbook.language) == ("自定义研究", 4, "zh-CN")
    assert before == edited


@pytest.mark.parametrize(("field", "value"), [
    ("stages", [["quality_analyst", "quality_analyst"], ["valuation_analyst"]]),
    ("stages", [["quality_analyst"], [], ["valuation_analyst", "financial_analyst"]]),
    ("stages", [["quality_analyst"], ["valuation_analyst", "collect", "financial_analyst"]]),
    ("required", {"quality_analyst": "false"}),
    ("required", {"unknown": True}),
    ("blind_pairs", [["financial_analyst", "quality_analyst"]]),
    ("blind_pairs", [["financial_analyst", "financial_analyst"]]),
    ("blind_pairs", [["financial_analyst", "valuation_analyst"], ["valuation_analyst", "financial_analyst"]]),
    ("report_sections", ["  "]),
    ("goal", []),
])
def test_invalid_playbook_mutations_are_rejected(field, value, edited):
    edited["playbook"][field] = value
    with pytest.raises(ValueError, match=rf"^playbook\.{field}"):
        compile_definition(edited)
    with pytest.raises(ValueError, match=rf"^playbook\.{field}"):
        compile_playbook(edited, {"target": "DEMO", "market": "TEST"}, "en")


@pytest.mark.parametrize(("user_vars", "reason"), [
    ({"market": "TEST"}, "Missing Desk input 'target'"),
    ({"target": " ", "market": "TEST"}, "Missing Desk input 'target'"),
    ({"target": "DEMO", "market": "TEST", "horizon": None}, "Desk input 'horizon' must be a string"),
    ({"target": "DEMO", "market": "TEST", "other": "typo"}, "Undeclared Desk inputs: other"),
])
def test_invalid_input_mutations_fail_before_playbook_generation(edited, user_vars, reason):
    with pytest.raises(ValueError, match=reason):
        compile_playbook(edited, user_vars, "en")


def test_debate_generated_ids_do_not_collide_with_saved_role(desk_home):
    document = load_definition_document("builtin/investment_committee")
    document["nodes"].insert(1, {
        "node_id": "bull_bear_debate_bull", "kind": "role", "role_ref": {"role_id": "builtin/valuation"},
    })
    document["edges"].extend([
        {"source": "collect", "target": "bull_bear_debate_bull"},
        {"source": "bull_bear_debate_bull", "target": "bull_bear_debate"},
    ])
    steps = compile_playbook(document, {"target": "DEMO", "market": "TEST"}, "en").steps
    ordinary, opening = steps[:2]
    assert ordinary.step_id == "bull_bear_debate_bull"
    assert opening.step_id == "bull_bear_debate_bull_2"
    assert opening.after == (ordinary.step_id,)
    assert len({step.step_id for step in steps}) == len(steps)


def test_decision_section_metadata_is_structural():
    document = load_definition_document("builtin/investment_committee")
    variables = {"target": "NVDA.US", "market": "US equities"}
    assert compile_playbook(document, variables, "en").decision_sections == ("Main result",)
    document["playbook"] = {"report_sections": ["Decision", {"title": "Vote {target}", "role": "decision"}]}
    playbook = compile_playbook(document, variables, "en")
    assert playbook.report_sections == ("Decision", "Vote NVDA.US")
    assert playbook.decision_sections == ("Vote NVDA.US",)

    document["playbook"]["report_sections"].append("vote {target}")
    with pytest.raises(ValueError, match="decision headings must be unique"):
        compile_playbook(document, variables, "en")


def test_opening_only_feeds_both_seats_to_review_and_allows_removing_review(desk_home):
    document = load_definition_document("builtin/investment_committee")
    document["nodes"][1]["parameters"]["rounds"] = 1
    values = {"target": "DEMO", "market": "US"}
    bull, bear, review, chair = compile_playbook(document, values, "en").steps
    assert bull.blind_group == bear.blind_group and bull.blind_group
    assert review.after == (bull.step_id, bear.step_id)
    assert review.step_id in chair.after
    document["nodes"] = [node for node in document["nodes"] if node["kind"] != "review"]
    document["edges"] = [edge for edge in document["edges"] if review.step_id not in (edge["source"], edge["target"])]
    document["edges"].append({"source": "bull_bear_debate", "target": "chair_decision"})
    first, second, decision = compile_playbook(document, values, "en").steps
    assert decision.after == (first.step_id, second.step_id)


def test_custom_blind_pair_uses_authored_seat_order_for_rounds(edited):
    edited["playbook"]["pair_rounds"] = {"financial_analyst": 1}
    values = {"target": "DEMO", "market": "US"}
    first, bull, bear = compile_playbook(edited, values, "en").steps
    assert bull.after == bear.after == (first.step_id,)
    assert bull.blind_group and bull.blind_group == bear.blind_group
    for invalid in ({"financial_analyst": True}, {"financial_analyst": 3}, {"valuation_analyst": 1}):
        edited["playbook"]["pair_rounds"] = invalid
        with pytest.raises(ValueError, match="pair_rounds"):
            compile_playbook(edited, values, "en")
