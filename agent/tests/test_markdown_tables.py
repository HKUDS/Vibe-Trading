"""Regression tests for plain-text Markdown table separator detection."""

from __future__ import annotations

from src.utils.markdown_tables import render_plain_table


def test_blank_and_partial_rows_are_not_separators() -> None:
    for lines in (
        ["| Ticker | Price |", "|  |  |", "| AAPL | 190 |"],
        ["| Ticker | Note |", "| --- |  |", "| AAPL | ok |"],
        ["| A | B |", "| |"],
        ["| A | B |", "| : | : |"],
        ["| Ticker | Price |", "| AAPL | 190 |"],
    ):
        assert render_plain_table(lines) == "\n".join(lines)


def test_blank_row_is_preserved_in_valid_table() -> None:
    lines = [
        "| Ticker | Price |",
        "| --- | --- |",
        "|  |  |",
        "| AAPL | 190 |",
    ]
    rendered = render_plain_table(lines).split("\n")
    assert len(rendered) == 4
    assert rendered[0].startswith("Ticker")
    assert rendered[1].startswith("─")
    assert rendered[2].strip() == ""
    assert rendered[3].startswith("AAPL")


def test_formatted_dash_data_cells_are_preserved() -> None:
    lines = [
        "| Ticker | Placeholder |",
        "| --- | --- |",
        "| `---` | **---** |",
    ]
    rendered = render_plain_table(lines).split("\n")
    assert len(rendered) == 3
    assert rendered[2].split() == ["---", "---"]


def test_alignment_markers_and_empty_edge_columns_still_render() -> None:
    lines = [
        "|Name|Qty||",
        "|:---|:---:|---:|",
        "|a|1||",
    ]
    rendered = render_plain_table(lines).split("\n")
    assert len(rendered) == 3
    assert rendered[1].count("  ") == 2
    assert rendered[2].startswith("a")
