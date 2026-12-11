"""Phase zero through the two real templates, persistence and public read paths."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from io import StringIO
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from rich.console import Console

import api_server
import src.api.swarm_routes as swarm_routes
import src.swarm.store as store_mod
from src.agent.tools import BaseTool, ToolRegistry
from src.config.accessor import get_env_config
from src.desk.contracts import (
    DEFAULT_BUDGET_PROFILE,
    Allocation,
    Claim,
    DataRequirement,
    DebateSide,
    DebateSpeech,
    EvidenceKind,
    EvidenceProjection,
    EvidenceRecord,
    NodeKind,
    Rebuttal,
    RebuttalStance,
    RefetchRequest,
    RefetchSelector,
)
from src.desk.definitions import compile_definition, load_definition, load_role_card
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.nodes import CitedText, ModelResponse, build_prompt, model_tools, research_tools
from src.desk.refetch import InjectedRefetchBatch
from src.desk.runner import _ReportCitations, _checked, _report_labels, run_desk
from src.product.tool_policy import ToolPolicy
from src.swarm.models import RunStatus, TaskStatus
from src.swarm.runtime import cancel_indexed_run
from src.swarm.store import SwarmStore
from src.tools.financial_statements_tool import FinancialStatementsTool
from src.tools.get_fundamentals_tool import GetFundamentalsTool
from src.tools.market_data_tool import MarketDataTool
from src.tools.options_chain_tool import OptionsChainTool
from src.tools.quantlib_tool import QuantlibCallTool
from src.tools.stock_news_tool import StockNewsTool
from src.tools.stock_profile_tool import StockProfileTool
from src.tools.trading_connector_tool import TradingPositionsTool

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "evidence.json").read_text())
AS_OF = datetime.fromisoformat(FIXTURE["as_of"])
COMMITTEE = "investment_committee"
EQUITY = "equity_research_team"
VARIABLES = {"market": "DEMO-MARKET", "target": "DEMO", "goal": "Find candidates"}
COMMITTEE_VARIABLES = {key: VARIABLES[key] for key in ("market", "target")}
DEFERRED = "stock.candidate_statements"
FORBIDDEN = frozenset({"trading_positions", "trading_place_order", "write_file", "bash", "spawn_agent", "backtest"})
MARKERS = {side: f"private-{side.value}-opening" for side in DebateSide}


class UncallableTool(BaseTool):
    """A registry entry that fails the test if an adapter tries to invoke it."""

    def __init__(self, name):
        self.name = name

    def execute(self, **kwargs):
        """Fail immediately on an attempt to execute one of the excluded tools."""
        pytest.fail(f"Unexpected tool invocation: {self.name}")


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Use temporary HOME and a real store for both Desk and its Swarm readers."""
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setattr(api_server, "_API_KEY", "")
    store = SwarmStore(tmp_path / ".vibe-trading" / "swarm" / "runs")
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", SimpleNamespace(_store=store))
    return store


@pytest.fixture
def registry(monkeypatch):
    """Register real read/compute tool classes with execution disabled."""
    return _offline_registry(monkeypatch)


def _offline_registry(monkeypatch):
    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)

    def forbidden(*args, **kwargs):
        pytest.fail("Offline scripts must not execute tools")

    for tool in (
        MarketDataTool(roots=policy.file_roots), FinancialStatementsTool(), GetFundamentalsTool(),
        StockNewsTool(), StockProfileTool(), OptionsChainTool(), QuantlibCallTool(roots=policy.file_roots),
        TradingPositionsTool(),
    ):
        monkeypatch.setattr(type(tool), "execute", forbidden)
        registry.register(tool)
    for name in FORBIDDEN - {"trading_positions"}:
        registry.register(UncallableTool(name))
    return registry


def _records(row, visibility):
    key, subject, metric, value, unit = row
    record = EvidenceRecord(
        evidence_id=key, kind=EvidenceKind.OBSERVATION, subject=subject, source="frozen-e2e-fixture",
        locator=f"fixtures/evidence.json#{key}", value=value, field=metric, unit=unit,
        retrieved_at=AS_OF, available_at=AS_OF, observed_at=AS_OF, content_hash="",
        visibility=visibility,
    )
    return (replace(record, content_hash=evidence_content_hash(record)),)


def _value(request, key, *, prefix=""):
    record = next(record for record in request.projection.records if record.evidence_id == key)
    unit = f" {record.unit}" if record.unit else ""
    return CitedText(text=f"{prefix}{record.field}: {record.value}{unit}.\nref: {key}::{record.field}",
                     evidence_ids=(key,))


def _response(outputs=None, **kwargs):
    return ModelResponse(used=Allocation(tokens=7, requests=1), outputs=outputs or {}, **kwargs)


def _fill_ports(request, outputs, *, generated=()):
    return {
        **{port.name: CitedText(text="Fixture analysis completed.") for port in request.node.outputs
           if port.name not in generated},
        **outputs,
    }


def _port_response(request, outputs):
    return _response(_fill_ports(request, outputs))


class Scripts:
    """Small script clients backed by frozen observations and actual bound ports."""

    def __init__(self, store, visibility):
        self.store = store
        self.visibility = visibility
        self.calls = []
        self.initial_calls = []
        self.late_calls = []
        self.opens = Event()
        self._lock = Lock()

    def estimate(self, request):
        """Supply a fixed reservation larger than the scripted usage."""
        return Allocation(tokens=10, requests=1)

    def initial(self, need, variables, as_of, tools):
        """Return static data, deferring the candidate's financial statements."""
        assert as_of == AS_OF and variables["market"] == "DEMO-MARKET"
        assert tools == (frozenset({need.tool_name}) if need.tool_name else frozenset())
        self.initial_calls.append(need.data_surface)
        if need.data_surface == DEFERRED:
            return None
        row = FIXTURE["initial"].get(need.data_surface)
        return _records(row, self.visibility) if row else ()

    def late(self, request, tools):
        """Provide the candidate data using the sector-driven selector."""
        assert request.need_id == DEFERRED and request.node_id == "stock"
        assert request.selector.subjects == ("DEMO-A",)
        assert request.selector.fields == ("revenue",)
        assert request.selector.as_of == AS_OF
        assert "get_financial_statements" in tools and not tools & FORBIDDEN
        self.late_calls.append((request, tools))
        return InjectedRefetchBatch(
            _records(FIXTURE["late"], frozenset({"stock", "report", "macro"})),
            {"revenue": "revenue growth"},
        )

    def complete(self, request):
        """Return the requested role, debate, or synthesis output."""
        with self._lock:
            self.calls.append(request)
        assert not request.tools & FORBIDDEN
        if request.node.kind is NodeKind.DEBATE:
            return self._debate(request)

        node = request.node.node_id
        match node:
            case "independent_review":
                assert all(marker in request.inputs["openings"][0].text for marker in MARKERS.values())
                assert request.inputs["issues"][0].text == "No unresolved issues."
                assert request.inputs["rebuttals"]
                verdict = _value(request, "fixture-close", prefix="Conditional support. ")
                return _port_response(request, {"audit_findings": verdict, "review_verdict": verdict})
            case "chair_decision":
                assert request.inputs["risk_verdict"][0].text.startswith("Conditional support.")
                return _port_response(request, {
                    "decision": _value(request, "fixture-close", prefix="Watchlist only. "),
                    "open_issues": CitedText(text="Confirm earnings durability."),
                    "review_triggers": CitedText(text="Revisit after the next filing."),
                })
            case "macro":
                return _port_response(request, {"market_transmission": _value(request, "fixture-inflation")})
            case "sector":
                assert "fixture-inflation" in request.inputs["macro_context"][0].evidence_ids
                return _port_response(request, {
                    "sector_ranking": _value(request, "fixture-sector-sales"),
                    "candidate_sectors": CitedText(text="Semiconductors", evidence_ids=("fixture-sector",)),
                })
            case "stock":
                assert request.inputs["sector_context"][0].text == "Semiconductors"
                if not any(record.evidence_id == "fixture-candidate-sales" for record in request.projection.records):
                    return _response(refetch=RefetchRequest(
                        node_id="stock", need_id=DEFERRED, port="snapshot", reason="Check the selected sector member.",
                        selector=RefetchSelector(subjects=("DEMO-A",), fields=("revenue",), limit=1),
                    ))
                return _port_response(request, {"ranked_candidates": _value(request, "fixture-candidate-sales", prefix="Demo Foundry. ")})
            case "valuation":
                assert "quantlib_call" in request.tools
                return _port_response(request, {"comparable_multiples": _value(request, "fixture-peer")})
            case "report":
                assert not request.tools
                evidence = next(iter(request.inputs.values()), ())
                body = evidence[0] if evidence else CitedText(text="There are gaps in the research.")
                return _port_response(request, {"report_md": body})
        pytest.fail(f"No script for {node}")

    def _debate(self, request):
        side = request.side
        opponent = DebateSide.BEAR if side is DebateSide.BULL else DebateSide.BULL
        if request.round_number == 1:
            assert request.opponent_claims == ()
            assert not any(marker in request.prompt for marker in MARKERS.values())
            if side is DebateSide.BULL:
                self.opens.set()
            else:
                assert self.opens.wait(5)
                (stored_run,) = self.store.list_runs()
                for path in self.store.run_dir(stored_run.id).rglob("*"):
                    if path.is_file():
                        assert all(marker not in path.read_text() for marker in MARKERS.values())
            return _response(speech=DebateSpeech(claims=(Claim(
                claim_id=f"claim-{side.value}", side=side,
                text=f"{MARKERS[side]}: {_value(request, 'fixture-close').text}",
                evidence_ids=("fixture-close",), reversal_condition="Reverse if liquidity deteriorates.",
            ),)))
        assert len(request.opponent_claims) == 1 and request.opponent_claims[0].side is opponent
        assert MARKERS[opponent] in request.prompt and MARKERS[side] not in request.prompt
        return _response(speech=DebateSpeech(rebuttals=(Rebuttal(
            target_claim_id=request.opponent_claims[0].claim_id, side=side, stance=RebuttalStance.CHALLENGE,
            text=_value(request, "fixture-close", prefix="Price alone is insufficient. ").text,
            evidence_ids=("fixture-close",),
        ),)))


def _setup(template, store):
    definition = replace(load_definition(f"builtin/{template}"), as_of=AS_OF)
    return definition, Scripts(store, frozenset(node.node_id for node in definition.nodes))


def test_report_keeps_segment_citations_and_records_unverified_segments(isolated, registry):
    """Carry separate citations through a role artifact, ledger grants and report."""
    definition, scripts = _setup(EQUITY, isolated)
    complete = scripts.complete
    segments = [
        {"text": "Inflation rounded to 2.70%.\nref: fixture-inflation::inflation",
         "evidence_ids": ["fixture-inflation"], "role": "observed"},
        {"text": "Sector sales growth is 8.40%.\nref: fixture-sector-sales::sales growth",
         "evidence_ids": ["fixture-sector-sales"], "role": "observed"},
        {"text": "Inflation was 8.40%.\nref: fixture-inflation::inflation",
         "evidence_ids": ["fixture-inflation"], "role": "observed"},
        {"text": "Allocate a position.", "evidence_ids": [], "role": "proposed",
         "proposed_values": [{"value": 0.30, "kind": "position"}]},
        {"text": "Confidence is high.", "evidence_ids": [], "role": "judgment",
         "proposed_values": [{"value": 73, "kind": "probability"}]},
    ]
    expected = CitedText.from_payload({"segments": [
        {**segment, "unverified": index == 2} for index, segment in enumerate(segments)
    ]}, stored=True)

    def segment_outputs(request):
        if request.node.node_id == "macro":
            return _port_response(request, {"market_transmission": CitedText.from_payload({"segments": segments})})
        if request.node.node_id == "report":
            return _response({"report_md": CitedText.from_payload({"segments": segments})})
        if request.node.node_id == "sector":
            assert request.inputs["macro_context"][0] == expected
        return complete(request)

    scripts.complete = segment_outputs
    run = _run(definition, scripts, registry, language="zh-CN")
    assert run.status is RunStatus.completed
    body, footer = run.final_report.split("\n## 证据\n")
    assert "[evidence:" not in body
    assert "Inflation rounded to 2.70%. [1]\n" in body
    assert "Sector sales growth is 8.40%. [2]\n" in body
    assert body.count("Inflation was 8.40%.\n\n<!-- desk-verification -->\n\n**未核实** [1]") == 2
    assert body.count("Allocate a position. **建议**") == 2
    assert body.count("Confidence is high. **判断**") == 2
    assert body.count("**未核实**") == 2
    assert body.count("0.3% NAV") == body.count("73%") == 1
    assert "## 建议值\n\n- position — 0.3% NAV\n- probability — 73%" in body
    assert "ref:" not in body
    assert body.startswith("# 研究台报告\n\n**状态：已完成**")
    assert "## 宏观展望" in body
    assert re.search(r"(?m)^- \[1] .*fixture-inflation`$", footer)
    assert re.search(r"(?m)^- \[2] .*fixture-sector-sales`$", footer)
    desk = isolated.run_dir(run.id) / "desk"
    artifact = json.loads((desk / "nodes" / "macro.json").read_text())
    assert CitedText.from_payload(artifact["outputs"]["market_transmission"], stored=True) == expected
    assert json.loads((desk / "run_card.json").read_text())["unverified_segments"] == body.count("**未核实**")


@pytest.mark.parametrize(("text", "value", "unit", "unverified"), [
    ("Revenue reached 478.834B.", {"rows": ["478834100000"]}, "USD", False),
    ("The yield was 4.13%.", 0.0413, "ratio", False),
    ("The yield was 4.13%.", 0.04135, None, True),
    ("The yield was 4.13%.", 0.04125, None, True),
    ("The yield was 4.13%.", 0.041349, "ratio", False),
    ("The yield was 4.13%.", 0.041349, None, True),
    ("The yield was 0.05%.", 0.05, None, True),
    ("The yield was 5 percent.", 0.05, None, True),
    ("The yield was 5 percent.", 0.05, "ratio", False),
    ("The yield was 0.05 percent.", 0.05, "percent", False),
    ("The yield was 5.00 percent.", 5, "USD", True),
    ("The yield was 4.13%.", "4.13%", None, False),
    ("The yield was 413 bps.", "4.13%", None, False),
    ("Flow: ($2.10m).", -2100000, "USD", False),
    ("Close: $42.50, open: $43.12.", {"close":42.499, "open":43.12}, "USD", False),
    ("The yield was 4.13%.", 0.041351, None, True),
    ("The yield was 4.13%.", 41.3, None, True),
    ("The yield was 4.13%.", 4.13, "%", False),
    ("The yield was 4.13%.", 0.0413, "USD", True),
    ("Close: 42.50, target: 98.70.", 42.499, "USD", True),
    ("Close: 42.51.", 42.499, "USD", True),
    ("Close: $ 2025.", 12, "USD", True),
    ("Close: $2025.", 2024.5, "USD", True),
    ("Close: $2025.", 2024.49, "USD", True),
    ("Flow: $-130.6 M.", -130577579.0, "USD", False),
    ("Flow: −$130.6M.", -130577579.0, "USD", False),
    ("Flow: -$130.6M.", 130577579.0, "USD", True),
    ("Flow: `-$150.6M`.", -130577579.0, "USD", True),
    ("Flow: -$130,577,579.", -130577579.0, "USD", False),
    ("Flow: 2 K.", 2500, "USD", True),
    ("Flow: 2 K.", 2500.01, "USD", True),
    ("Flow: 1.00T.", 1005000000000, "USD", True),
    ("净流出为−13,057.8万。", -130577579.0, "USD", False),
    ("净流出为−1.306亿。", -130577579.0, "USD", False),
])
def test_report_numeric_check_uses_displayed_units_and_precision(text, value, unit, unverified):
    """Check strict display rounding, unit conversion and all displayed measurements."""
    records = _records(("metric", "DEMO", "value", value, unit), frozenset({"report"}))
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records,
    )
    citations = _ReportCitations(projection, _report_labels("ja"))
    fields = ("close", "open") if isinstance(value, dict) and "close" in value else (
        ("rows[0]",) if isinstance(value, dict) else ("value", "value") if ", target:" in text else ("value",)
    )
    refs = "\n".join(f"ref: metric::{field}" for field in fields)
    checked = _checked(CitedText(text=f"{text}\n{refs}", evidence_ids=("metric",)), projection)
    assert checked.segments[0].unverified is unverified
    result = citations.render(checked)
    assert result == text + (_verification_marker("Unverified") if unverified else "") + " [1]"
    assert citations.unverified_segments == int(unverified)
    assert "\n## Evidence\n" in citations.footer()


def _verification_marker(label):
    return f"\n\n<!-- desk-verification -->\n\n**{label}**"


def test_report_roles_are_declared_not_inferred():
    """Check role and explicit decision values independently."""
    records = _records(("flow", "DEMO", "flow", -13_057.8, None), frozenset({"report"}))
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records,
    )
    citations = _ReportCitations(projection, _report_labels("en"))
    def render(payload):
        return citations.render(_checked(CitedText.from_payload(payload), projection))

    marker = _verification_marker("Unverified")
    proposal = {"text": "Target: +13,057.8.", "evidence_ids": ["flow"], "role": "proposed"}
    assert render(proposal) == f"Target: +13,057.8.{marker} **Proposal** [1]"
    declared = {**proposal, "proposed_values": [{"value": 13057.8, "kind": "target"}]}
    assert render(declared) == f"Target: +13,057.8.{marker} **Proposal** [1]"
    assert citations.suggested_values() == ""
    for observed in (
        {**proposal, "role": "observed"},
        {"text": "Flow: -130,578.0.", "evidence_ids": ["flow"], "role": "observed"},
        {"text": "Flow: +13,057.8.", "evidence_ids": ["flow"]},
    ):
        assert render(observed).endswith("**Unverified** [1]")
    assert render({"text": "Flow: -13,057.8.\nref: flow::flow", "evidence_ids": ["flow"]}) == "Flow: -13,057.8. [1]"
    judgment = {"text": "Confidence: 73.0%.", "evidence_ids": [], "role": "judgment"}
    assert render(judgment) == f"Confidence: 73.0%.{marker} **Judgment**"
    assert citations.unverified_segments == 6
    for paragraph in (proposal, judgment):
        with pytest.raises(ValueError, match="outside its projection"):
            CitedText.from_payload({**paragraph, "evidence_ids": ["hidden"]}).checked({"flow"})
    with pytest.raises(ValueError, match="NumericRole"):
        CitedText.from_payload({**proposal, "role": "unrecognized"})


@pytest.mark.parametrize("quoted_currency", [False, True], ids=["bare", "archived-market-shape"])
def test_tnx_archive_percent_is_verified(quoted_currency):
    """Verify the archived close and retain the sign and scale constraints."""
    payload = {"^TNX": [{"trade_date": "2026-12-10T00:00:00", "close": 4.928999900817871}]}
    if quoted_currency:
        payload.update({"^VIX": [{"close": 26.92}], "HYG.US": [{"close": 75.95}]})
        payload["_provenance"] = {"^TNX": {"quote_currency": "USD", "timestamp_basis": "session_date"}}
    (record,) = _records(("rates", "market.risk_history", "market.risk_history", payload, None), frozenset({"report"}))
    record = replace(record, source="get_market_data")
    record = replace(record, content_hash=evidence_content_hash(record))
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=(record,),
    )
    citations = _ReportCitations(projection, _report_labels("zh-CN"))
    for shown, marker in (
        ("+4.929%", ""), ("+49.29%", _verification_marker("未核实")), ("-4.929%", _verification_marker("未核实")),
    ):
        text = f"^TNX close: {shown}."
        output = CitedText(text=f"{text}\nref: rates::^TNX[0].close", evidence_ids=("rates",))
        assert citations.render(_checked(output, projection)) == f"{text}{marker} [1]"
    if quoted_currency:
        archived = "宏观：VIX 26.92、10Y 4.929%、HYG 75.95；风险偏好与估值端偏逆风，但信用端尚未显示急跌式压力。"
        refs = '\nref: rates::^VIX[0].close\nref: rates::^TNX[0].close\nref: rates::["HYG.US"][0].close'
        output = CitedText(text=archived + refs, evidence_ids=("rates",))
        assert citations.render(_checked(output, projection)) == f"{archived} [1]"


@pytest.mark.parametrize(("text", "unverified"), [
    (
        "The latest daily flow snapshot shows main flow of -$130.6M and super-large flow of -$117.4M; "
        "this is a single-session distribution signal, not proof of sustained institutional selling.",
        False,
    ),
    (
        "bear (challenge): Elevated VIX and VVIX are not a washout signal by themselves. Main flows of "
        "-$130.6M and super-large flows of -$117.4M show distribution; contrarian support requires "
        "evidence of flow stabilization, which is not present.",
        False,
    ),
    (
        "Sample windows: price history 2025-01-02 to 2026-12-10; fundamentals are TTM as of 2026-12-11; "
        "market risk series 2026-06-01 to 2026-12-11; fund flows 2026-10-29 to 2026-12-10.",
        False,
    ),
    ("Main flows of -$150.6M and super-large flows of -$137.4M show distribution.", True),
    ("Main flows on 2026-12-10 were -$150.6M.", True),
    ("MSFT.US 2025 earnings, 09-14 review, file date 20251210, peer 0700.HK and metric `SMA20`.", False),
    ("On 09-14, peer 0700.HK recorded -$150.6M.", True),
], ids=[
    "live-flow-summary", "live-flow-rebuttal", "live-dates",
    "wrong-both-flow-values", "wrong-flow-on-date", "dates-and-codes", "wrong-flow-with-code",
])
def test_msft_report_citation_regression(text, unverified):
    """Replay the flagged text with the minimum relevant row from the real ledger."""
    flow_id = "fetch:961359ae7b4d423ba93e3c588c432aea"
    flow_row = {"timestamp": "2026-12-10", "main": -130577579.0, "super_large": -117423025.0}
    records = _records(
        (flow_id, "MSFT.US", "issuer.market_flows", {"data": {"MSFT.US": {"rows": [flow_row]}}}, None),
        frozenset({"report"}),
    )
    projection = EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="", records=records,
    )
    citations = _ReportCitations(projection, _report_labels("zh-CN"))
    refs = "\n".join(
        f'ref: {flow_id}::data["MSFT.US"].rows[0].{field}'
        for field in ("main", "super_large")[:text.count("$")]
    )
    output = CitedText(text=f"{text}\n{refs}", evidence_ids=(flow_id,))
    assert citations.render(_checked(output, projection)) == (
        text + (_verification_marker("未核实") if unverified else "") + " [1]"
    )
    assert citations.unverified_segments == int(unverified)


@pytest.mark.parametrize(("text", "role", "field", "valid"), [
    ("25", "count", "articles", True),
    ("26", "count", "articles", False),
    ("25 articles", "observed", None, False),
    ("999", "count", "articles", False),
    ("25%", "count", "articles", False),
    ("25 articles and 26 expirations", "count", "articles", False),
    ("26", "count", "expirations", True),
    ("25", "count", "companies", False),
    ("0", "count", "dividends", True),
    ("25 companies went bankrupt", "count", "articles", False),
    ("25 articles were never retrieved", "count", "articles", False),
    ("Backtest used 25 articles", "count", "articles", False),
])
def test_count_checks_the_cited_list_length(text, role, field, valid):
    """Verify explicit counts without borrowing measurements or ambiguous lists."""
    from src.desk.nodes import CitedSegment

    value = {"data": {"articles": [{"weight": 999}] * 25, "expirations": ["2026-12-11"] * 26, "dividends": []}}
    records = _records(("result", "DEMO", "value", value, None), frozenset({"report"}))
    projection = EvidenceProjection(snapshot_id="", version=0, as_of=AS_OF, projection_hash="", records=records)
    citations = _ReportCitations(projection, _report_labels("en"))
    segment = CitedText(segments=(CitedSegment(
        text=text, evidence_ids=("result",), role=role, list_path=("data", field) if field else None,
    ),))
    if text == "Backtest used 25 articles":
        with pytest.raises(ValueError, match="Backtest numbers must match"):
            _checked(segment, projection)
        return
    shown = f"This page has {text} entries (data.{field})." if valid else text + _verification_marker("Unverified")
    assert citations.render(_checked(segment, projection)) == f"{shown} [1]"
    assert citations.unverified_segments == int(not valid)


@pytest.mark.parametrize("evidence_ids", [(), ("a", "b"), ("a", "a")])
def test_count_requires_exactly_one_citation(evidence_ids):
    """Refuse missing, multiple and repeated citations on a count paragraph."""
    from src.desk.nodes import CitedSegment

    count = CitedText(segments=(CitedSegment(text="25 articles", evidence_ids=evidence_ids, role="count"),))
    with pytest.raises(ValueError, match="exactly one"):
        count.checked({"a", "b"})


def test_structure_only_model_output_does_not_require_a_citation():
    """Allow identifier and date metadata in an uncited segment."""
    segment = CitedText(text="MSFT.US window opened 09-14 and ended 2026-12-10; peer 0700.HK.")
    assert segment.checked(set()) == segment


def _run(definition, scripts, registry, **kwargs):
    variables = {spec.name: VARIABLES[spec.name] for spec in definition.variables if spec.name in VARIABLES}
    return run_desk(
        definition, variables=variables, store=scripts.store, registry=registry, initial_fetch=scripts.initial,
        refetch_fetch=scripts.late, model_client=scripts, **kwargs,
    )


def _bytes_and_mtime(path):
    return {file: (file.read_bytes(), file.stat().st_mtime_ns) for file in path.rglob("*") if file.is_file()}


def _assert_late_settlement_only(root, before):
    accounting_path = root / "desk/budget.summary.json"
    deadline = monotonic() + 5
    while accounting_path.read_bytes() == before[accounting_path][0] and monotonic() < deadline:
        sleep(0.01)
    after = _bytes_and_mtime(root)
    assert {path: value for path, value in after.items() if path != accounting_path} == {
        path: value for path, value in before.items() if path != accounting_path
    }
    old = json.loads(before[accounting_path][0])
    new = json.loads(after[accounting_path][0])
    assert len(new["settlements"]) == len(old["settlements"]) + 1
    assert new["total"]["pending"] == {"tokens": None, "requests": None, "seconds": None}


@pytest.mark.parametrize("template", (COMMITTEE, EQUITY))
def test_real_templates_deliver_cited_markdown_and_swarm_reads(template, isolated, registry):
    """Run each built-in graph against the shared disk, GET routes, and SSE journal."""
    definition, scripts = _setup(template, isolated)
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.completed
    assert all(task.status is TaskStatus.completed for task in run.tasks)
    assert run.kind == "desk"
    assert scripts.initial_calls == [
        need.data_surface for need in definition.nodes[0].data_requirements
        if need.tool_name is None or registry.get(need.tool_name) is not None
    ]

    run_dir = isolated.run_dir(run.id)
    report = (run_dir / "report.md").read_text()
    assert report == run.final_report
    assert "**Status: complete**" in report
    ledger = FileEvidenceLedger(run_dir / "desk", as_of=AS_OF, node_grants={"report": True})
    projection = ledger.project(ledger.get_snapshot().snapshot_id, node_id="report")
    evidence = {record.evidence_id: str(record.value) for record in projection.records}
    numeric_lines = []
    body, footer = report.split("\n## Evidence\n")
    footnotes = dict(re.findall(r"(?m)^- \[(\d+)] .+ · `([^`]+)`$", footer))
    assert "[evidence:" not in body
    for line in body.splitlines():
        refs = re.findall(r"\[(\d+)]", line)
        numbers = re.findall(r"\d+(?:\.\d+)?", re.sub(r"\[\d+]", "", line))
        if numbers:
            numeric_lines.append(line)
            assert refs and all(number in {evidence[footnotes[ref]] for ref in refs} for number in numbers)
    assert numeric_lines

    if template == COMMITTEE:
        turns = [call for call in scripts.calls if call.side is not None]
        assert {(call.side, call.round_number) for call in turns} == {(side, num) for side in DebateSide for num in (1, 2)}
        assert len({call.projection.projection_hash for call in turns}) == 1
        assert all("get_market_data" not in call.tools for call in turns)
        assert all("quantlib_call" not in call.tools for call in scripts.calls)
        assert all(not set(task.tools) & FORBIDDEN for task in run.tasks)
        saved = json.loads((run_dir / "desk" / "nodes" / "bull_bear_debate.json").read_text())
        assert not saved["debate"]["unresolved"]
        assert len(saved["debate"]["rounds"][1]["rebuttals"]) == 2
    else:
        stock = [call for call in scripts.calls if call.node.node_id == "stock"]
        initial, refetched = [call.projection for call in stock]
        assert refetched.version == initial.version + 1
        assert stock[0].projection.snapshot_id == ledger.get_snapshot(stock[-1].projection.snapshot_id).parent_snapshot_id
        assert len(scripts.late_calls) == 1
        assert "fixture-candidate-sales" in footnotes.values()
        assert all("fixture-candidate-sales" not in call.prompt for call in scripts.calls if call.node.node_id == "macro")

    before = _bytes_and_mtime(run_dir)
    (listed,) = isolated.list_runs()
    assert listed.id == run.id and listed.kind == "desk"
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/swarm/runs").json()[0]["id"] == run.id
        detail = client.get(f"/swarm/runs/{run.id}").json()
        assert detail["preset_name"] == f"builtin/{template}"
        assert detail["final_report"] == report and not detail["report_is_partial"]
        events = client.get(f"/swarm/runs/{run.id}/events").text
        assert "event: run_started" in events and "event: task_started" in events
        assert "event: run_completed" in events and 'event: done\ndata: {"status": "completed"}' in events
    assert _bytes_and_mtime(run_dir) == before


def test_denied_tool_never_reaches_model_or_refetch(isolated, registry):
    """Apply real deny prefixes to initial collect, the role tools, and late dispatch."""
    definition, scripts = _setup(EQUITY, isolated)
    registry.policy = replace(registry.policy, prefixes=("get_financial_statements",))
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.failed and run.report_is_partial
    assert DEFERRED not in scripts.initial_calls
    assert not scripts.late_calls
    (stock,) = [call for call in scripts.calls if call.node.node_id == "stock"]
    assert not {"get_market_data", "get_financial_statements"} & stock.tools
    assert "Need's fetch tool is disabled for this node" in run.final_report
    root = isolated.run_dir(run.id)
    (ticket,) = json.loads((root / "desk" / "refetch.json").read_text())["submissions"]
    assert ticket["ticket"]["status"] == "refused"


@pytest.mark.parametrize(("module", "class_name"), (
    pytest.param(__name__, "get_market_data", id="foreign-module"),
    pytest.param(MarketDataTool.__module__, "other_tool", id="class-name-mismatch"),
))
def test_same_name_tool_requires_builtin_module_and_class_name(module, class_name, isolated, registry):
    """Reject replacements under the market data registry key.

    Args:
        module: Module declared by the replacement tool class.
        class_name: Tool name declared by the replacement tool class.
        isolated: Store fixture that sets a temporary HOME.
        registry: Registry fixture with real built-ins and tool execution disabled.
    """
    definition = load_definition(f"builtin/{EQUITY}")
    node = next(node for node in definition.nodes if node.node_id == "stock")
    card = load_role_card(node.role_ref.role_id)
    mode = next(mode for mode in card.modes if mode.name == node.mode)
    name = "get_market_data"

    original_research = research_tools(node, registry)
    original_model = model_tools(node, card, mode, registry)
    assert name in original_research
    assert name in original_model

    replacement_class = type("ReplacementTool", (UncallableTool,), {"__module__": module, "name": class_name})
    replacement = replacement_class(name)
    registry.register(replacement)
    assert registry.get(name) is replacement
    assert research_tools(node, registry) == original_research - {name}
    assert model_tools(node, card, mode, registry) == original_model - {name}


def test_compute_declaration_and_platform_boundary(isolated, registry):
    """Only a role declaring compute receives the registered quantlib tool."""
    definition = replace(compile_definition({
        "definition_id": "builtin/valuation_probe", "revision": 1,
        "variables": [{"name": "market", "value_type": "string", "required": True}],
        "nodes": [
            {"node_id": "collect", "kind": "collect", "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]},
            {"node_id": "valuation", "kind": "role", "role_ref": {"role_id": "builtin/valuation"}, "mode": "multimodel"},
            {"node_id": "report", "kind": "report", "inputs": [{"name": "comps", "schema": "comparable_multiples/v1"}],
             "outputs": [{"name": "report_md", "schema": "report_md/v1"}]},
        ],
        "edges": [
            {"source": "collect", "target": "valuation"},
            {"source": "valuation", "target": "report"},
            {"source": "collect", "target": "valuation", "binding": {"output_port": "snapshot", "input_port": "snapshot"}},
            {"source": "valuation", "target": "report", "binding": {"output_port": "comparable_multiples", "input_port": "comps"}},
        ],
    }), as_of=AS_OF)
    scripts = Scripts(isolated, frozenset({"valuation", "report"}))
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.completed and "`fixture-peer`" in run.final_report
    valuation, report = scripts.calls
    assert valuation.node.node_id == "valuation" and "quantlib_call" in valuation.tools
    assert "quantlib_call" not in report.tools
    card = load_role_card("builtin/valuation")
    unsafe = tuple(DataRequirement(need_id=name, data_surface=name, tool_name=name) for name in FORBIDDEN)
    node = replace(valuation.node, data_requirements=valuation.node.data_requirements + unsafe)
    attempted = replace(card, data_requirements=card.data_requirements + unsafe)
    assert not model_tools(node, attempted, None, registry) & FORBIDDEN
    registry.policy = replace(registry.policy, prefixes=("quantlib_",))
    assert "quantlib_call" not in model_tools(node, attempted, None, registry)


def test_methods_append_in_real_prompt_with_and_without_mode(isolated, registry):
    """Read a real invocation and check the unselected mode variant."""
    definition, scripts = _setup(EQUITY, isolated)
    assert _run(definition, scripts, registry).status is RunStatus.completed
    request = next(call for call in scripts.calls if call.node.node_id == "macro")
    card = load_role_card("builtin/macro_analysis")
    mode = next(mode for mode in card.modes if mode.name == "market")
    common = card.methods[0]
    specific = mode.methods[0]
    assert request.prompt.index(common) < request.prompt.index(specific)
    assert all(method in request.prompt for method in (*card.methods, *mode.methods))
    assert all(skill in request.prompt for skill in mode.skills)
    assert not re.search(r"\bswarm\b|final\s+layer|upstream\s+worker|task\s+schedul", request.prompt, re.I)
    without_mode = build_prompt(
        replace(request.node, mode=None), card, None,
        variables={spec.name: VARIABLES[spec.name] for spec in definition.variables},
        projection=request.projection, inputs=request.inputs,
    )
    assert all(method in without_mode for method in card.methods)
    assert specific not in without_mode

    instructions = "Preserve the original question and cite the supplied evidence."
    migrated = replace(
        definition, definition_id="user/legacy_equity", migrated_from="legacy_equity.yaml",
        nodes=tuple(
            replace(node, custom_instructions=instructions) if node.node_id == "macro" else node
            for node in definition.nodes
        ),
    )
    node = next(node for node in migrated.nodes if node.node_id == "macro")
    prompt = build_prompt(
        node, card, mode, variables={spec.name: VARIABLES[spec.name] for spec in definition.variables},
        projection=request.projection, inputs=request.inputs,
    )
    section = f"## Migrated step instructions (from legacy_equity.yaml)\n{instructions}"
    assert prompt.index(card.methods[-1]) < prompt.index(section)
    assert prompt.index(mode.methods[-1]) < prompt.index(section) < prompt.index("## Evidence")
    assert prompt.replace(f"\n\n{section}", "", 1) == request.prompt
    assert request.tools == model_tools(node, card, mode, registry) - research_tools(node, registry)


def test_exhaustion_keeps_reserved_report_and_lists_gaps(isolated, registry):
    """Make research unadmittable while allowing the model report submission."""
    definition, scripts = _setup(EQUITY, isolated)
    profile = replace(
        DEFAULT_BUDGET_PROFILE,
        run=Allocation(tokens=15, requests=2, seconds=30),
        report_reserve=Allocation(tokens=10, requests=1, seconds=2),
    )
    run = _run(definition, scripts, registry, profile=profile)
    assert [call.node.kind for call in scripts.calls] == [NodeKind.REPORT]
    assert run.status is RunStatus.failed and run.report_is_partial
    assert run.tasks[-1].status is TaskStatus.completed
    report = (isolated.run_dir(run.id) / "report.md").read_text()
    assert "**Status: incomplete**" in report
    assert "macro: Research budget exhausted" in report
    assert "report: Missing authorized stock.ranked_candidates" in report
    body, footer = report.split("\n## Evidence\n")
    note = re.search(r"(?m)^- (\[\d+]) .+ · `fixture-inflation`$", footer)
    assert note and f"2.7 % {note[1]}" in body
    saved = json.loads((isolated.run_dir(run.id) / "desk" / "nodes" / "report.json").read_text())
    assert saved["result"]["usage"][0]["used"]["tokens"] == 7


@pytest.mark.parametrize("cancel_method", ("indexed", "file"))
def test_cancel_mid_model_preserves_terminal_disk_state(cancel_method, isolated, registry, monkeypatch):
    """Cancel an in-flight node before report and discard its eventual result."""
    definition, scripts = _setup(EQUITY, isolated)
    entered, release, returning = Event(), Event(), Event()
    real_complete = scripts.complete

    def block(request):
        assert request.node.node_id == "macro"
        entered.set()
        assert release.wait(5)
        response = real_complete(request)
        returning.set()
        return response

    monkeypatch.setattr(scripts, "complete", block)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_run, definition, scripts, registry, session_id="desk-e2e")
        try:
            assert entered.wait(5)
            (active,) = isolated.list_runs()
            assert active.status is RunStatus.running and active.tasks[1].status is TaskStatus.in_progress
            cancel = cancel_indexed_run if cancel_method == "indexed" else isolated.request_cancel
            assert cancel(active.id)
            run = future.result(timeout=5)
            assert run.status is RunStatus.cancelled
            assert [task.status for task in run.tasks] == [TaskStatus.completed] + [TaskStatus.cancelled] * 4
            assert not cancel_indexed_run(run.id)
            assert isolated.load_run(run.id) == run
            path = isolated.run_dir(run.id)
            before = _bytes_and_mtime(path)
            assert not (path / "report.md").exists()
            assert isolated.read_events(run.id)[-1].data["status"] == "cancelled"
        finally:
            release.set()
        assert returning.wait(5)
        _assert_late_settlement_only(path, before)


@pytest.mark.parametrize("cancel_first", [True, False], ids=["cancel-first", "commit-first"])
def test_terminal_report_matches_store_verdict_after_cross_process_cancel(
    isolated, registry, monkeypatch, cancel_first,
):
    """Race an independent process against the terminal update and verify each public copy."""
    definition, scripts = _setup(EQUITY, isolated)
    update = isolated.update_run

    def request_cancel(run_id):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys; from pathlib import Path; from src.swarm.store import SwarmStore; "
             "print(SwarmStore(Path(sys.argv[1])).request_cancel(sys.argv[2]))",
             str(isolated.base_dir), run_id],
            capture_output=True, text=True, timeout=10,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(cancel_first)

    def competing_update(run, *, finalize=None):
        if finalize is None:
            return update(run)
        assert run.status is RunStatus.completed
        assert not (isolated.run_dir(run.id) / "report.md").exists()
        if cancel_first:
            request_cancel(run.id)
        update(run, finalize=finalize)
        if not cancel_first:
            request_cancel(run.id)

    monkeypatch.setattr(isolated, "update_run", competing_update)
    run = _run(definition, scripts, registry)
    expected = RunStatus.cancelled if cancel_first else RunStatus.completed
    assert run.status is expected and run.report_is_partial is cancel_first
    assert isolated.load_run(run.id) == run
    root = isolated.run_dir(run.id)
    markdown = (root / "report.md").read_text()
    assert markdown == run.final_report == run.tasks[-1].summary
    assert markdown.splitlines()[2] == (
        "**Status: incomplete**" if cancel_first else "**Status: complete**"
    )
    report_node = json.loads((root / "desk/nodes/report.json").read_text())
    assert CitedText.from_payload(report_node["outputs"]["report_md"], stored=True).text == markdown
    assert report_node["result"]["artifacts"][0]["content_hash"] == sha256(markdown.encode()).hexdigest()
    events = [event for event in isolated.read_events(run.id) if event.type == "run_completed"]
    assert len(events) == 1
    assert events[0].data["status"] == expected.value
    assert events[0].data["report_is_partial"] is cancel_first
    assert events[0].data["final_report"] == markdown


def test_committed_report_reads_ignore_mutable_copies(isolated, registry, monkeypatch):
    import mcp_server
    from cli.commands import swarm_runtime

    definition, scripts = _setup(EQUITY, isolated)
    run = _run(definition, scripts, registry)
    root = isolated.run_dir(run.id)
    node_path = root / "desk/nodes/report.json"
    node = json.loads(node_path.read_text(encoding="utf-8"))
    snapshot_id = node["result"]["artifacts"][0]["snapshot_id"]
    # Replace only node metadata while keeping exactly the same Markdown.
    node["result"]["artifacts"][0]["snapshot_id"] = "other-snapshot"
    node_path.write_text(json.dumps(node), encoding="utf-8")
    (root / "report.md").write_text("Uncommitted report copy", encoding="utf-8")

    # Late usage writes must retain the version selected by the first terminal commit.
    isolated.update_run(run.model_copy(update={"total_input_tokens": run.total_input_tokens + 1}))
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        assert client.get(f"/api/desk/runs/{run.id}/report").text == run.final_report
        evidence = client.get(f"/api/desk/runs/{run.id}/evidence")
        assert evidence.status_code == 200
        assert evidence.json()["snapshot"]["snapshot_id"] == snapshot_id
        # Corrupt the selected version while leaving the compatibility copy available.
        version = next(path for path in run.tasks[-1].artifacts if path.startswith("desk/report-versions/"))
        (root / version).write_text(json.dumps(node), encoding="utf-8")
        assert client.get(f"/api/desk/runs/{run.id}/evidence").status_code == 404

    payload = json.loads(mcp_server.get_run_result(run.id))
    assert payload["ready"]
    assert payload["final_report"] == payload["tasks"][-1]["summary"] == run.final_report
    output = StringIO()
    monkeypatch.setattr(swarm_runtime.common, "SWARM_DIR", isolated.base_dir)
    monkeypatch.setattr(swarm_runtime.common, "console", Console(file=output, width=120))
    swarm_runtime.cmd_swarm_show(run.id)
    assert "Final Report:" in output.getvalue()
    assert "Status: complete" in output.getvalue()
    assert "Uncommitted report copy" not in output.getvalue()


@pytest.mark.parametrize("persistent", [False, True], ids=["retry-succeeds", "persistent"])
def test_failed_terminal_replace_does_not_publish_a_report(isolated, registry, monkeypatch, persistent):
    import mcp_server
    from cli.commands import swarm_runtime

    definition, scripts = _setup(EQUITY, isolated)
    replace_file = store_mod._replace_with_retry
    attempted = []
    output = StringIO()
    monkeypatch.setattr(swarm_runtime.common, "SWARM_DIR", isolated.base_dir)
    monkeypatch.setattr(swarm_runtime.common, "console", Console(file=output, width=120))

    def fail_terminal_replace(source, target):
        if target.name != "run.json" or json.loads(source.read_text())["final_report"] is None:
            return replace_file(source, target)
        attempted.append(target)
        run_id = target.parent.name
        assert (target.parent / "report.md").is_file()
        assert (target.parent / "desk/nodes/report.json").is_file()
        assert isolated.load_run(run_id).status is RunStatus.running
        with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
            assert client.get(f"/api/desk/runs/{run_id}/report").status_code == 404
            assert client.get(f"/api/desk/runs/{run_id}/evidence").status_code == 404
            assert client.get(f"/swarm/runs/{run_id}").json()["final_report"] is None
        payload = json.loads(mcp_server.get_run_result(run_id))
        assert payload["ready"] is False
        assert payload["final_report"] is None
        assert payload["tasks"][-1]["summary"] is None
        swarm_runtime.cmd_swarm_show(run_id)
        assert "Final Report:" not in output.getvalue()
        assert "Status: complete" not in output.getvalue()
        if not persistent and len(attempted) == 2:
            return replace_file(source, target)
        raise OSError("terminal replacement refused")

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_replace_with_retry", fail_terminal_replace)
        if persistent:
            with pytest.raises(OSError, match="terminal replacement refused"):
                _run(definition, scripts, registry)
        else:
            recovered = _run(definition, scripts, registry)
    assert len(attempted) == 2
    (record,) = isolated.list_runs()
    if persistent:
        assert record.status is RunStatus.running and record.final_report is None
    else:
        assert record == recovered and record.status is RunStatus.failed
        assert record.report_is_partial and "**Status: incomplete**" in record.final_report
        node = isolated.read_desk_report_node(record, "report")
        assert CitedText.from_payload(node["outputs"]["report_md"], stored=True).text == record.final_report


def test_recover_after_report_writer_exits_before_terminal_replace(isolated, monkeypatch):
    child = subprocess.run(
        [sys.executable, "-c", """
import json
import os
import sys
from pathlib import Path
import pytest
from tests.desk import test_e2e as fixture

store = fixture.SwarmStore(Path(sys.argv[1]))
replace_file = fixture.store_mod._replace_with_retry

def exit_before_replace(source, target):
    if target.name == "run.json" and json.loads(source.read_text())["final_report"] is not None:
        os._exit(23)
    replace_file(source, target)

with pytest.MonkeyPatch.context() as patch:
    patch.setattr(fixture.store_mod, "_replace_with_retry", exit_before_replace)
    definition, scripts = fixture._setup(fixture.EQUITY, store)
    fixture._run(definition, scripts, fixture._offline_registry(patch))
""", str(isolated.base_dir)],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
    )
    assert child.returncode == 23, child.stderr
    (stale,) = isolated.list_runs()
    path = isolated.run_dir(stale.id)
    assert stale.status is RunStatus.running and stale.final_report is None
    assert (path / "report.md").is_file()
    assert (path / "desk/nodes/report.json").is_file()

    restarted = SwarmStore(isolated.base_dir)
    monkeypatch.setattr(restarted, "compute_stale_threshold", lambda _run: 0)
    assert restarted.reap_stale_running_runs() == [stale.id]
    recovered = restarted.load_run(stale.id)
    assert recovered.status is RunStatus.failed and recovered.report_is_partial
    assert recovered.final_report is None
    assert recovered.tasks[-1].summary is None
    assert restarted.read_desk_report_node(recovered, "report") is None
    assert restarted.reap_stale_running_runs() == []
    with TestClient(api_server.app, client=("127.0.0.1", 50000)) as client:
        assert client.get(f"/api/desk/runs/{stale.id}/report").status_code == 404
        assert client.get(f"/api/desk/runs/{stale.id}/evidence").status_code == 404
    assert restarted.read_events(stale.id)[-1].type == "run_reaped"


def test_disk_handoff_rejects_changed_output(isolated, registry, monkeypatch):
    """Verify downstream reads validate the content hash of published outputs."""
    definition, scripts = _setup(EQUITY, isolated)
    append = isolated.append_event

    def tamper(run_id, event):
        append(run_id, event)
        if event.type == "task_completed" and event.task_id == "macro":
            path = isolated.run_dir(run_id) / "desk" / "nodes" / "macro.json"
            saved = json.loads(path.read_text())
            saved["outputs"]["market_transmission"]["segments"][0]["text"] = "Invalid replacement"
            path.write_text(json.dumps(saved))

    monkeypatch.setattr(isolated, "append_event", tamper)
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.failed and run.report_is_partial
    assert [call.node.node_id for call in scripts.calls] == ["macro", "report"]
    assert "**Status: incomplete**" in run.final_report
    assert "Invalid artifact macro.market_transmission" in run.final_report
    assert "Invalid replacement" not in run.final_report


def test_bound_opening_grants_only_cited_evidence_after_seal(isolated, registry):
    """Carry a private cited price through review to chair without sharing its neighbor."""
    definition, scripts = _setup(COMMITTEE, isolated)
    original = scripts.initial

    def initial(need, variables, as_of, tools):
        if need.data_surface != "security.price_history":
            return original(need, variables, as_of, tools)
        readers = frozenset({"bull_bear_debate"})
        return (
            *_records(FIXTURE["initial"][need.data_surface], readers),
            *_records(("uncited-private", "DEMO", "extra observation", 23, None), readers),
        )

    scripts.initial = initial
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.completed, run.final_report
    debate_id, review_id, chair_id = "bull_bear_debate", "independent_review", "chair_decision"
    first_opening = next(call for call in scripts.calls if call.side is not None and call.round_number == 1)
    review = next(call for call in scripts.calls if call.node.node_id == review_id)
    chair = next(call for call in scripts.calls if call.node.node_id == chair_id)
    desk = isolated.run_dir(run.id) / "desk"
    ledger = FileEvidenceLedger(desk, as_of=AS_OF, node_grants=dict.fromkeys((debate_id, review_id, chair_id), True))
    assert {"fixture-close", "uncited-private"} <= {row.evidence_id for row in first_opening.projection.records}
    assert not {"fixture-close", "uncited-private"} & {
        row.evidence_id for row in ledger.project(first_opening.projection.snapshot_id, node_id=review_id).records
    }
    for call in (review, chair):
        records = {record.evidence_id: record for record in call.projection.records}
        assert "fixture-close" in records
        assert "uncited-private" not in records
        assert records["fixture-close"].visibility == {debate_id}
    grants = [
        entry["citations"] for entry in json.loads((desk / "ledger.json").read_text())["snapshots"]
        if "citations" in entry
    ]
    assert any(
        grant["source"] == f"cited_by:{debate_id}.blind_openings" and grant["node_id"] == review_id
        and grant["evidence_ids"] == ["fixture-close"]
        for grant in grants
    )
    assert any(
        grant["source"] == f"cited_by:{review_id}.review_verdict" and grant["node_id"] == chair_id
        and grant["evidence_ids"] == ["fixture-close"]
        for grant in grants
    )


def test_cancel_pending_refetch_does_not_publish_late_evidence(isolated, registry, monkeypatch):
    """Seal the refetch ticket before a cancelled run becomes terminal."""
    from src.desk.refetch import RefetchController

    definition, scripts = _setup(EQUITY, isolated)
    entered, release, finished = Event(), Event(), Event()
    fetch = scripts.late
    complete = RefetchController._complete

    def hold(request, tools):
        entered.set()
        assert release.wait(5)
        return fetch(request, tools)

    def observe(controller, *args, **kwargs):
        try:
            complete(controller, *args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(scripts, "late", hold)
    monkeypatch.setattr(RefetchController, "_complete", observe)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_run, definition, scripts, registry)
        try:
            assert entered.wait(5)
            (active,) = isolated.list_runs()
            root = isolated.run_dir(active.id)
            ledger = FileEvidenceLedger(root / "desk", as_of=AS_OF, node_grants={"stock": True})
            pinned = ledger.get_snapshot()
            assert isolated.request_cancel(active.id)
            run = future.result(timeout=5)
            assert run.status is RunStatus.cancelled
            before = _bytes_and_mtime(root)
            assert not (root / "report.md").exists()
            assert ledger.get_snapshot() == pinned
            (ticket,) = json.loads((root / "desk" / "refetch.json").read_text())["submissions"]
            assert ticket["ticket"]["status"] == "failed"
            assert ticket["ticket"]["reason"] == "Refetch stopped"
            assert ticket["ticket"]["snapshot_id"] is None
        finally:
            release.set()
        assert finished.wait(5)
        _assert_late_settlement_only(root, before)


def test_refetch_tool_revoked_after_dispatch_does_not_reach_report(isolated, registry, monkeypatch):
    """Discard a fetched batch if its registered tool was revoked while in flight."""
    definition, scripts = _setup(EQUITY, isolated)
    fetch = scripts.late

    def revoke(request, tools):
        records = fetch(request, tools)
        registry.policy = replace(registry.policy, prefixes=("get_financial_statements",))
        return records

    monkeypatch.setattr(scripts, "late", revoke)
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.failed and run.report_is_partial
    assert "Refetch tool domain was revoked" in run.final_report
    assert "fixture-candidate-sales" not in run.final_report
    root = isolated.run_dir(run.id)
    ledger = FileEvidenceLedger(root / "desk", as_of=AS_OF, node_grants={"report": True})
    assert "fixture-candidate-sales" not in ledger.get_snapshot().evidence_ids


@pytest.mark.parametrize("channel", ["direct", "opening", "rebuttal", "report"])
@pytest.mark.parametrize("role", ["proposed", "judgment"])
@pytest.mark.parametrize("scenario", ["undeclared", "declared", "backtest"])
def test_number_evidence_is_checked_on_every_output_path(isolated, registry, channel, role, scenario):
    """Switching the declared role cannot bypass numeric or receipt checks."""
    definition, scripts = _setup(COMMITTEE, isolated)
    complete = scripts.complete
    text = "CAGR was 999%." if scenario == "backtest" else "Peer revenue was $900M."
    proposals = () if scenario == "undeclared" else (
        {"value": 999 if scenario == "backtest" else 900_000_000, "kind": "target"},
    )
    evidence_ids = ("fixture-close",)

    def respond(request):
        if channel == "opening" and request.round_number == 1:
            base = complete(request)
            claim, = base.speech.claims
            return _response(speech=DebateSpeech(claims=(replace(
                claim, text=f"{claim.text.split(':', 1)[0]}: {text}",
                role=role, proposed_values=proposals,
            ),)))
        if channel == "rebuttal" and request.round_number == 2:
            reply, = complete(request).speech.rebuttals
            return _response(speech=DebateSpeech(rebuttals=(replace(
                reply, text=text, role=role, proposed_values=proposals,
            ),)))
        if (channel, request.node.node_id) in {("direct", "independent_review"), ("report", "report")}:
            port = request.node.outputs[0].name
            segment = CitedText.from_payload({
                "text": text, "evidence_ids": list(evidence_ids), "role": role, "proposed_values": list(proposals),
            })
            result = complete(request)
            return replace(result, outputs={**result.outputs, port: segment})
        return complete(request)

    scripts.complete = respond
    run = _run(definition, scripts, registry)
    if scenario == "backtest":
        assert run.status is RunStatus.failed
        assert text not in run.final_report
        if channel in {"opening", "rebuttal"}:
            debate = next(task for task in run.tasks if task.id == "bull_bear_debate")
            assert "Backtest numbers must match cited, executed computation metrics" in debate.error
    elif channel == "opening":
        assert run.status is RunStatus.completed
        debate = json.loads((isolated.run_dir(run.id) / "desk/nodes/bull_bear_debate.json").read_text())
        segments = debate["outputs"]["blind_openings"]["segments"]
        marked = [segment for segment in segments if text in segment["text"]]
        assert len(marked) == 2
        assert all(segment["unverified"] is True for segment in marked)
    else:
        assert run.status is RunStatus.completed
        label = "Proposal" if role == "proposed" else "Judgment"
        assert text + _verification_marker("Unverified") + f" **{label}**" in run.final_report


@pytest.mark.parametrize(("offset", "total", "complete", "label"), [
    (0, 9, False, "本页 2 条"),
    (7, 9, True, "本页 2 条"),
    (0, 2, True, "共 2 条"),
])
def test_count_rendering_reads_page_scope(offset, total, complete, label):
    """Only an unbroken selection on one complete page can be called a total."""
    page = {"offset": offset, "total": total, "returned": 2,
            "next_offset": None if complete else offset + 2, "complete": complete}
    value = {"data": {"filings": [{}, {}]}, "paging": page}
    records = _records(("page", "DEMO", "value", value, None), frozenset({"report"}))
    projection = EvidenceProjection(snapshot_id="", version=0, as_of=AS_OF, projection_hash="", records=records)
    segment = CitedText.from_payload({
        "text": "2", "role": "count", "list_path": ["data", "filings"], "evidence_ids": ["page"],
    })
    citations = _ReportCitations(projection, _report_labels("zh-CN"))
    assert citations.render(_checked(segment, projection)) == f"{label}（data.filings）。 [1]"
