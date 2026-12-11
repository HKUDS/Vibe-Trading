"""Verify final Markdown measurement rules and evidence annotations."""

from datetime import datetime, timezone

import pytest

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
        ("Close was USD 42 [E1] [E2].", None),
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
def test_only_a_unique_same_paragraph_match_verifies(text, expected):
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


def test_proposed_units_ranges_and_html_escape():
    answer = (
        "## Findings\n\n<div>external</div>\n\n```md\nThe unclosed fence.\n\n"
        "## 建议值\n- position: 7 % NAV\n- target: 68 USD\n- stop: -1 USD\n"
        "- probability: 101 %\n- score: 3\n- score: 4 /10"
    )
    result = verify_markdown(answer, {"E1": _row("E1", {"close": 42})})
    assert [proposal.kind.value for proposal in result.proposals] == ["position", "target", "score"]
    assert result.invalid_proposals == 3
    render = render_markdown(result, labels=_LABELS, chinese=True)
    assert "<div>" not in render
    assert "&lt;div>" in render
    assert "\\```md" in render
    assert "101 %" not in render and "-1 USD" not in render
    assert "> Unverified" in render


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
