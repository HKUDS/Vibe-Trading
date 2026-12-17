"""Telegram markdown tables must keep empty leading/trailing columns."""

from __future__ import annotations

import html

pytest_plugins = ["tests.telegram_support"]


def test_render_table_box_keeps_trailing_empty_column(telegram_adapter) -> None:
    rendered = telegram_adapter._markdown_to_telegram_html(
        "\n".join([
            "|Name|Qty||",
            "|---|---|---|",
            "|a|1||",
            "|b|2||",
        ])
    )
    assert rendered.startswith("<pre><code>") and rendered.endswith("</code></pre>")
    box = html.unescape(rendered.removeprefix("<pre><code>").removesuffix("</code></pre>"))
    rule = box.split("\n")[1]
    assert rule.count("  ") == 2


def test_render_table_box_keeps_leading_empty_header_with_row_labels(telegram_adapter) -> None:
    rendered = telegram_adapter._markdown_to_telegram_html(
        "\n".join([
            "||Name|Qty|",
            "|---|---|---|",
            "|row1|a|1|",
            "|row2|b|2|",
        ])
    )
    assert rendered.startswith("<pre><code>") and rendered.endswith("</code></pre>")
    box = html.unescape(rendered.removeprefix("<pre><code>").removesuffix("</code></pre>"))
    header, _rule, data_row = box.split("\n")[:3]
    assert data_row.startswith("row1")
    # Empty leading header must keep Name aligned over the second data cell.
    assert header.index("Name") == data_row.index("a")
    assert "1" in data_row
