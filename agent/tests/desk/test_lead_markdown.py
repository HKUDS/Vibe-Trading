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


@pytest.mark.parametrize(
    "line, complete, result",
    [
        ("The response lists 2 entries [E1].", False, "E1:len(data)"),
        ("The response lists 3 entries [E1].", False, None),
        ("The response lists 2 entries in total [E1].", False, None),
        ("The response lists 2 entries in total [E1].", True, "E1:len(data)"),
        ("The response lists 2 {E1:data} entries.", False, "E1:len(data)"),
    ],
)
def test_count_verifies_the_cited_list_length(line, complete, result):
    record = _row("E1", {
        "data": [{"issuer": "Alpha"}, {"issuer": "Beta"}],
        "paging": {"complete": complete, "offset": 0, "returned": 2, "total": 2 if complete else 10},
    })
    checked = verify_markdown(line, {"E1": record})
    assert checked.paragraphs[0].figures[0].reference == result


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


def test_receipted_but_mismatched_backtest_figure_is_marked_unverified():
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
    assert "Unverified — 25%" in rendered
    assert "Backtest not executed" not in rendered
