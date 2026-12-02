"""Offline coverage for reading one SEC primary document through the filing tool."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from backtest.loaders import sec_edgar_client as client
from src.config.limits import TOOL_RESULT_LIMIT
from src.tools import sec_filings_tool as tool
from src.tools._sec_filing_text import extract_excerpts

ACCESSION = "0000320193-23-000106"
URL = "https://www.sec.gov/Archives/edgar/data/320193/000032019323000106/aapl-20230930.htm"
HTML = (Path(__file__).parent / "fixtures/sec_edgar/primary_document.htm").read_text()


@pytest.fixture
def index(monkeypatch):
    # Put the selected accession beyond the normal 40-row listing, and use
    # an earlier unrelated row so selection cannot silently fall back to it.
    rows = {
        "form": ["8-K"] * 41 + ["10-K"],
        "accessionNumber": [f"0000320193-23-{i:06}" for i in range(41)] + [ACCESSION],
        "primaryDocument": ["other.htm"] * 41 + ["aapl-20230930.htm"],
        "filingDate": ["2023-11-08"] * 41 + ["2023-11-03"],
    }
    monkeypatch.setattr(tool, "cik_for", lambda ticker: "0000320193")
    monkeypatch.setattr(
        tool, "get_submissions", lambda cik: {"filings": {"recent": rows}}
    )
    return rows


def test_tool_selects_exact_filing_and_reads_body_in_order(index):
    with patch.object(tool, "get_primary_document", return_value=HTML) as fetch:
        result = json.loads(
            tool.SecFilingsTool().execute(
                ticker="AAPL", accession_number=ACCESSION, item="Item 1a"
            )
        )
    fetch.assert_called_once_with(URL)
    assert result["ok"]
    assert result["data"] == {
        "ticker": "AAPL",
        "cik": "0000320193",
        "item": "1A",
        "filing": {
            "form": "10-K",
            "filing_date": "2023-11-03",
            "accession_number": ACCESSION,
            "document_url": URL,
        },
        "excerpts": [
            {
                "heading": "Item 1A. Risk Factors",
                "text": "A delayed shipment affected operating revenue.",
            },
            {
                "heading": "Liquidity",
                "text": "Credit terms & cash collections changed.",
            },
        ],
        "truncated": False,
    }


def test_output_is_bounded_and_discloses_truncation(index):
    html = "<p>" + '"\\' * 2000 + "</p>" + "<p>later passage</p>" * 6
    with patch.object(tool, "get_primary_document", return_value=html):
        raw = tool.SecFilingsTool().execute(ticker="AAPL", accession_number=ACCESSION)
    assert len(raw) <= TOOL_RESULT_LIMIT
    data = json.loads(raw)["data"]
    assert data["truncated"]
    assert len(data["excerpts"]) == 4
    assert len(data["excerpts"][0]["text"]) == 700


def test_footer_and_bold_div_subheading_do_not_consume_excerpt_slots(index):
    html = """
        <h2>Item 1A. Risk Factors</h2>
        <p>First disclosure.</p><p>Second disclosure.</p>
        <div>Example Corp. | 2026 Form 10-K | 5</div>
        <div><span style="font-weight:700">Macroeconomic and Industry Risks</span></div>
        <p>Orders may decline.</p>
        <div>Example Corp. | 2026 Form 10-K | 6</div>
        <p>Credit costs may rise.</p>
        <h2>Item 1B. Staff Comments</h2><p>Later item.</p>
    """
    with patch.object(tool, "get_primary_document", return_value=html):
        result = json.loads(
            tool.SecFilingsTool().execute(
                ticker="AAPL", accession_number=ACCESSION, item="1A"
            )
        )
    assert result["ok"]
    assert [(e["heading"], e["text"]) for e in result["data"]["excerpts"]] == [
        ("Item 1A. Risk Factors", "First disclosure."),
        ("Item 1A. Risk Factors", "Second disclosure."),
        ("Macroeconomic and Industry Risks", "Orders may decline."),
        ("Macroeconomic and Industry Risks", "Credit costs may rise."),
    ]
    assert not result["data"]["truncated"]


@pytest.mark.parametrize("item", [None, "1A"])
def test_document_offsets_recover_every_word_and_stop_at_the_end(index, item):
    words = [f"exposure{i}" for i in range(250)]
    paragraph = " ".join(words) + "."
    html = f"<h2>Item 1A. Risk Factors</h2><p>{paragraph}</p><p>Last disclosure.</p>"
    html += "<h2>Item 1B. Staff Comments</h2><p>Later item.</p>"
    expected = paragraph + " Last disclosure." + ("" if item else " Later item.")
    params = {"ticker": "AAPL", "accession_number": ACCESSION, "item": item, "limit": 2}
    agent_tool = tool.SecFilingsTool()
    texts = []
    offset = 0
    totals = set()
    with patch.object(tool, "get_primary_document", return_value=html):
        while True:
            result = json.loads(agent_tool.execute(**params, offset=offset))
            assert result["ok"]
            records = result["data"]["excerpts"]
            paging = result["paging"]
            totals.add(paging["total"])
            assert len(totals) == 1
            assert paging["offset"] == offset
            assert paging["returned"] == len(records)
            assert 0 < len(records) <= 2
            assert all(len(entry["text"]) <= 700 for entry in records)
            assert result["data"]["truncated"] is (not paging["complete"])
            texts.extend(entry["text"] for entry in records)
            if paging["complete"]:
                assert paging["next_offset"] is None
                break
            assert paging["next_offset"] == offset + len(records)
            assert paging["next_offset"] < paging["total"]
            offset = paging["next_offset"]
        assert totals == {len(texts)}
        assert " ".join(texts) == expected
        empty = json.loads(agent_tool.execute(**params, offset=len(texts) + 1))
        assert empty["ok"] and empty["data"]["excerpts"] == []
        assert empty["paging"]["complete"] and empty["paging"]["next_offset"] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"accession_number": "not-an-accession"},
        {"item": "1A"},
        {"accession_number": ACCESSION, "item": "any section"},
        {"accession_number": ACCESSION, "metric": "Revenues"},
        {"accession_number": ACCESSION, "offset": "unknown"},
        {"accession_number": "1111111111-23-000000"},
        {"accession_number": ACCESSION, "form": "10-Q"},
    ],
)
def test_invalid_or_unmatched_selection_never_fetches_a_document(index, kwargs):
    with patch.object(tool, "get_primary_document") as fetch:
        assert not json.loads(tool.SecFilingsTool().execute(ticker="AAPL", **kwargs))[
            "ok"
        ]
    fetch.assert_not_called()


def test_missing_document_or_text_is_explicit_and_preserves_citation(index):
    with patch.object(
        tool, "get_primary_document", return_value="<ix:hidden>only fact</ix:hidden>"
    ) as fetch:
        result = json.loads(
            tool.SecFilingsTool().execute(ticker="AAPL", accession_number=ACCESSION)
        )
        assert not result["ok"] and "no readable" in result["error"]
        assert result["data"]["filing"]["document_url"] == URL
        index["primaryDocument"][-1] = ""
        result = json.loads(
            tool.SecFilingsTool().execute(ticker="AAPL", accession_number=ACCESSION)
        )
        assert not result["ok"] and "no primary document" in result["error"]
    fetch.assert_called_once()


def test_missing_item_does_not_silently_return_the_cover():
    with pytest.raises(ValueError, match="Could not locate Item 7"):
        extract_excerpts(HTML, "7")


def test_short_disclosures_and_unpunctuated_list_and_table_entries_remain_body_text():
    html = (
        "<h2>Item 1A. Risks</h2><div>Funding and Cash</div><p>None</p>"
        "<ul><li>Credit facilities</li></ul><table><tr><td>Net cash</td><td>42</td></tr></table>"
    )
    page = extract_excerpts(html, "1A")
    assert [e["text"] for e in page["excerpts"]] == [
        "None",
        "Credit facilities",
        "Net cash 42",
    ]
    assert {e["heading"] for e in page["excerpts"]} == {"Funding and Cash"}


def test_long_unbroken_text_can_be_reassembled_across_pages():
    text = "x" * 2817
    html = f"<p>{text}</p>"
    first = extract_excerpts(html)
    last = extract_excerpts(html, offset=first["paging"]["next_offset"])
    assert last["paging"]["complete"]
    assert "".join(e["text"] for e in first["excerpts"] + last["excerpts"]) == text


def test_near_limit_paragraph_breaks_between_sentences():
    first = "Earlier " + "orders " * 48 + "declined."
    second = "Later " + "deliveries " * 31 + "recovered in the future."
    paragraph = f"{first} {second}"
    assert 700 < len(paragraph) < 740
    page = extract_excerpts(f"<p>{paragraph}</p>")
    assert [e["text"] for e in page["excerpts"]] == [first, second]


def test_unlinked_contents_row_and_inline_item_reference_are_not_body_headings():
    html = (
        "<table><tr><td><div>Item 1A.</div></td><td>Risk Factors</td><td>12</td></tr></table>"
        "<p>Cover.</p><h2>Item 1A. Risk Factors</h2>"
        "<p>Item 7 of this report provides more detail.</p><p>Actual exposure.</p>"
        "<h2>Item 1B. Staff Comments</h2><p>Later.</p>"
    )
    result = extract_excerpts(html, "1A")
    assert [e["text"] for e in result["excerpts"]] == [
        "Item 7 of this report provides more detail.",
        "Actual exposure.",
    ]


@pytest.fixture
def earnings_8k():
    return (
        "<h2>Item 2.02 Results of Operations and Financial Condition.</h2>"
        "<p>Revenue increased.</p>"
        "<p>Item 9.01 of this report lists the related exhibit.</p>"
        "<p>Operating income also increased.</p>"
        "<h2>Item 9.01. Financial Statements and Exhibits.</h2><p>Exhibit 99.1.</p>"
    )


def test_8k_decimal_item_reference_keeps_the_current_section_pageable(earnings_8k):
    first = extract_excerpts(earnings_8k, "2.02", limit=2)
    assert [e["text"] for e in first["excerpts"]] == [
        "Revenue increased.",
        "Item 9.01 of this report lists the related exhibit.",
    ]
    assert first["paging"]["total"] == 3
    assert not first["paging"]["complete"]
    next_offset = first["paging"]["next_offset"]
    assert next_offset == 2
    last = extract_excerpts(earnings_8k, "2.02", offset=next_offset, limit=2)
    assert [e["text"] for e in last["excerpts"]] == ["Operating income also increased."]
    assert last["paging"]["complete"]
    assert last["paging"]["next_offset"] is None


def test_8k_cross_reference_does_not_create_an_integer_item(earnings_8k):
    with pytest.raises(
        ValueError, match="Could not locate Item 9 in the primary document"
    ):
        extract_excerpts(earnings_8k, "9")
    exhibits = extract_excerpts(earnings_8k, "9.01")
    assert exhibits["excerpts"] == [
        {
            "heading": "Item 9.01. Financial Statements and Exhibits.",
            "text": "Exhibit 99.1.",
        }
    ]


def test_missing_date_does_not_produce_an_uncitable_excerpt(index):
    index["filingDate"][-1] = ""
    with patch.object(tool, "get_primary_document") as fetch:
        result = json.loads(
            tool.SecFilingsTool().execute(ticker="AAPL", accession_number=ACCESSION)
        )
    assert not result["ok"] and "filing date" in result["error"]
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        URL.replace("www.sec.gov", "example.org"),
        URL.replace("/Archives/edgar/data/", "/files/"),
        URL.replace("aapl-20230930.htm", "../other.htm"),
        URL.replace("aapl-20230930.htm", "%2e%2e/other.htm"),
        URL.replace(".htm", ".pdf"),
    ],
)
def test_only_official_archive_html_is_requested(url):
    with (
        patch.object(client, "throttled_get") as get,
        pytest.raises(ValueError, match="SEC Archives"),
    ):
        client.get_primary_document(url)
    get.assert_not_called()


@pytest.fixture
def response(monkeypatch):
    response = MagicMock(spec=requests.Response)
    response.__enter__.return_value = response
    response.status_code = 200
    response.headers = {"Content-Type": "text/html"}
    response.iter_content.return_value = [b"<p>filing ", b"text</p>"]
    get = MagicMock(return_value=response)
    monkeypatch.setattr(client, "throttled_get", get)
    return response, get


def test_download_uses_the_shared_sec_policy_and_closes_the_stream(response):
    stream, get = response
    assert client.get_primary_document(URL) == "<p>filing text</p>"
    get.assert_called_once_with(
        URL,
        host_key="sec",
        min_interval=client._min_interval(),
        headers={
            "User-Agent": client._user_agent(),
            "Accept": "text/html, application/xhtml+xml",
        },
        allow_redirects=False,
        stream=True,
    )
    stream.__exit__.assert_called_once()


def test_redirect_and_non_html_are_rejected_before_reading_the_body(response):
    stream, _ = response
    stream.status_code = 302
    with pytest.raises(ValueError, match="redirect"):
        client.get_primary_document(URL)
    stream.status_code = 200
    stream.headers = {"Content-Type": "application/pdf"}
    with pytest.raises(ValueError, match="did not return HTML"):
        client.get_primary_document(URL)
    stream.iter_content.assert_not_called()


def test_download_limit_applies_to_the_streamed_body(response, monkeypatch):
    stream, _ = response
    monkeypatch.setattr(client, "_MAX_DOCUMENT_BYTES", 10)
    with pytest.raises(ValueError, match="download limit"):
        client.get_primary_document(URL)
    stream.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "signature_heading",
    ["<h2>SIGNATURES</h2>", "<table><tr><td>Signature</td></tr></table>", ""],
)
def test_selected_last_item_ends_before_the_signing_attestation(signature_heading):
    attestation = (
        "Pursuant to the requirements of the Securities Exchange Act of 1934, as amended, "
        "the registrant has duly caused this report to be signed on its behalf."
    )
    html = (
        "<h2>Item 9.01. Financial Statements and Exhibits</h2>"
        "<p>Exhibit 10.1.</p><p>Exhibit 104.</p>"
        f"{signature_heading}<p>{attestation}</p><p>Signed by the controller.</p>"
    )
    first = extract_excerpts(html, "9.01", limit=1)
    assert first["paging"]["total"] == 2
    second = extract_excerpts(
        html, "9.01", offset=first["paging"]["next_offset"], limit=1
    )
    assert [r["text"] for r in second["excerpts"]] == ["Exhibit 104."]
    assert second["paging"]["complete"]
    entire = extract_excerpts(html)
    last = extract_excerpts(html, offset=entire["paging"]["total"] - 2)
    assert [r["text"] for r in last["excerpts"]] == [
        attestation,
        "Signed by the controller.",
    ]


def test_signatures_subheading_and_ordinary_exchange_act_prose_stay_in_item():
    body = (
        "Pursuant to the requirements of the Securities Exchange Act of 1934, "
        "the company maintains a register of electronic signatures."
    )
    html = f"<h2>Item 1. Business</h2><h3>Signatures</h3><p>{body}</p>"
    assert extract_excerpts(html, "1")["excerpts"] == [
        {"heading": "Signatures", "text": body}
    ]


@pytest.mark.parametrize(
    "heading", ["ITEM 9.01(d). Exhibits", "Item 9.01 (D) Exhibits"]
)
def test_parent_item_reads_subpart_exhibits_but_keeps_prose_references(heading):
    reference = "Item 9.01(d) of this report lists the accompanying exhibits."
    press_release = "Exhibit 99.1 Press Release Dated November 22, 2024"
    cover_page = "Exhibit 104 Cover Page Interactive Data File"
    html = (
        f"<h2>ITEM 2.02. Results of Operations</h2><p>{reference}</p>"
        f"<div>{heading}</div><div>{press_release}</div><div>{cover_page}</div>"
    )
    assert [r["text"] for r in extract_excerpts(html, "2.02")["excerpts"]] == [
        reference
    ]
    assert extract_excerpts(html, "9.01")["excerpts"] == [
        {"heading": heading, "text": press_release},
        {"heading": heading, "text": cover_page},
    ]
    with pytest.raises(
        ValueError, match="Could not locate Item 9 in the primary document"
    ):
        extract_excerpts(html, "9")
