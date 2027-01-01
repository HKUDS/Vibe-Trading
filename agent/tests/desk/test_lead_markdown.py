"""Verify final Markdown measurement rules and evidence annotations."""

from datetime import datetime, timezone

import pytest

from backtest.metric_keys import METRIC_KEY_CONDITIONS
from src.desk.contracts import ArtifactRef, EvidenceKind, EvidenceRecord
from src.desk.markdown import render_markdown, verify_markdown

_WHEN = datetime(2026, 10, 6, tzinfo=timezone.utc)
_LABELS = {"unverified": "Unverified", "backtest_not_executed": "Backtest not executed"}


def _row(key, value, **kwargs):
    defaults = {
        "evidence_id": key, "kind": EvidenceKind.OBSERVATION, "subject": "NVDA.US",
        "source": "get_market_data", "locator": "tool:get_market_data", "value": value,
        "retrieved_at": _WHEN, "content_hash": "", "currency": "USD", "visibility": {"lead"},
    }
    return EvidenceRecord(**(defaults | kwargs))


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Close was USD 42 [E1].", "E1:close"),
        ("Close was USD 42 [E1] [E2].", "E1:close"),
        ("Close was USD 42 {E1:close} [E2].", "E1:close"),
        ("Close was USD 42 {E1:high} [E2].", None),
        ("Close was USD 42 [E9].", None),
        ("Close was USD 42 [E3].", None),
        ("Close was USD 44 [E1].", None),
        ("Close was USD 42.\n\nAnother paragraph cites [E1].", None),
        ("AAPL.US close was USD 42 [E1].", None),
        ("NVDA.US close was HKD 42 [E1].", None),
    ],
)
def test_any_eligible_cited_value_can_verify(text, expected):
    evidence = {
        "E1": _row("E1", {"close": 42, "high": 45}),
        "E2": _row("E2", {"close": 42}),
        "E3": _row("E3", {"close": 42}, kind=EvidenceKind.ANALYSIS),
    }
    result = verify_markdown(text, evidence)
    assert result.paragraphs[0].figures[0].reference == expected
    assert (" = E1 field close" in render_markdown(result, labels=_LABELS, chinese=False)) == (expected is not None)


@pytest.mark.parametrize("paths, expected", [({}, 2), ({"E1": {("close",)}}, 1), ({"E1": {()}}, 0)])
def test_catalog_and_other_unread_fields_cannot_verify_numeric_claims(paths, expected):
    record = _row("E1", {"close": 42, "high": 45})
    text = "Close was USD 42 {E1:close}.\n\nHigh was USD 45 {E1:high}."
    checked = verify_markdown(text, {"E1": record}, presented=paths)
    assert sum(not figure.reference for paragraph in checked.paragraphs for figure in paragraph.figures) == expected


@pytest.mark.parametrize("line", [
    "The response lists 2 entries [E1].",
    "The response lists 3 entries [E1].",
    "The response lists 2 entries in total [E1].",
    "The response lists 2 {E1:data} entries.",
])
def test_prose_count_is_structural(line):
    record = _row("E1", {"data": [{"issuer": "Alpha"}, {"issuer": "Beta"}]})
    checked = verify_markdown(line, {"E1": record})
    assert checked.unverified_count == 0
    if "{E1:data}" in line:
        assert checked.paragraphs[0].figures[0].reference == "E1:len(data)"
        assert verify_markdown(line.replace("2", "3"), {"E1": record}).unverified_count == 1
    else:
        assert not checked.paragraphs[0].figures


@pytest.mark.parametrize("receipt", [False, True])
def test_backtest_value_is_removed_unless_its_exact_field_has_a_receipt(receipt):
    binding = ArtifactRef(
        node_id="review", port="execution_receipt", schema="compute_receipt/v1", revision=1,
        locator="receipt.json", content_hash="sealed", snapshot_id="snapshot",
    ) if receipt else None
    record = _row(
        "E1", {"annual_return": 0.15}, source="backtest",
        kind=EvidenceKind.COMPUTATION, execution_receipt=binding,
    )
    result = verify_markdown("Backtest annual return was 15% {E1:annual_return}.", {"E1": record})
    assert result.paragraphs[0].figures[0].removed is not receipt
    rendered = render_markdown(result, labels=_LABELS, chinese=False)
    assert ("15%" in rendered) is receipt
    assert ("Backtest not executed" in rendered) is not receipt


def test_declared_proposal_text_is_preserved_and_html_escaped():
    answer = (
        "## Findings\n\n<div>external</div>\n\n```md\nThe unclosed fence.\n\n"
        "## Vote\n- position: 7 % NAV\n- target: 68 USD\n- stop: 66 USD\n- score: 4"
    )
    evidence = {"E1": _row("E1", {"close": 42})}
    result = verify_markdown(answer, evidence, decision_sections=("Vote",))
    assert result.unverified_count == 0
    assert result.proposed_count == 4
    render = render_markdown(result, labels=_LABELS, chinese=True)
    assert "<div>" not in render
    assert "&lt;div>" in render
    assert "\\```md" in render
    assert "position: 7 % NAV" in render
    assert "建议值 — 66 USD" in render

    opposite = verify_markdown(answer.replace("## Vote", "## Suggested values"), evidence, decision_sections=("Vote",))
    assert opposite.proposed_count == 0
    assert opposite.unverified_count >= 3

def test_verifier_flags_explicit_evidence_gaps():
    assert verify_markdown("## Evidence gaps\n\nThe filing was unavailable.", {}).has_gaps
    assert not verify_markdown("## Evidence gaps\n\n- None.", {}).has_gaps


def test_receipted_but_mismatched_backtest_figure_is_removed():
    binding = ArtifactRef(
        node_id="review", port="execution_receipt", schema="compute_receipt/v1", revision=1,
        locator="receipt.json", content_hash="sealed", snapshot_id="snapshot",
    )
    record = _row(
        "E1", {"annual_return": 0.15}, source="backtest",
        kind=EvidenceKind.COMPUTATION, execution_receipt=binding,
    )
    result = verify_markdown("Backtest annual return was 25% {E1:annual_return}.", {"E1": record})
    assert result.unverified_count == 1
    rendered = render_markdown(result, labels=_LABELS, chinese=False)
    assert "25%" not in rendered
    assert "Backtest not executed" in rendered


def test_structural_integers_do_not_mask_table_cells_or_expensive_quotes():
    evidence = {
        "E4": _row("E4", {"AAPL.US": [{"close": "256.48"}]}, subject="AAPL.US"),
        "E5": _row("E5", {"600519.SH": [{"close": 1442}]}, subject="600519.SH", currency="CNY"),
    }
    report = (
        "The 2026-10-06 10-K returned 53 rows in 2026. Form 8-K describes symbol 600519.SH.\n\n"
        "| Item | Value |\n| --- | --- |\n| Close | 256.48 {E4:AAPL.US[0].close} |\n"
        "| Fictional figures | 42 [E4] |\n\n"
        "600519.SH closed at 1442 [E5].\n\n"
        "600519.SH closed at 1443 [E5]."
    )
    result = verify_markdown(report, evidence)
    assert result.unverified_count == 2
    assert not result.paragraphs[0].figures
    assert "256.48 [E4]" in result.paragraphs[1].text
    assert result.paragraphs[-2].figures[0].reference == 'E5:["600519.SH"][0].close'
    assert result.paragraphs[-1].figures[0].reference is None


def test_backtest_table_carries_field_across_blocks_and_requires_a_unique_matching_receipt():
    def computation(evidence_id, **values):
        return _row(
            evidence_id, values, kind=EvidenceKind.COMPUTATION, source="backtest",
            execution_receipt=ArtifactRef(
                node_id="review", port="execution_receipt", schema="compute_receipt/v1", revision=1,
                locator=f"{evidence_id}.json", content_hash=evidence_id, snapshot_id="snapshot",
            ),
        )

    evidence = {
        "E1": computation("E1", annual_return=0.15, max_drawdown=0.25),
        "E2": computation("E2", annual_return=0.15, max_drawdown=0.25),
    }
    report = (
        "## Backtest\n\n| Strategy | Annual return | Maximum drawdown |\n| --- | --- | --- |\n\n"
        "| First | 15% {E1:annual_return} | 15% {E1:annual_return} |\n\n"
        "| Second | 15% [E1,E2] | 25% {E2:max_drawdown} |"
    )
    result = verify_markdown(report, evidence)
    assert [item.reference for block in result.paragraphs for item in block.figures] == [
        "E1:annual_return", None, None, "E2:max_drawdown",
    ]
    assert [item.removed for block in result.paragraphs for item in block.figures] == [False, True, True, False]


def test_dated_field_marker_and_curly_citation_still_require_original_data():
    evidence = {"E1": _row("E1", {"AAPL.US": [
        {"trade_date": "2026-10-05", "close": "256.48"},
        {"trade_date": "2026-10-06", "close": "257.06"},
    ]}, subject="AAPL.US")}
    report = (
        "Close was 257.06 USD on 2026-10-06 {E1:AAPL.US[1].close}.\n\n"
        "Close was 256.48 USD {E1}.\n\n"
        "Close was 257.06 USD on 2026-10-05 {E1:AAPL.US[1].close}.\n\n"
        "Close was 257.06 USD {E2}."
    )
    result = verify_markdown(report, evidence)
    assert [block.figures[0].reference for block in result.paragraphs] == [
        'E1:["AAPL.US"][1].close', 'E1:["AAPL.US"][0].close', None, None,
    ]
    assert result.paragraphs[0].text.endswith("[E1].")
    assert result.paragraphs[1].text.endswith("[E1].")
    assert not result.paragraphs[2].text.endswith("[E1].")
    assert result.paragraphs[3].unavailable_citations == ("E2",)


def test_backtest_denial_in_a_following_sentence_does_not_remove_unrelated_figures():
    report = "Risk could rise by 2.5%. No backtest was executed.\n\nBacktest annual return was 15%."
    result = verify_markdown(report, {})
    assert [(figure.display, figure.removed) for block in result.paragraphs for figure in block.figures] == [
        ("2.5%", False), ("15%", True),
    ]


def test_statement_field_units_check_original_currency_and_scale():
    evidence = {"E12": _row(
        "E12", {"data": {"MSFT.US": {"periods": [{"revenue": 331_839_000_000, "_units": {"revenue": "USD"}}]}}},
        source="get_financial_statements", currency=None,
    )}
    passed = verify_markdown("Revenue was 331.839 billion USD {E12:data.MSFT.US.periods[0].revenue}.", evidence)
    failed = verify_markdown("Revenue was 331.839 billion EUR {E12:data.MSFT.US.periods[0].revenue}.", evidence)
    assert passed.unverified_count == 0
    assert failed.unverified_count == 1


@pytest.mark.parametrize("separator", ["–", "/"])
def test_paired_range_fields_and_same_date_reference_keep_both_exact_values(separator):
    evidence = {"E1": _row("E1", {"NVDA.US": [
        {"trade_date": "2026-10-06", "low": "124.04", "high": "129.48", "close": "127.33"},
    ]})}
    report = (
        f"NVDA.US traded 124.04–129.48 USD {{E1:NVDA.US[0].low}}{separator}{{E1:NVDA.US[0].high}} on 2026-10-06 "
        "and closed at 127.33 on the same date {E1:NVDA.US[0].close}."
    )
    result = verify_markdown(report, evidence)
    assert [figure.reference for figure in result.paragraphs[0].figures] == [
        'E1:["NVDA.US"][0].low', 'E1:["NVDA.US"][0].high', 'E1:["NVDA.US"][0].close',
    ]
    assert "124.04–129.48 USD [E1] [E1]" in result.paragraphs[0].text
    assert verify_markdown(report.replace("129.48", "129.50"), evidence).unverified_count == 1


@pytest.mark.parametrize("claim, expected", [
    ("333.63 USD on 2026-10-06 {E6:AAPL.US[1].close}", 'E6:["AAPL.US"][1].close'),
    ("333.63 EUR on 2026-10-06 {E6:AAPL.US[1].close}", None),
    ("333.63 USD on 2026-10-05 {E6:AAPL.US[1].close}", None),
    ("132.5 M shares on 2026-10-05 [E6]", 'E6:["AAPL.US"][0].volume'),
    ("132.6 M shares on 2026-10-05 [E6]", None),
    ("30.45 mn shares on 2026-10-06 [E6]", 'E6:["AAPL.US"][1].volume'),
    ("30.45 bn shares on 2026-10-06 [E6]", None),
])
def test_delivered_aapl_record_keeps_currency_dates_and_abbreviated_volume(claim, expected):
    evidence = {"E6": _row("E6", {"AAPL.US": [
        {"trade_date": "2026-10-05", "close": "333.43", "volume": 132_519_744},
        {"trade_date": "2026-10-06", "close": "333.63", "volume": 30_450_000},
    ]}, subject="AAPL.US")}
    checked = verify_markdown(f"AAPL.US reported {claim}.", evidence, presented={"E6": {("AAPL.US",)}})
    assert checked.paragraphs[0].figures[0].reference == expected
    assert checked.paragraphs[0].unavailable_citations == ()
    unread = verify_markdown(f"AAPL.US reported {claim}.", evidence, presented={})
    assert unread.paragraphs[0].unavailable_citations == ("E6",)
    assert unread.paragraphs[0].figures[0].reference is None


def test_table_cell_citation_precedence_and_unqualified_row_isolation():
    evidence = {"E1": _row("E1", {"close": 333.63}), "E2": _row("E2", {"high": 333.63})}
    checked = verify_markdown(
        "| Day | Close | High |\n|---|---|---|\n"
        "| First | 333.63 USD [E1] | 333.63 USD [E2] |\n"
        "| Second | 333.63 USD | 333.63 USD [E9] |",
        evidence,
    )
    block, = checked.paragraphs
    assert [figure.reference for figure in block.figures] == ["E1:close", "E2:high", None, None]
    assert block.unavailable_citations == ("E9",)
    assert block.citation_fields == (("E1", "close"), ("E2", "high"))


def test_proposals_require_the_declared_section():
    output = verify_markdown(
        "## Decision\n\nTarget was 45.00 USD.\n\n"
        "## Vote\n\nPosition 3%, stop 50 USD, term 12 months.\n\n"
        "### Sources\n\nClose 43 USD {E1:close}.\n\n"
        "## Data\n\nScore 7 {figure:role=proposed}; historical score 7.0.",
        {"E1": _row("E1", {"close": 42})}, decision_sections=("Vote",),
    )
    assert [figure.role for block in output.paragraphs for figure in block.figures] == [
        "unverified", "proposed", "proposed", "proposed", "unverified", "unverified", "unverified",
    ]
    assert output.proposed_count == 3
    assert output.unverified_count == 4
    rendered = render_markdown(output, labels=_LABELS, chinese=False)
    assert "Proposed — 12" in rendered
    assert "figure:role=proposed" not in rendered


@pytest.mark.parametrize("formula, expected", [
    ("12.50 USD {E1:high} - 10.00 USD {E1:low} = 2.50 USD", True),
    ("12.50 USD {E1:high} - 10.00 USD {E1:low} = −2.50 USD", False),
    ("12.50 USD {E1:high} + 10.00 USD {E1:low} = 22.5 USD", True),
    ("12.50 USD {E1:high} + 10.00 USD {E1:low} = 22.4 USD", False),
    ("12.50 USD {E1:high} / 10.00 USD {E1:low} = 1.25", True),
    ("12.50 USD {E1:high} / 10.00 USD {E1:low} - 1 = +25.0%", True),
    ("12.50 USD {E1:high} / 10.00 USD {E1:low} - 1 = +25.1%", False),
    ("12.50 USD {E1:high} * 10.00 USD {E1:low} = 125.00 USD", False),
    ("from 10.00 USD {E1:low} to 12.50 USD {E1:high} (+25.0%)", True),
    ("from 12.50 USD {E1:high} to 10.00 USD {E1:low} (+20.0%)", False),
    ("from 12.50 USD {E1:high} to 10.00 USD {E1:low} (−20.0%)", True),
    ("12.50 USD {E1:high} - 10.00 EUR {E1:low} = 2.50 USD", False),
    ("12.50 USD {E1:high} - 10.00 USD {E2:low} = 2.50 USD", False),
    ("12.50 USD {E1:high} - 10.00 USD {E1:low} = 2.5 EUR", False),
    ("6.25% {E1:rate_a} - 2.00% {E1:rate_b} = 4.25 pp", True),
    ("6.25% {E1:rate_a} - 2.00% {E1:rate_b} = −4.25 pp", False),
    ("2.00% {E1:rate_b} + 25 bps {E1:bps_value} = 2.25%", True),
])
def test_arithmetic_is_signed_unit_compatible_and_bound_to_presented_numbers(formula, expected):
    evidence = {"E1": _row("E1", {
        "high": 12.5, "low": 10, "rate_a": 0.0625, "rate_b": 0.02, "bps_value": 25,
        "_units": {"rate_a": "ratio", "rate_b": "ratio", "bps_value": "bps"},
    })}
    result = verify_markdown(formula, evidence, presented={"E1": {()}})
    checked = result.paragraphs[0].figures[-1]
    assert checked.role == ("derived-verified" if expected else "unverified")
    assert len(checked.operands) == (2 if expected else 0)
    assert result.derived_count == int(expected)


def test_row_end_field_references_bind_only_the_stated_operands():
    evidence = {"E6": _row("E6", {"low": 10, "high": 12.5})}
    correct = "12.50 − 10.00 = **+2.50 USD** {E6:low}{E6:high}."
    result = verify_markdown(correct, evidence)
    assert result.derived_count == 1 and result.unverified_count == 0
    wrong = verify_markdown(correct.replace("{E6:low}", "{E6:wrong}"), evidence)
    assert wrong.derived_count == 0 and wrong.unverified_count > 0


def test_explicit_field_after_emphasis_cannot_fall_back_to_another_field():
    evidence = {"E6": _row("E6", {"low": 10, "high": 12.5})}
    assert verify_markdown("High was **12.50 USD** {E6:high}.", evidence).unverified_count == 0
    assert verify_markdown("High was **12.50 USD** {E6:low}.", evidence).unverified_count == 1


def test_iso_date_before_ratio_does_not_emit_day_as_figure():
    text = "The 2026-09-08 ratio was 0.4128."
    output = verify_markdown(text, {})
    assert [figure.display for figure in output.paragraphs[0].figures] == ["0.4128"]


def test_heading_outline_is_structural_but_the_quantity_still_needs_evidence():
    output = verify_markdown("### 4.1 Full-period returns\n\n### 4.1% Return", {})
    assert [figure.display for block in output.paragraphs for figure in block.figures] == ["4.1%"]


def test_missing_explicit_field_does_not_authorize_a_plain_link_in_another_block():
    text = "Close is 42.00 USD {E6:close}.\n\nThe close was 43.00 USD [E6]."
    evidence = {"E6": _row("E6", {"close": 42})}
    result = verify_markdown(text, evidence)
    citations = []
    markdown = render_markdown(result, labels=_LABELS, chinese=False, citations=citations)
    assert [(row["kind"], markdown[row["start"]:row["end"]], row["evidence_id"], row["field"])
            for row in citations] == [
        ("figure", "42.00 USD", "E6", "close"), ("citation", "[E6]", "E6", "close"),
        ("citation", "[E6]", "E6", None),
    ]
    assert max(row["end"] for row in citations) < markdown.index("The close was 43.00 USD")
    assert "The close was 43.00 USD [E6]." in markdown


@pytest.mark.parametrize(("display", "verified"), [("2.50", True), ("2.49", False)])
def test_derived_tolerance_is_inclusive_at_half_the_last_digit(display, verified):
    text = f"12.505 USD {{E1:high}} - 10.000 USD {{E1:low}} = {display} USD"
    evidence = {"E1": _row("E1", {"high": 12.505, "low": 10})}
    checked = verify_markdown(text, evidence)
    assert checked.derived_count == int(verified)
    assert checked.unverified_count == int(not verified)


def test_rows_bullets_and_sentences_bound_citations_at_their_own_scope():
    evidence = {"E1": _row("E1", {"close": 42.25}), "E2": _row("E2", {"close": 49.75})}
    text = (
        "Close was $42.25 [E1]. Other close was 42.25 USD [E2]. Close repeated at $42.25.\n\n"
        "- USD 42.25 is the close.\n  The source is [E1].\n- USD 42.25 [E2].\n\n"
        "| Close | Source |\n|---|---|\n| USD 42.25 | [E1] |\n| USD 42.25 | [E2] |"
    )
    checked = verify_markdown(text, evidence)
    assert [[f.role for f in block.figures] for block in checked.paragraphs] == [
        ["verified", "unverified", "unverified"], ["unverified", "unverified"], ["verified", "unverified"],
    ]
    assert all(block.text in text for block in checked.paragraphs)


def test_calibrated_percent_change_requires_signed_rounding_and_keeps_sources():
    evidence = {"E11": _row("E11", {"close": 669.12}), "E10": _row("E10", {"close": 779.09})}
    text = "- SPY rose from 669.12 to 779.09 USD over the window = **+16.44%** [E11][E10]."
    checked = verify_markdown(text, evidence)
    part, = checked.paragraphs
    assert part.text == text
    assert [f.role for f in part.figures] == ["verified", "verified", "derived-verified"]
    assert part.figures[-1].operands == ("E10:close", "E11:close")
    for replacement in ("+16.43%", "+17.44%", "−16.44%"):
        assert verify_markdown(text.replace("+16.44%", replacement), evidence).derived_count == 0
    for wrong_base in ("642.36", "779.09"):
        # E10's value belongs to the same unit, but it cannot support the stated change.
        swapped = verify_markdown(text.replace("669.12", wrong_base), evidence)
        assert swapped.derived_count == 0


def test_arithmetic_product_requires_a_dimensionless_factor():
    evidence = {"E1": _row("E1", {
        "price": 12.5, "factor": 2.5, "_units": {"factor": "ratio", "price": "USD"},
    })}
    report = "12.50 USD {E1:price} × 250% {E1:factor} = 31.25 USD."
    assert verify_markdown(report, evidence).derived_count == 1
    assert verify_markdown(report.replace("31.25", "32.25"), evidence).derived_count == 0


def test_formula_can_use_two_presented_fields_as_operands():
    evidence = {"E1": _row("E1", {"high": 12.5, "low": 10})}
    text = "The range is {E1:high} − {E1:low} = 2.50 USD."
    assert verify_markdown(text, evidence, presented={"E1": {()}}).derived_count == 1
    assert verify_markdown(text, evidence, presented={"E1": {("high",)}}).derived_count == 0
    assert verify_markdown(text.replace("2.50", "2.34"), evidence).derived_count == 0


def test_currency_claim_does_not_bind_to_trade_volume_or_fiscal_year():
    evidence = {"E1": _row("E1", {"close": 42.25, "volume": 440_000, "FISCAL_YEAR": 2025})}
    assert verify_markdown("Volume was 440,000 [E1].", evidence).unverified_count == 0
    for text in ("The close was 440,000 USD [E1].", "The close was 2025.00 USD [E1]."):
        assert verify_markdown(text, evidence).unverified_count == 1


def test_repeated_derived_difference_can_anchor_a_local_return():
    evidence = {"E1": _row("E1", {"high": 333.63, "low": 256.48})}
    report = "- Spread: 333.63 − 256.48 = **+77.15 USD**; 77.15 / 256.48 = **+30.08%** {E1:high}{E1:low}."
    checked = verify_markdown(report, evidence)
    assert checked.derived_count == 3
    assert checked.unverified_count == 0
    assert verify_markdown(report.replace("; 77.15", "; 79.15"), evidence).derived_count == 1


def test_presented_market_summary_fields_ground_only_their_own_date_and_unit():
    summary = {"NVDA.US": {
        "last_time": "2026-10-06T00:00:00", "last_close": 42.251,
        "provenance": {"quote_currency": "USD"},
    }}
    evidence = {"E1": _row("E1", {"_summary": summary})}
    claim = "42.25 USD on 2026-10-06 {E1:_summary.NVDA.US.last_close}."
    assert verify_markdown(claim, evidence, presented={"E1": {("_summary", "NVDA.US")}}).unverified_count == 0
    assert verify_markdown(claim.replace("10-06", "10-05"), evidence).unverified_count == 1
    assert verify_markdown(claim.replace("USD", "EUR"), evidence).unverified_count == 1
    assert verify_markdown(claim, evidence, presented={"E1": {("NVDA.US",)}}).unverified_count == 1
    other_tool = {"E1": _row("E1", {"_summary": summary}, source="get_stock_news")}
    assert verify_markdown(claim, other_tool).unverified_count == 1


def test_grouped_field_citations_remain_in_the_formula_source():
    evidence = {"E1": _row("E1", {"high": 12.5, "low": 10})}
    text = "- 12.50 − 10.00 = 2.50 USD {E1:high; E1:low}."
    block, = verify_markdown(text, evidence).paragraphs
    assert block.figures[-1].role == "derived-verified"
    assert block.figures[-1].operands == ("E1:high", "E1:low")
    assert block.text.endswith("[E1][E1].")


def test_referenced_observation_cannot_verify_a_relative_clause_with_the_wrong_date():
    evidence = {"E1": _row("E1", {"NVDA.US": [{"date": "2026-10-05", "open": 332.81}]})}
    text = "The desk read an open of 332.81 USD, which is in fact the 2025-10-05 open [E1]."
    assert verify_markdown(text, evidence).unverified_count == 1
    assert verify_markdown(text.replace("2025", "2026"), evidence).unverified_count == 0


def test_close_label_keeps_the_explicit_marker_attached():
    evidence = {"E1": _row("E1", {"close": 440.90, "high": 470.31})}
    text = "Multiple today: 440.90 USD close {E1:close} [E1]."
    assert verify_markdown(text, evidence).unverified_count == 0
    assert verify_markdown(text.replace("440.90", "470.31"), evidence).unverified_count == 1


def test_ratio_literal_requires_a_rate_field():
    evidence = {"E1": _row("E1", {"close": 1.7, "ratio": 1.8, "_units": {"ratio": "ratio"}})}
    text = "The measured ratio is 1.8:1 [E1]."
    assert verify_markdown(text, evidence).unverified_count == 0
    assert verify_markdown(text.replace("1.8", "1.7"), evidence).unverified_count == 1


@pytest.mark.parametrize("text", [
    "The historical closing price was USD 99 {figure:role=proposed} [E1].",
    "## Decision\n\nThe historical closing price was USD 99 [E1].",
    "## Decision\n\nThe historical closing price was USD 99 {E1:close}.",
])
def test_r6_cited_decision_numbers_still_require_verification(text):
    evidence = {"E1": _row("E1", {"close": 42})}
    checked = verify_markdown(text, evidence, decision_sections=("Decision",), presented={"E1": {()}})
    assert checked.proposed_count == 0
    assert checked.unverified_count == 1


@pytest.mark.parametrize(("formula", "derived"), [
    ("USD 10 {E1:high} - USD 10 {E1:low} = USD 0.00", 0),
    ("USD 10 {E1:high} - USD 10 {E1:low} = USD 0.98", 1),
    ("USD 10.49 {E1:high} - USD 9.51 {E1:low} = USD 0.98", 1),
    ("USD 10.49 {E1:high} - USD 9.51 = USD 0.98", 0),
    ("USD 10 {E1:high} - USD 10 = USD 0.00", 0),
])
def test_r6_derivation_uses_the_bound_field_value(formula, derived):
    evidence = {"E1": _row("E1", {"high": 10.49, "low": 9.51})}
    assert verify_markdown(formula, evidence, presented={"E1": {()}}).derived_count == derived


@pytest.mark.parametrize(("text", "wanted"), [
    ("The close was USD 42. A separate claim cites [E1].", None),
    ("The close was USD 42. [E1] was used for a different claim.", None),
    ("The close was USD 42\nA separate claim cites [E1].", None),
    ("The close was USD 42.\n[E1]", "E1:close"),
    ("The close was USD 42.\n\n[E1]", "E1:close"),
    ("- The close was USD 42. Other prose cites [E1].", None),
])
def test_r6_only_reference_continuations_can_verify_a_previous_claim(text, wanted):
    evidence = {"E1": _row("E1", {"close": 42})}
    checked = verify_markdown(text, evidence, presented={"E1": {()}})
    assert checked.paragraphs[0].figures[0].reference == wanted


def test_r6_only_the_verified_table_occurrence_has_citation_metadata():
    text = "| Claim | Source |\n|---|---|\n| Close USD 42 | [E1] |\n| Close USD 99 | [E1] |"
    checked = verify_markdown(text, {"E1": _row("E1", {"close": 42})}, presented={"E1": {()}})
    citations = []
    rendered = render_markdown(checked, labels=_LABELS, chinese=False, citations=citations)
    bracket_starts = [i for i in range(len(rendered)) if rendered.startswith("[E1]", i)]
    assert {row["start"] for row in citations if row["kind"] == "citation"} == {
        bracket_starts[0], bracket_starts[2],
    }
    assert any(row["kind"] == "figure" and rendered[row["start"]:row["end"]] == "USD 42"
               and row["evidence_id"] == "E1" for row in citations)


@pytest.mark.parametrize("metric", ["Sharpe", "profit_factor", "Tracking Error"])
def test_r6_backtest_metric_row_requires_current_receipt(metric):
    report = f"| Measure | Value |\n|---|---|\n| {metric} | 9.99 [E1] |"
    evidence = {"E1": _row("E1", {"close": 9.99})}
    checked = verify_markdown(report, evidence, presented={"E1": {()}})
    assert checked.paragraphs[0].figures[0].removed
    assert "9.99" not in render_markdown(checked, labels=_LABELS, chinese=False)


@pytest.mark.parametrize("key", METRIC_KEY_CONDITIONS)
def test_every_contract_key_requires_a_backtest_receipt_in_a_neutral_table(key):
    label = key.replace("_", " ").title()
    observation = {"E1": _row("E1", {"close": 9.99})}
    rows = f"| Measure | Value |\n|---|---|\n| {label} | 9.99 [E1] |"
    columns = f"| Strategy | {label} |\n|---|---|\n| Baseline | 9.99 [E1] |"
    for report in (rows, columns):
        checked = verify_markdown(report, observation)
        assert checked.paragraphs[0].figures[0].removed
        assert "9.99" not in render_markdown(checked, labels=_LABELS, chinese=False)


def test_backtest_receipt_fields_drive_neutral_table_rows_with_optional_outer_pipes():
    receipt = ArtifactRef(
        node_id="review", port="execution_receipt", schema="compute_receipt/v1", revision=1,
        locator="receipt.json", content_hash="sealed", snapshot_id="snapshot",
    )
    evidence = {"E1": _row(
        "E1", {"profit_factor": 1.75, "options_rejected_opens": 6}, kind=EvidenceKind.COMPUTATION,
        source="backtest", execution_receipt=receipt, currency=None,
    )}
    text = "Measure | Value\n--- | ---\nProfit Factor | 1.75 [E1]\nOptions Rejected Opens | 6 [E1]"
    checked = verify_markdown(text, evidence)
    assert [item.reference for item in checked.paragraphs[0].figures] == [
        "E1:profit_factor", "E1:options_rejected_opens",
    ]
    mismatch = verify_markdown(text.replace("1.75", "1.76").replace("6 [E1]", "7 [E1]"), evidence)
    assert all(item.removed for item in mismatch.paragraphs[0].figures)


def test_r6_citation_offsets_include_astral_characters_and_html_escaping():
    text = "🔍 <tag> Close was USD 42 [E1]. Close was USD 99 [E1]."
    checked = verify_markdown(text, {"E1": _row("E1", {"close": 42})})
    citations = []
    markdown = render_markdown(checked, labels=_LABELS, chinese=False, citations=citations)
    encoded = markdown.encode("utf-16-le")
    assert [
        (row["kind"], encoded[2 * row["start"]:2 * row["end"]].decode("utf-16-le"))
        for row in citations
    ] == [("figure", "USD 42"), ("citation", "[E1]"), ("citation", "[E1]")]
    assert [row["start"] for row in citations if row["kind"] == "citation"] == [
        index + 1 for index in (markdown.index("[E1]"), markdown.index("> [E1]") + 2)
    ]


def test_r6_chained_formula_keeps_the_unrounded_intermediate_value():
    text = ("- Spread: 10.49 USD {E1:high} − 9.51 USD {E1:low} = 1 USD; "
            "1 USD / 9.51 USD {E1:low} = +10.3%.")
    evidence = {"E1": _row("E1", {"high": 10.49, "low": 9.51})}
    checked = verify_markdown(text, evidence)
    assert checked.derived_count == 3
    assert verify_markdown(text.replace("+10.3%", "+10.5%"), evidence).derived_count == 2


def _daily_pair(key="E1", last="105", *, symbol="NVDA.US", kind=EvidenceKind.OBSERVATION, offset=0):
    return _row(key, {
        symbol: [{"trade_date": "2026-10-05", "close": "100"}, {"trade_date": "2026-10-06", "close": last}],
        "_provenance": {symbol: {"quote_currency": "USD", "source": "fixture", "adjustment": "raw"}},
        "_paging": {"complete": True, "offset": offset},
    }, kind=kind, subject=symbol)


@pytest.mark.parametrize("prior_field", ["NVDA.US prior_close", "NVDA.US.prior_close"])
def test_figure_register_binds_to_presented_close_operands_in_requested_order(prior_field):
    text = """```figures
105 USD | observed | value of NVDA.US.close | nvda_close
100 USD | observed | PRIOR | NVDA.US.prior_close
5.0000% | derived | return of NVDA.US.close, NVDA.US.prior_close | return
-2.0000pp | derived | relative_return of NVDA.US.close, NVDA.US.prior_close, ABC.US.close, ABC.US.prior_close | spread
```""".replace("PRIOR", prior_field)
    records = {"E1": _daily_pair(), "E2": _daily_pair("E2", "107", symbol="ABC.US")}
    output = verify_markdown(text, records, presented={k: {()} for k in records},
                             market_intervals={k: "1D" for k in records})
    assert output.unverified_count == 0
    first, second, change, spread = output.paragraphs[0].figures
    assert first.reference == 'E1:["NVDA.US"][1].close'
    assert second.reference == 'E1:["NVDA.US"][0].close'
    assert change.operands == (first.reference, second.reference)
    assert spread.operands == (*change.operands, 'E2:["ABC.US"][1].close', 'E2:["ABC.US"][0].close')
    citations = []
    rendered = render_markdown(output, labels=_LABELS, chinese=False, citations=citations)
    assert rendered.startswith(text)
    assert len([item for item in citations if item["kind"] == "figure"]) == 8


@pytest.mark.parametrize("case", [
    "sign", "unit", "symbol", "wrong_value", "reversed", "partial", "analysis", "unread", "conflict", "hour",
])
def test_figure_register_never_borrows_a_different_close(case):
    row = "5.0000% | derived | return of NVDA.US.close, NVDA.US.prior_close | change"
    if case == "sign":
        row = "-" + row
    if case == "unit":
        row = row.replace("%", "pp")
    if case == "symbol":
        row = row.replace("NVDA", "NVDB")
    if case == "wrong_value":
        row = row.replace("5.0000", "5.0001")
    if case == "reversed":
        row = row.replace("NVDA.US.close, NVDA.US.prior_close", "NVDA.US.prior_close, NVDA.US.close")
    records = {"E1": _daily_pair(offset=int(case == "partial"),
                                kind=EvidenceKind.ANALYSIS if case == "analysis" else EvidenceKind.OBSERVATION)}
    if case == "conflict":
        records["E2"] = _daily_pair("E2", "107")
    output = verify_markdown(
        f"```figures\n{row}\n```", records,
        presented={k: {("NVDA.US", 0, "close")} if case == "unread" else {()} for k in records},
        market_intervals={k: "1H" if case == "hour" else "1D" for k in records},
    )
    assert output.unverified_count == 1


def _recent_page():
    return {
        "NVDA.US": [{"trade_date": "2026-10-05", "close": "100"}, {"trade_date": "2026-10-06", "close": "105"}],
        "_query": {"interval": "1D", "symbols": ["NVDA.US"]},
        "_coverage": {"NVDA.US": {"start_date": "2026-10-02", "end_date": "2026-10-06"}},
        "_paging": {"complete": False, "offset": 0, "returned": 2, "next_offset": 2, "total": 3},
        "_provenance": {"NVDA.US": {"quote_currency": "USD", "source": "fixture", "adjustment": "raw"}},
    }


def _registered_metric(text, data=None, extra=""):
    report = (
        "```figures\n"
        "5.00% | derived | return of NVDA.US.close, NVDA.US.prior_close | gain\n"
        "105 USD | observed | value of NVDA.US.close | price\n"
        f"{extra}```\n\n{text}"
    )
    return verify_markdown(report, {"E1": _row("E1", data or _recent_page())},
                           presented={"E1": {()}}, market_intervals={"E1": "1D"})


def test_complete_adjacent_closes_can_support_explicit_links_before_older_history():
    result = _registered_metric("Closed at [105 USD](#price), up [+5.00%](#gain).")
    assert result.unverified_count == 0
    price, change = result.paragraphs[-1].figures
    assert price.reference == 'E1:["NVDA.US"][1].close'
    assert change.operands == (price.reference, 'E1:["NVDA.US"][0].close')
    assert change.role == "derived-verified"


@pytest.mark.parametrize("section,key,value", [
    ("_query", "interval", "1H"), ("_query", "symbols", ["FAKE.US"]),
    ("_paging", "returned", 1), ("_paging", "offset", 2), ("_paging", "total", 2),
    ("_paging", "next_offset", 4), ("_paging", "complete", True),
    ("_coverage", "NVDA.US", {"start_date": "2026-10-06", "end_date": "2026-10-06"}),
    ("_coverage", "NVDA.US", {"start_date": "2026-10-01", "end_date": "2026-10-07"}),
    ("_coverage", "NVDA.US", {}),
])
def test_partial_history_needs_consistent_last_page_dates_and_metadata(section, key, value):
    data = _recent_page()
    data[section][key] = value
    result = _registered_metric("[5.00%](#gain)", data)
    assert not result.paragraphs[-1].figures[0].operands
    assert result.unverified_count > 0


def test_partial_history_cannot_bridge_missing_session():
    data = _recent_page()
    data["NVDA.US"][0]["trade_date"] = "2026-10-04"
    assert _registered_metric("[5.00%](#gain)", data).unverified_count > 0


@pytest.mark.parametrize("text", [
    "5.00%", "[5.00%](#price)", "[5.00%](#unknown)", "[5.00pp](#gain)", "[-5.00%](#gain)",
    "[5.01%](#gain)", "[5.0%](#gain)", "[5.00%](https://example.com/#gain)",
])
def test_repeated_numbers_require_the_exact_declared_metric(text):
    result = _registered_metric(text)
    assert not result.paragraphs[-1].figures[0].operands
    assert result.unverified_count > 0


def test_ambiguous_metric_link_is_not_verified_even_if_one_declaration_matches():
    result = _registered_metric("[5.00%](#gain)", extra="100 USD | observed | NVDA.US prior_close | gain\n")
    assert not result.paragraphs[-1].figures[0].operands
    assert result.unverified_count > 0


@pytest.mark.parametrize("source,symbol,time,unit,basis", [
    ("okx", "SOL-USDT", "16:00:00", "USDT", "UTC+08:00"),
    ("sina", "XLE.US", "00:00:00", "USD", "exchange date"),
])
def test_market_reader_daily_timestamps_use_the_known_session_and_require_closed_bars(
    source, symbol, time, unit, basis,
):
    from src.desk.close_evidence import close_pairs, comparison_note

    meta = {"source": source, "detected_source": source, "currency_conversion": "none", "adjustment": "na"}
    if source == "sina":
        meta.update(quote_currency="USD", adjustment="raw")
    data = {
        symbol: [{"trade_date": f"2026-10-0{day}T{time}", "close": price} for day, price in [(4, 100), (5, 105)]],
        "_provenance": {symbol: meta},
    }
    captured = {"E1": ("1D", data)}
    cutoff = _WHEN.replace(hour=16)
    ready = close_pairs(captured, {"E1": {()}}, cutoffs={"E1": cutoff})
    assert basis in comparison_note(ready, 500)
    assert ready[symbol].dates[-1].isoformat() == ("2026-10-06" if source == "okx" else "2026-10-05")
    assert not close_pairs(captured, {"E1": {()}}, cutoffs={"E1": cutoff.replace(day=5)})
    assert not close_pairs(captured, {"E1": {()}})
    assert not close_pairs(captured, {"E1": {()}}, cutoffs={"E1": cutoff.replace(tzinfo=None)})
    text = f"```figures\n105 {unit} | observed | value of {symbol}.close | closing\n```"
    row = _row("E1", data, subject=symbol, retrieved_at=cutoff, currency=unit)
    assert verify_markdown(text, {"E1": row}, presented={"E1": {()}}, market_intervals={"E1": "1D"}).unverified_count == 0
    if source == "okx":
        meta["quote_currency"] = "USD"
        assert not close_pairs(captured, {"E1": {()}}, cutoffs={"E1": cutoff})
        meta.pop("quote_currency")
    data[symbol][-1]["trade_date"] = "2026-10-05T01:00:00"
    assert not close_pairs(captured, {"E1": {()}}, cutoffs={"E1": cutoff})


def test_daily_difference_cannot_mix_exchange_and_utc_windows_or_adjustments():
    from dataclasses import replace

    from src.desk.close_evidence import close_pairs, declared_close
    from src.desk.figures import _displayed_figures

    row = "```figures\n0.0000pp | derived | relative_return of A.close, A.prior_close, B.close, B.prior_close | diff\n```"
    figure = next(_displayed_figures(row))
    pair = close_pairs({"E1": ("1D", _recent_page())}, {"E1": {()}})["NVDA.US"]
    for field, value in (("session", "UTC+08:00"), ("adjustment", "split")):
        assert not declared_close(row, figure, {
            "A": replace(pair, symbol="A"), "B": replace(pair, symbol="B", **{field: value}),
        })


def test_a_wrong_named_price_cannot_borrow_a_matching_field_from_the_same_observation():
    result = _registered_metric("Prior close [100 USD](#price) [E1].")
    check, = result.paragraphs[-1].figures
    assert check.role == "unverified"
    assert check.reference is None
    assert not check.operands
    assert not result.paragraphs[-1].citations


def test_verified_metric_links_publish_real_evidence_ids_for_the_desk_reader():
    result = _registered_metric("📈 [+5.00%](#gain)")
    citations = []
    text = render_markdown(result, labels=_LABELS, chinese=False, citations=citations)
    assert result.paragraphs[-1].citations == ("E1",)
    ids = [r for r in citations if r["kind"] == "citation"]
    assert len(ids) == 2
    for row in ids:
        assert text.encode("utf-16-le")[row["start"] * 2:row["end"] * 2].decode("utf-16-le") == "[E1]"


def test_whole_table_citation_cannot_reassign_a_registered_market_value():
    checked = _registered_metric("Current 100 USD [E1].")
    assert checked.paragraphs[-1].figures[0].role == "unverified"
    explicit = _registered_metric('Prior 100 USD {E1:["NVDA.US"][0].close}.')
    assert explicit.paragraphs[-1].figures[0].role == "verified"


def test_unlinked_arithmetic_cannot_borrow_the_prior_price_marker_in_a_registered_report():
    result = _registered_metric(
        'Today 105 USD {E1:["NVDA.US"][1].close} versus 100 USD {E1:["NVDA.US"][0].close}, '
        'a change of (100.00 − 100.00) / 100.00.'
    )
    checks = result.paragraphs[-1].figures
    assert [f.role for f in checks[:2]] == ["verified", "verified"]
    assert len(checks) > 2
    assert all(f.role == "unverified" for f in checks[2:])


def test_writer_subtracts_before_rounding_and_only_indexes_compatible_displayed_pairs():
    from dataclasses import replace
    from decimal import Decimal

    from src.desk.close_evidence import close_pairs, comparison_note

    pair = close_pairs({"E1": ("1D", _recent_page())}, {"E1": {()}})["NVDA.US"]
    left = replace(pair, symbol="A", prices=(Decimal("100"), Decimal("100.00014")))
    right = replace(pair, symbol="B", prices=(Decimal("100"), Decimal("100.00006")))
    pairs = {"A": left, "B": right}
    note = comparison_note(pairs, 1000)
    assert note.count("Change +0.0001%.") == 2
    assert "A minus B: +0.0001pp." in note
    assert "minus" not in comparison_note(pairs, len(note) - 1)
    assert comparison_note(pairs, len(note)) == note
    assert "minus" not in comparison_note({"A": left, "B": replace(right, session="UTC")}, 1000)


def test_requested_spread_uses_user_order_and_only_visible_unrounded_operands():
    from dataclasses import replace
    from decimal import Decimal

    from src.desk.close_evidence import close_pairs, comparison_note

    pair = close_pairs({"E1": ("1D", _recent_page())}, {"E1": {()}})["NVDA.US"]
    left = replace(pair, symbol="AAA.US", prices=(Decimal("100"), Decimal("100.00014")))
    right = replace(pair, symbol="BBB.US", prices=(Decimal("100"), Decimal("100.00006")))
    request = (
        "Compare AAA.US, BBB.US.\n```figures\n"
        "99pp | derived | relative_return of AAA.US.close, AAA.US.prior_close, BBB.US.close, BBB.US.prior_close | lead\n"
        "0% | derived | return of BBB.US.close, BBB.US.prior_close | gain\n"
        "0% | derived | return of BBB.US.close, BBB.US.prior_close | ambiguous\n"
        "1 USD | observed | AAA.US close | ambiguous\n"
        "0% | derived | return of BBB.US.prior_close, BBB.US.close | reversed\n"
        "```"
    )
    note = comparison_note({"BBB.US": right, "AAA.US": left}, 1000, request=request)
    assert note.startswith("AAA.US ")
    assert "+0.0001pp | derived" in note and "+0.0001% | derived" in note
    assert "99pp" not in note and "ambiguous" not in note and "reversed" not in note
    for pairs in ({"AAA.US": left}, {"AAA.US": left, "BBB.US": replace(right, currency="EUR")}):
        assert "| lead" not in comparison_note(pairs, 1000, request=request)
    limited = comparison_note({"AAA.US": left, "BBB.US": right}, 180, request=request)
    assert len(limited) <= 180 and "| lead" not in limited


@pytest.mark.parametrize("text", [
    "5.00%[#gain](#gain)", "**+5.00%** [gain](#gain)", "Close 105 USD [#price](#price)",
])
def test_adjacent_metric_tag_identifies_the_exact_registered_claim(text):
    paragraph = _registered_metric(text).paragraphs[-1]
    assert paragraph.citations == ("E1",)
    assert paragraph.figures[0].role in {"verified", "derived-verified"}


@pytest.mark.parametrize("text", [
    "5.00% [#price](#gain)", "5.00% [gain](#price)", "5.00% [#gain](https://example.com/#gain)",
    "5.00% changed [gain](#gain)", "5.00%\n[gain](#gain)", "5.00pp [gain](#gain)",
    "5.0% [gain](#gain)", "5.01% [gain](#gain)", "−5.00% [gain](#gain)",
])
def test_adjacent_tag_cannot_override_a_conflict_or_jump_an_intervening_claim(text):
    assert _registered_metric(text).unverified_count > 0


def test_ranking_keeps_ties_and_uses_unrounded_signed_changes_not_prices():
    from dataclasses import replace
    from decimal import Decimal

    from src.desk.close_evidence import close_pairs, comparison_note

    pair = close_pairs({"E1": ("1D", _recent_page())}, {"E1": {()}})["NVDA.US"]
    pairs = {s: replace(pair, symbol=s, prices=(Decimal(a), Decimal(b)))
             for s, a, b in [("A", "200", "190"), ("B", "20", "19.5"), ("C", "40", "39")]}
    request = "```figures\n99 USD | observed | A prior_close | A.prior_close\n```"
    note = comparison_note(pairs, 1200, request=request)
    assert "B = C > A" in note
    assert "200 USD | observed | A prior_close | A.prior_close" in note
    assert "99 USD" not in note
    for bad in [request.replace("USD", "EUR"), request.replace("A.prior_close", "B.prior_close")]:
        assert "| observed |" not in comparison_note(pairs, 1200, request=bad)
    pairs["B"] = replace(pairs["B"], session="different")
    assert "Signed returns" not in comparison_note(pairs, 1200)


@pytest.mark.parametrize("separator", [" through ", " to ", "至", " → "])
def test_daily_pair_uses_explicit_window_but_refuses_disagreeing_endpoint(separator):
    from src.desk.close_evidence import close_pairs, comparison_window

    window = comparison_window("2026-10-05" + separator + "2026-10-06")
    page = _recent_page()
    other = _recent_page()
    other["NVDA.US"] = [{"trade_date": "2026-10-04", "close": "97"},
                        {"trade_date": "2026-10-05", "close": "100"}]
    other["_coverage"]["NVDA.US"]["end_date"] = "2026-10-05"
    entries = {"E1": ("1D", other), "E2": ("1D", page)}
    visible = {"E1": {()}, "E2": {()}}
    assert not close_pairs(entries, visible)
    assert not close_pairs(entries, {"E1": {()}}, window=window)
    pair = close_pairs(entries, visible, window=window)["NVDA.US"]
    assert pair.dates == window and all(ref.startswith("E2:") for ref in pair.refs)
    other["NVDA.US"][1]["close"] = "99"
    assert not close_pairs(entries, visible, window=window)


@pytest.mark.parametrize("text", [
    "2026-10-06 and 2026-10-05",
    "2026-10-06 to 2026-10-05",
    "2026-02-30 through 2026-03-01",
    "2026-10-05 to 2026-10-06 vs 2026-10-04 to 2026-10-05",
])
def test_comparison_window_never_guesses(text):
    from src.desk.close_evidence import comparison_window

    assert comparison_window(text) is None


def test_render_only_requested_rates_and_recheck_displayed_value():
    from src.desk.close_evidence import close_pairs, render_requested_rates

    pairs = close_pairs({"E1": ("1D", _recent_page())}, {"E1": {()}})
    form = "```figures\nNUMBER% | derived | return of NVDA.US.close, NVDA.US.prior_close | ret\n```"
    draft = form.replace("NUMBER", "4.9999") + "\n\n[4.9999%](#ret) and unrelated 4.9999%."
    expected = form.replace("NUMBER", "5.0000") + "\n\n[5.0000%](#ret) and unrelated 4.9999%."
    assert render_requested_rates(draft, form, pairs) == expected
    assert render_requested_rates(form, form, pairs) == form.replace("NUMBER", "5.0000")
    assert render_requested_rates(draft, form, {}) == draft
    assert render_requested_rates(draft, form + "\n" + form, pairs) == draft
    for invalid in ("-5.0000", "4.90", "5.0020", "5.00001"):
        altered = draft.replace("4.9999", invalid)
        assert render_requested_rates(altered, form, pairs) == altered
    for invalid in (draft.replace("%", "pp"), draft.replace("NVDA", "NVDB"), draft + "\n" + form):
        assert render_requested_rates(invalid, form, pairs) == invalid
    # The verifier and mutation replay never round a bad display into a pass.
    assert _registered_metric("[4.99%](#frozen-gain)").unverified_count
    assert not _registered_metric("[5.00%](#frozen-gain)").unverified_count


def _daily_observation():
    return _row("E1", {
        "NVDA.US": [
            {"trade_date": "2026-10-03T00:00:00", "close": 98.25},
            {"trade_date": "2026-10-04T00:00:00", "close": 100.024},
            {"trade_date": "2026-10-05T00:00:00", "close": 105.026},
        ],
        "_provenance": {"NVDA.US": {"source": "yahoo", "quote_currency": "USD",
                                   "timestamp_basis": "session_date", "adjustment": "split_dividend"}},
        "_result_file": "private",
    })


@pytest.mark.parametrize("marker", [
    "[E1:/NVDA.US/2/close]", "{E1:/NVDA.US/2/close}", "`{E1:/NVDA.US/2/close}`",
    '{E1:["NVDA.US"][2].close}', "`[E1:/NVDA.US/2/close]`",
])
def test_market_field_variants_verify_the_same_occurrence(marker):
    evidence = {"E1": _daily_observation()}
    text = "📈 NVDA.US 2026-10-05 **105.03 USD** " + marker
    checked = verify_markdown(text, evidence, presented={"E1": {("NVDA.US", 2, "close")}})
    assert checked.unverified_count == 0
    assert checked.paragraphs[0].figures[0].reference == 'E1:["NVDA.US"][2].close'
    cites = []
    rendered = render_markdown(checked, labels=_LABELS, chinese=False, citations=cites)
    assert "`[E1]`" not in rendered
    position = next(item for item in cites if item["kind"] == "citation")
    assert rendered.encode("utf-16-le")[position["start"] * 2:position["end"] * 2].decode("utf-16-le") == "[E1]"
    for wrong in ("105.04", "2026-10-03", "HKD", "XYZ.US"):
        before = {"105.04": "105.03", "2026-10-03": "2026-10-05", "HKD": "USD", "XYZ.US": "NVDA.US"}[wrong]
        assert verify_markdown(text.replace(before, wrong, 1), evidence).unverified_count
    assert verify_markdown(text, evidence, presented={"E1": {("NVDA.US", 1)}}).unverified_count


@pytest.mark.parametrize("path", [
    "/NVDA.US/02/close", "/NVDA.US/-1/close", "/NVDA.US/2/close~", "/NVDA.US/2/unknown",
    "/_result_file", "/_provenance/NVDA.US/quote_currency", "/NVDA.US/3/close",
])
def test_false_pointer_never_falls_back_to_matching_price(path):
    checked = verify_markdown("105.03 USD [E1:" + path + "] [E1]", {"E1": _daily_observation()})
    assert checked.unverified_count
    assert not checked.paragraphs[0].figures[0].reference


def test_market_metadata_allows_attribution_without_authorizing_hidden_fields():
    text = "Yahoo [E1:/_provenance/NVDA.US/source]"
    evidence = {"E1": _daily_observation()}
    assert verify_markdown(text, evidence).paragraphs[0].citations == ("E1",)
    assert verify_markdown(text, evidence, presented={"E1": {("NVDA.US",)}}).unverified_count
    assert verify_markdown("File [E1:/_result_file]", evidence).unverified_count


def test_yahoo_needs_closed_labelled_sessions():
    from src.desk.close_evidence import close_pairs

    rows = _daily_observation().value
    data = {**rows, "NVDA.US": rows["NVDA.US"][1:]}
    args = {"presented": {"E1": {()}}, "cutoffs": {"E1": _WHEN}}
    assert close_pairs({"E1": ("1D", data)}, **args)["NVDA.US"].dates[1] == _WHEN.date().replace(day=5)
    assert not close_pairs({"E1": ("5m", data)}, **args)
    assert not close_pairs({"E1": ("1D", data)}, {"E1": {()}}, cutoffs={"E1": _WHEN.replace(day=5)})
    meta = dict(data["_provenance"]["NVDA.US"], timestamp_basis="unknown")
    assert not close_pairs({"E1": ("1D", {**data, "_provenance": {"NVDA.US": meta}})}, **args)


def test_daily_change_requires_the_two_cited_adjacent_closes_and_correct_unrounded_calculation():
    text = """| 交易日 | 收盘价（USD） | 前一交易日收盘价（USD） | 单日变动（USD） | 单日涨跌幅 |
|---|---|---|---|---|
| 2026-10-05 | 105.03 `{E1:/NVDA.US/2/close}` | 100.02 `{E1:/NVDA.US/1/close}` | +5.00 | +5.00% |"""
    def check(report, interval="1D"):
        return verify_markdown(report, {"E1": _daily_observation()}, presented={"E1": {()}},
                               market_intervals={"E1": interval})

    assert check(text).unverified_count == 0
    assert check(text).derived_count == 2
    assert check(text, "5m").derived_count == 0
    for old, new in [("2026-10-05", "2026-10-04"), ("/1/", "/0/"), ("105.03", "105.02"), ("USD", "HKD")]:
        assert check(text.replace(old, new)).derived_count == 0
    assert check(text.replace("+5.00%", "-5.00%")).unverified_count == 1
    assert check(text.replace("+5.00 |", "+5.01 |")).unverified_count == 1


def test_markdown_emphasis_and_rounding_keep_the_bound_operands():
    text = "**105.026 USD**[E1:/NVDA.US/2/close] **− 100.024 USD**[E1:/NVDA.US/1/close] **= 5.002 USD ≈ 5.00 USD**"
    evidence = {"E1": _daily_observation()}
    assert verify_markdown(text, evidence).derived_count == 2
    assert verify_markdown(text.replace("5.00 USD", "5.01 USD"), evidence).unverified_count == 1
    assert verify_markdown(text.replace("5.002 USD", "5.003 USD"), evidence).derived_count == 0


def test_historical_fact_in_decision_section_is_not_a_proposal():
    output = verify_markdown("## Vote\n\n2026-10-05 收盘价 105.03 USD。", {}, decision_sections=["Vote"])
    assert output.unverified_count == 1 and not output.proposed_count


def test_repeated_change_operands_need_an_immediate_unambiguous_cited_pair():
    text = """100 USD {E1:NVDA.US[0].close} to 105 USD {E1:NVDA.US[1].close}：

- **涨跌额**：105 USD - 100 USD = **5.00 USD**
- **涨跌幅**：105 ÷ 100 - 1 = **5.00%**"""

    def check(report):
        return verify_markdown(report, {"E1": _daily_pair()}, presented={"E1": {()}}, market_intervals={"E1": "1D"})

    result = check(text)
    assert result.derived_count == 2 and result.unverified_count == 0
    assert check(text.replace("5.00%", "-5.00%")).unverified_count
    assert check(text.replace("÷ 100", "÷ 101")).derived_count == 1
    assert check(text.replace("：\n\n", "：\n\n## Another investment\n\n")).derived_count == 0
    assert check(text.replace("NVDA.US[0]", "NVDA.US[1]")).derived_count == 0


def test_fallback_uses_actual_provider_and_requires_verified_grid_for_implicit_baseline():
    text = """| 日期 | 收盘价 | 单日涨跌幅 |
|---|---|---|
| 2026-10-05 | 105.03 {E1:/NVDA.US/2/close} | +5.00% |"""
    data = _daily_observation().value
    meta = {"source": "sina", "detected_source": "yahoo", "fallback_used": True,
            "quote_currency": "USD", "adjustment": "raw"}
    coverage = {"coverage_verified": True, "sampled": False, "status": "verified", "expected_rows": 3}

    def check(source, grid):
        record = _row("E1", {**data, "_provenance": {"NVDA.US": source}, "_coverage": {"NVDA.US": grid}})
        return verify_markdown(text, {"E1": record}, presented={"E1": {()}}, market_intervals={"E1": "1D"})

    assert check(meta, coverage).derived_count == 1
    assert not check(dict(meta, source="yahoo", detected_source="sina"), coverage).derived_count
    for invalid in ({}, {"sampled": True}, {"coverage_verified": False}, {"expected_rows": 4}):
        assert not check(meta, dict(coverage, **invalid) if invalid else {}).derived_count


def test_previous_column_cannot_cite_current_close_even_if_number_matches():
    text = """| 日期 | 收盘价 | 前一日收盘价 | 涨跌幅 |
|---|---|---|---|
| 2026-10-06 | 105 {E1:/NVDA.US/1/close} | 105 {E1:/NVDA.US/1/close} | +5.00% |"""
    checked = verify_markdown(text, {"E1": _daily_pair()}, presented={"E1": {()}}, market_intervals={"E1": "1D"})
    assert checked.paragraphs[0].figures[1].role == "unverified"
    assert not checked.derived_count


def test_return_equation_reuses_only_exact_operands_from_adjacent_cited_difference():
    text = """- 价格变动额：
  **105.026 USD**[E1:/NVDA.US/2/close] **− 100.024 USD**[E1:/NVDA.US/1/close] **= +5.002 USD ≈ +5.00 USD**
- 涨跌幅：
  **(105.026 − 100.024) ÷ 100.024 × 100 = +5.0008% ≈ +5.00%**"""
    evidence = {"E1": _daily_observation()}
    checked = verify_markdown(text, evidence)
    assert checked.derived_count == 4 and checked.unverified_count == 0
    assert checked.paragraphs[0].figures[-1].operands == ('E1:["NVDA.US"][2].close', 'E1:["NVDA.US"][1].close')
    for old, new in [
        ("÷ 100.024", "÷ 105.026"), ("× 100", "× 10"), ("+5.0008%", "+5.0010%"),
        ("(105.026", "(105.025"), ("[E1:/NVDA.US/2", "[E1:/NVDA.US/0"), ("涨跌幅", "其他股票"),
    ]:
        assert verify_markdown(text.replace(old, new), evidence).paragraphs[-1].figures[-1].role == "unverified"
    assert verify_markdown(text, evidence, presented={"E1": {("NVDA.US", 2)}}).unverified_count


def test_market_request_window_only_allows_delivered_date_attribution():
    evidence = {"E1": _row("E1", {"_request_window": {"analysis_start": "2026-10-05", "other": 123}})}
    text = "Period {E1:_request_window.analysis_start}"
    assert verify_markdown(text, evidence).paragraphs[0].citations == ("E1",)
    assert verify_markdown(text, evidence, presented={"E1": {("NVDA.US",)}}).unverified_count
    assert verify_markdown(text.replace("analysis_start", "other"), evidence).unverified_count


def test_dated_calculations_require_preceding_verified_table_and_exact_operands():
    rows = _daily_observation().value
    prices = [dict(row, close=price) for row, price in zip(rows["NVDA.US"], [80, 100, 130])]
    evidence = {"E1": _row("E1", {**rows, "NVDA.US": prices})}
    table = """| 日期 | 收盘价 | 昨收 | 涨跌幅 |
|---|---|---|---|
| 2026-10-04 | 100 {E1:/NVDA.US/1/close} | 80 {E1:/NVDA.US/0/close} | +25% |
| 2026-10-05 | 130 {E1:/NVDA.US/2/close} | 100 {E1:/NVDA.US/1/close} | +30% |

"""
    equation = r"- 2026-10-04：\((100-80)/80\times100=25.000\%\)，显示为 **+25.00%**。"
    comparison = "2026-10-05 的单日涨跌幅为 +30%，高于 2026-10-04 的 +25%；10月5日涨幅约高 5 个百分点。"

    def check(text):
        return verify_markdown(text, evidence, presented={"E1": {()}}, market_intervals={"E1": "1D"})

    for text, expected in ((equation, 4), (comparison, 5)):
        valid = check(table + text)
        assert valid.unverified_count == 0 and valid.derived_count == expected
        assert check(text).unverified_count
        assert check(table.replace("80 {E1:", "81 {E1:") + text).unverified_count
    for old, new in [("10-04", "10-05"), ("/80", "/100"), ("25.000", "24.999"), ("+25.00%", "-25.00%")]:
        assert check(table + equation.replace(old, new)).unverified_count
    for old, new in [("高于", "低于"), ("10月5日", "10月4日"), ("5 个", "6 个"), ("30%", "31%")]:
        assert check(table + comparison.replace(old, new)).unverified_count

    def repeated_read(other):
        records = {**evidence, "E2": _row("E2", other)}
        report = table + "2026-10-05 的单日涨幅为 30%，高于 2026-10-04 的 25%，两日涨幅相差约 5 个百分点。"
        return verify_markdown(report, records, presented={k: {()} for k in records},
                               market_intervals={k: "1D" for k in records})

    same = {**rows, "NVDA.US": prices[1:]}
    assert not repeated_read(same).unverified_count
    assert repeated_read({**same, "NVDA.US": [dict(prices[-1], close=129)]}).unverified_count
    meta = dict(rows["_provenance"]["NVDA.US"], adjustment="other")
    assert repeated_read({**same, "_provenance": {"NVDA.US": meta}}).unverified_count


def test_percentage_conversion_factor_is_not_an_observation():
    text = "涨跌幅由涨跌额除以前一交易日收盘价后乘以 100% 得到。"
    assert not verify_markdown(text, {}).unverified_count
    assert verify_markdown(text.replace("100%", "101%"), {}).unverified_count
    assert verify_markdown("当日涨幅是 100%。", {}).unverified_count
