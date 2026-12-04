"""Explicit zero and USD word-scale claims must reach the report verdict."""

from __future__ import annotations

import json

import pytest

from src.tools.report_audit_tool import ReportAuditTool, extract_data_points


@pytest.mark.parametrize(
    "report,label",
    [
        ("| Metric | FY2024 |\n|---|---|\n| Liabilities | 0M |", "Liabilities · FY2024"),
        ("Payout ratio: 0%", "Payout ratio"),
    ],
)
def test_explicit_zero_is_extracted_and_checked(report: str, label: str) -> None:
    tool = ReportAuditTool()
    extracted = json.loads(tool.execute(command="extract", report_text=report, ratio=1))
    assert extracted["total_extracted"] == 1
    point = extracted["sample"][0]
    assert point["label"] == label
    assert point["reported_value"] == 0
    mismatch = json.loads(
        tool.execute(
            command="verdict",
            results=[{**point, "fetched_value": 10, "fetched_source": "fixed filing"}],
        )
    )
    assert mismatch["verdict"] == "FAIL"
    assert mismatch["fail_items"][0]["label"] == label
    match = json.loads(
        tool.execute(
            command="verdict",
            results=[{**point, "fetched_value": 0, "fetched_source": "fixed filing"}],
        )
    )
    assert match["verdict"] == "PASS"


@pytest.mark.parametrize("report", ["| Metric | Value |\n|---|---|\n| Range | 0–10% |", "Payout ratio: 0-10%", "| Metric | Value |\n|---|---|\n| Missing | N/A - 0 observations |"])
def test_zero_in_range_or_unavailable_cell_is_not_a_scalar(report: str) -> None:
    assert extract_data_points(report) == []


@pytest.mark.parametrize(
    "report,unit",
    [
        ("| Metric | FY2024 |\n|---|---|\n| Revenue | USD 96.22 billion |", "B"),
        ("Revenue: USD 96.22 billion", "B"),
        ("Revenue: usd 96.22 MILLION", "M"),
    ],
)
def test_explicit_usd_word_scale_is_preserved(report: str, unit: str) -> None:
    tool = ReportAuditTool()
    extracted = json.loads(tool.execute(command="extract", report_text=report, ratio=1))
    assert extracted["total_extracted"] == 1
    point = extracted["sample"][0]
    assert (point["reported_value"], point["unit"], point["currency"]) == (
        96.22,
        unit,
        "USD",
    )
    match = json.loads(tool.execute(command="verdict", results=[{**point, "fetched_value": 96.221, "fetched_source": "fixed USD filing"}]))
    assert match["verdict"] == "PASS"
    mismatch = json.loads(tool.execute(command="verdict", results=[{**point, "fetched_value": 96_221, "fetched_source": "wrong scale"}]))
    assert mismatch["verdict"] == "FAIL"


@pytest.mark.parametrize("table", [True, False])
def test_usd_prefix_keeps_loss_sign_and_same_filing_changes_verdict(table):
    tool = ReportAuditTool()
    for scale, expected in [("million", "FAIL"), ("billion", "PASS")]:
        amount = f"-USD 96.22 {scale}"
        report = (f"| Metric | FY24 |\n|---|---|\n| Loss | {amount} |"
                  if table else f"Loss: {amount}")
        point, = extract_data_points(report)
        assert point["reported_value"] == -96.22
        assert point["currency"] == "USD"
        evidence = -96_221_000_000 / {"M": 1e6, "B": 1e9}[point["unit"]]
        result = json.loads(tool.execute(command="verdict", results=[
            {**point, "fetched_value": evidence, "fetched_source": "fixed USD statement"}
        ]))
        assert result["verdict"] == expected


def test_non_usd_word_scale_keeps_existing_numeric_sample():
    point, = extract_data_points("Revenue: 96 million")
    assert (point["reported_value"], point["unit"]) == (96, "M")
    assert "currency" not in point


@pytest.mark.parametrize("cell", ["0 to 10%", "0–USD 10 million", "unavailable — 0 observations"])
def test_range_or_annotation_cannot_report_zero(cell):
    assert not extract_data_points(f"| Metric | FY24 |\n|---|---|\n| Profit | {cell} |")


def test_rounding_does_not_remove_a_distinct_zero_claim():
    points = extract_data_points("Payout ratio: 0.00004%\nPayout ratio: 0%")
    assert [p["reported_value"] for p in points] == [0.00004, 0]
