"""Selected SEC items keep the source identity, first receipt and full body."""

from copy import deepcopy

import pytest

from src.projects.thesis_case import write
from src.projects.sec_materials import filing_section


def test_item_import_is_complete_and_repeatable(store, project, monkeypatch):
    from backtest.loaders import sec_edgar_client as sec

    accession = "0000320193-25-000073"
    recent = dict(form=["10-Q"], accessionNumber=[accession], primaryDocument=["aapl.htm"],
                  filingDate=["2025-08-01"], acceptanceDateTime=["2025-08-01T10:00:42Z"])
    index = dict(cik="0000320193", tickers=["AAPL"], filings=dict(recent=recent))
    paragraphs = [f"Original supply-chain source paragraph {n} with an independent claim." for n in range(14)]
    html = "<h2>Item 1A. Risk Factors</h2>" + "".join(f"<p>{x}</p>" for x in paragraphs) + "<h2>Item 2. Other</h2><p>Excluded.</p>"
    from src.tools import _sec_filing_text as parser

    scans = []
    blocks = parser._blocks
    monkeypatch.setattr(parser, "_blocks", lambda text: scans.append(len(text)) or blocks(text))
    calls = []
    monkeypatch.setattr(sec, "cik_for", lambda _: "0000320193")
    monkeypatch.setattr(sec, "get_submissions", lambda _: deepcopy(index))
    monkeypatch.setattr(sec, "get_primary_document", lambda url: calls.append(url) or html)
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Source", instruments=["AAPL.US"], source="user")
    config = dict(schema="filing-section/v1", input=dict(subject="AAPL.US", sec_accession=accession, item="Item 1a"))
    saved = write(store, idea, config, "user")
    assert scans == [len(html)]
    doc = saved["document"]["input"]
    assert doc["excerpt"].splitlines() == paragraphs
    assert doc["complete"] and doc["section"] == "Item 1A"
    assert doc["available_at"] == recent["acceptanceDateTime"][0]
    assert calls == ["https://www.sec.gov/Archives/edgar/data/320193/000032019325000073/aapl.htm"]
    again = write(store, idea, config, "user")
    assert again["revision"] == saved["revision"] and not again["created"]
    html += "<p>Unrelated final item extension.</p>"
    assert write(store, idea, config, "user")["revision"] == saved["revision"]
    html = html.replace(paragraphs[3], "Changed selected source paragraph.")
    with pytest.raises(ValueError, match="differs from its saved original"):
        write(store, idea, config, "user")
    bad = dict(config["input"], excerpt="model replacement")
    with pytest.raises(ValueError, match="only subject"):
        filing_section(store, idea, bad)
    index["cik"] = "789019"
    with pytest.raises(ValueError, match="issuer differs"):
        filing_section(store, idea, config["input"])
    index["cik"] = "0000320193"
    index["tickers"] = ["MSFT"]
    with pytest.raises(ValueError, match="issuer differs"):
        filing_section(store, idea, config["input"])
    index["tickers"] = ["AAPL"]
    recent["accessionNumber"][0] = "0000320193-25-000079"
    with pytest.raises(ValueError, match="indexed issuer"):
        filing_section(store, idea, config["input"])
    with pytest.raises(ValueError, match="inside"):
        filing_section(store, idea, dict(config["input"], subject="MSFT.US"))
