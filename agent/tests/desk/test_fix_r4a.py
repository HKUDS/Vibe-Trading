"""Offline coverage for the Desk R4 evidence and report contracts."""

from dataclasses import replace
from datetime import timedelta

import pytest

from evals.desk_ab.live import _desk_exclusions
from evals.desk_ab.snapshot import PACK_ACQUISITION, load_plan
from src.desk.contracts import EvidenceProjection
from src.desk.frozen import FrozenExclusion
from src.desk.model_client import FrozenReplayTools
from src.desk.nodes import CitedSegment, CitedText
from src.desk.runner import _ReportCitations, _checked, _report_labels
from src.swarm.models import RunStatus

from .test_e2e import AS_OF, COMMITTEE, _records, _response, _run, _setup
from .test_e2e import isolated as isolated
from .test_e2e import registry as registry


def _projection(*rows):
    return EvidenceProjection(
        snapshot_id="fixture", version=1, as_of=AS_OF, projection_hash="",
        records=tuple(record for row in rows for record in _records(row, {"report"})),
    )


@pytest.mark.parametrize(("ref", "verified"), [
    ('ref: ledger::["DEMO.US"][0].revenue', True),
    ('ref: ledger::["DEMO.US"][1].revenue', False),
    ('ref: ledger::["DEMO.US"].revenue', False),
    ('ref: ledger::["PEER.US"][0].revenue', False),
    ('ref: ledger::revenue', False),
    ('ref: other::["DEMO.US"][0].revenue', False),
    ("", False),
])
def test_numeric_field_ref_never_borrows_an_equal_value(ref, verified):
    """Bind a measurement to an exact symbol, row and field."""
    bars = {"DEMO.US": [{"revenue": 900_000_000, "close": 12}, {"revenue": 47, "close": 900_000_000}],
            "PEER.US": [{"revenue": 900_000_000}]}
    projection = _projection(("ledger", "DEMO.US", "series", bars, "USD"))
    text = "DEMO.US recorded revenue of $900M."
    checked = _checked(CitedText(text=f"{text}\n{ref}", evidence_ids=("ledger",)), projection)
    assert checked.segments[0].unverified is not verified
    report = _ReportCitations(projection, _report_labels("en")).render(checked)
    assert report.startswith(text)
    assert ("**Unverified**" in report) is not verified
    if verified:
        assert report == f"{text} [1]"


@pytest.mark.parametrize(("kind", "value", "has_quote", "shown"), [
    ("position", 0, False, "0% NAV"),
    ("position", 100, False, "100% NAV"),
    ("position", 100.01, False, None),
    ("position", -0.01, False, None),
    ("probability", 0.8, False, "0.8"),
    ("probability", 100, False, "100%"),
    ("probability", 100.01, False, None),
    ("probability", -1, False, None),
    ("score", 0, False, "0/10"),
    ("score", 10, False, "10/10"),
    ("score", 10.01, False, None),
    ("score", -1, False, None),
    ("target", 45, True, "DEMO.US · 45 USD"),
    ("target", 45, False, None),
    ("target", 0, True, None),
    ("stop", 15, True, "DEMO.US · 15 USD"),
    ("stop", -15, True, None),
])
def test_proposed_values_are_validated_before_separate_rendering(kind, value, has_quote, shown):
    """Produce decision values in their kind-specific units and reject invalid declarations."""
    projection = _projection(("price", "DEMO.US", "close", 42, None))
    if has_quote:
        projection = replace(projection, records=(replace(projection.records[0], currency="USD"),))
    checked = _checked(CitedText(segments=(CitedSegment(
        text="Keep the decision conditional.", role="proposed", evidence_ids=("price",),
        proposed_values=({"kind": kind, "value": value},),
    ),)), projection)
    citations = _ReportCitations(projection, _report_labels("en"))
    body = citations.render(checked)
    assert bool(checked.segments[0].proposed_values) is (shown is not None)
    assert ("**Unverified**" in body) is (shown is None)
    assert str(value) not in body
    assert citations.suggested_values() == (f"## Suggested values\n\n- {kind} — {shown}" if shown else "")


@pytest.mark.parametrize("role", ["observed", "judgment", "proposed"])
def test_proposal_declaration_never_verifies_historical_prose(role):
    """Retain an independently valid decision field while flagging unsupported body text."""
    projection = _projection()
    source = CitedText(segments=(CitedSegment(
        text="Recorded revenue was 73%.", role=role,
        proposed_values=() if role == "observed" else ({"value": 73, "kind": "probability"},),
    ),))
    checked = _checked(source, projection)
    assert checked.segments[0].unverified
    citations = _ReportCitations(projection, _report_labels("en"))
    assert citations.render(checked).startswith("Recorded revenue was 73%.\n\n<!-- desk-verification -->")
    assert citations.suggested_values().endswith("- probability — 73%") is (role != "observed")


def test_frozen_exclusions_are_bound_to_an_exact_need_and_cutoff():
    """Reject a mismatched cutoff, duplicate needs and unsigned legacy tool declarations."""
    item = FrozenExclusion(need_id="security.price_history", cutoff=AS_OF, reason="No archive")
    assert FrozenReplayTools(as_of=AS_OF, handlers={}, exclusions=(item,)).exclusions == (item,)
    with pytest.raises(ValueError, match="exact pack cutoff"):
        FrozenReplayTools(as_of=AS_OF, handlers={}, exclusions=(replace(item, cutoff=AS_OF - timedelta(days=1)),))
    with pytest.raises(ValueError, match="duplicate needs"):
        FrozenReplayTools(as_of=AS_OF, handlers={}, exclusions=(item, item))
    with pytest.raises(ValueError, match="exact pack cutoff"):
        FrozenReplayTools(as_of=AS_OF, handlers={}, exclusions={"get_market_data": "No archive"})


def test_ab_exclusions_use_panel_sidecar_and_registered_cutoffs():
    """Load only configured needs at registered cutoffs, independent of snapshot metadata."""
    cases, _ = load_plan()
    evidence = {"acquisition": PACK_ACQUISITION,
                "coverage": {"excluded": [{"tool": "get_market_data", "reason": "Forged exclusion"}]}}
    needs = {case["preset"]: {item.need_id for item in _desk_exclusions(case, evidence)} for case in cases}
    assert needs == {
        "equity_research_team": {
            "stock.candidate_statements", "security.valuation", "security.identity",
            "market.macro_releases", "sector.classification", "sector.fundamentals",
            "stock.sector_constituents", "sector.benchmark_history",
        },
        "investment_committee": {"issuer.statements", "security.valuation", "issuer.events"},
        "crypto_research_lab": {
            "crypto.funding_oi", "crypto.network_identity", "crypto.network_metrics",
            "crypto.exchange_whale_flows", "crypto.stablecoin_supply", "defi.protocol_universe",
            "defi.tvl_dex_lending", "defi.protocol_revenue", "token.supply_unlocks",
            "crypto.derivatives_basis", "crypto.liquidations",
        },
    }
    for case in cases:
        assert not _desk_exclusions({**case, "cutoff": "2026-10-15T00:00:00Z"}, evidence)
        assert not _desk_exclusions(case, {})


HTML_AND_FENCES = (
    ("comment", "<!--", "&lt;!--"),
    ("html", "<script>", "&lt;script>"),
    ("fence", "```python\n~~~\n<!--", "\\```python\n\\~~~\n&lt;!--"),
    ("closed", "```text\n<!--\n```", "```text\n<!--\n```"),
    ("reference", "[1]: https://example.invalid/borrowed", "\\[1]: https://example.invalid/borrowed"),
)


def _report_fixture(model_block):
    projection = _projection(("price", "DEMO.US", "close", 42, "USD"))
    source = CitedText.from_payload({"segments": [
        {"text": f"Recorded revenue was $900M.\n\n{model_block}", "evidence_ids": ["price"]},
        {"text": "The close was $42.\nref: price::close", "evidence_ids": ["price"]},
    ]})
    citations = _ReportCitations(projection, _report_labels("en"))
    return citations.render(_checked(source, projection)) + "\n\n" + citations.footer()


@pytest.mark.parametrize(("_name", "model_block", "shown"), HTML_AND_FENCES)
def test_report_verification_and_footer_survive_model_blocks(_name, model_block, shown):
    """Keep a trusted verification marker and citations beyond each untrusted segment."""
    report = _report_fixture(model_block)
    assert report == (
        f"Recorded revenue was $900M.\n\n{shown}\n\n<!-- desk-verification -->\n\n**Unverified** [1]\n\n"
        "The close was $42. [1]\n\n<!-- desk-evidence -->\n\n## Evidence\n\n"
        "- [1] frozen-e2e-fixture · DEMO.US · 2026-12-10T00:00:00+00:00 · `price`"
    )


def test_terminal_report_commits_the_safe_model_markdown(isolated, registry):
    """Confirm the terminal report preserves a finding and the program's verification block."""
    definition, scripts = _setup(COMMITTEE, isolated)
    complete = scripts.complete

    def respond(request):
        if request.node.node_id != "report":
            return complete(request)
        return _response({"report_md": CitedText(text="Revenue was $900M.\n\n<!--",
                                                evidence_ids=("fixture-close",))})

    scripts.complete = respond
    run = _run(definition, scripts, registry)
    assert run.status is RunStatus.completed
    markdown = (isolated.run_dir(run.id) / "report.md").read_text()
    assert markdown == run.final_report
    assert "Revenue was $900M.\n\n&lt;!--\n\n<!-- desk-verification -->\n\n**Unverified** [1]" in markdown
    assert "## Evidence\n\n- [1]" in markdown and "`fixture-close`" in markdown
