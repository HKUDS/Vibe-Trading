"""Structured SEC observations, pre-announcement availability and version pinning."""

import json
import pytest
from src.projects.sec_evidence import filing_facts
from src.projects.thesis_case import write
from src.projects.panel import resolve, ordered_fields, contract, field_checksum
from src.projects.panel_trial import program
from src.tools.research_fields import revision_summary
from .test_research_panel import sample, strategy


def test_pinned_disclosure(store, project, monkeypatch):
    from backtest.loaders import sec_edgar_client as sec

    st = strategy(store, project)
    pin = "0000123456-26-000001"
    recent = dict(form=["10-Q"], accessionNumber=[pin], primaryDocument=["demo.htm"],
                  reportDate=["2026-06-30"], acceptanceDateTime=["2026-09-08T15:30:00Z"])
    point = dict(accn=pin, form="10-Q", start="2026-04-01", end="2026-06-30", val=50)
    revenue = [point, dict(point, accn="other", val=500), dict(point, start="2026-01-01", val=70)]
    cfo = [dict(point, start="2026-01-01", val=12)]
    concepts = {"Revenues": {"units": {"USD": revenue}}, "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo}}}
    monkeypatch.setattr(sec, "cik_for", lambda _: "0000123456")
    monkeypatch.setattr(sec, "get_submissions", lambda _: dict(filings=dict(recent=recent)))
    monkeypatch.setattr(sec, "get_company_facts", lambda _: dict(cik=123456, facts={"us-gaap": concepts}))
    payload = dict(subject="DEMO.US", sec_accession=pin)
    facts = filing_facts(payload, st.instruments)
    assert [(v["metric"], v["value"]) for v in facts["facts"]] == [("revenue", 50), ("operating_cash_flow_ytd", 12)]
    cumulative = filing_facts(dict(payload, cumulative_income=True), st.instruments)
    assert [(v["metric"], v["value"]) for v in cumulative["facts"]] == [
        ("revenue", 50), ("revenue_ytd", 70), ("operating_cash_flow_ytd", 12)]
    ytd = next(v for v in cumulative["facts"] if v["metric"] == "revenue_ytd")
    assert ytd["period_start"] == "2026-01-01" and ytd["period_end"] == "2026-06-30"
    with pytest.raises(ValueError, match="cumulative_income must"):
        filing_facts(dict(payload, cumulative_income=1), st.instruments)
    assert facts["sources"][0]["available_at"] == recent["acceptanceDateTime"][0]
    ref = write(store, st, dict(schema="financial-facts/v1", input=facts, as_of=facts["sources"][0]["retrieved_at"]), "user")
    records = [r for r in sample() if r["kind"] != "fundamental"]
    from .test_research_panel import put
    part = put(store, st, "panel-part", records=records)
    panel = put(store, st, "history-panel", source="test", metric="revenue", metrics={"operating_cash_flow_ytd": "USD"},
                parts=[part], units=dict(fundamental="USD", estimate="USD", event="flag"), revisions=[ref["revision"]],
                clock="published", membership="historical")
    _, rows = resolve(store, st, panel)
    assert rows[0]["fundamental"] is None and rows[0]["operating_cash_flow_ytd"] is None
    assert rows[1]["fundamental"] == 50 and rows[1]["operating_cash_flow_ytd"] == 12
    with pytest.raises(ValueError, match="outside"):
        filing_facts(payload, ["OTHER.US"])
    amendment = "0000123456-26-000002"
    changes = dict(form="10-Q/A", accessionNumber=amendment, primaryDocument="restated.htm",
                   reportDate="2026-06-30", acceptanceDateTime="2026-09-10T15:30:00Z")
    for key, value in changes.items():
        recent[key].append(value)
    revenue.extend([dict(point, form="10-Q/A", accn=amendment, val=46),
                    dict(point, form="10-Q", accn=amendment, val=500)])
    corrected = filing_facts(dict(payload, sec_accession=amendment), st.instruments)
    assert corrected["sources"][0]["form"] == "10-Q/A"
    assert corrected["sources"][0]["available_at"] == changes["acceptanceDateTime"]
    assert [(r["metric"], r["value"]) for r in corrected["facts"]] == [("revenue", 46)]
    assert filing_facts(payload, st.instruments)["facts"][0]["value"] == 50
    revenue.append(dict(point, val=88))
    with pytest.raises(ValueError, match="ambiguous"):
        filing_facts(payload, st.instruments)
    recent["form"][0] = "8-K"
    with pytest.raises(ValueError, match="10-Q"):
        filing_facts(payload, st.instruments)


def test_extended_inputs_are_bound_and_not_executable():
    fields = ordered_fields(["cfo"])
    values = {"DEMO.US": {"2026-03-31": [1.0] * len(fields)}}
    spec = dict(schema="history-panel/v1", fields=fields, values=values, version="a" * 64,
                checksum=field_checksum(fields, values))
    cfg = dict(research_panel=spec, codes=["DEMO.US"], cash_execution={})
    assert contract(cfg)["fields"][-1] == "cfo"
    spec["fields"][-1] = "income"
    with pytest.raises(ValueError, match="checksum"):
        contract(cfg)
    with pytest.raises(ValueError, match="identifiers"):
        program(dict(tests=[dict(metric="a.b", op="gt", value=1)], weight=.5, cadence="daily"))


def test_filing_points_and_diluted_shares_preserve_units_and_scope(monkeypatch):
    from backtest.loaders import sec_edgar_client as sec

    accession = "0000123456-26-000001"
    end = "2026-06-30"
    recent = dict(form=["10-Q"], accessionNumber=[accession], primaryDocument=["demo.htm"],
                  reportDate=[end], acceptanceDateTime=["2026-08-01T15:30:00Z"])
    point = dict(accn=accession, form="10-Q", end=end, val=100)
    def concept(unit, rows):return dict(units={unit:rows})
    data = dict(cik=123456, facts={"us-gaap":{
        "Revenues":concept("USD", [dict(point,start="2026-04-01")]),
        "CashAndCashEquivalentsAtCarryingValue":concept("USD", [dict(point,val=28),dict(point,accn="other",val=999)]),
        "LongTermDebtCurrent":concept("USD", [dict(point,val=3)]),
        "LongTermDebtNoncurrent":concept("USD", [dict(point,val=40)]),
        "LongTermDebt":concept("USD", [dict(point,val=43)]),
        "WeightedAverageNumberOfDilutedSharesOutstanding":concept("shares", [
            dict(point,start="2026-01-01",val=75),dict(point,start="2026-04-01",val=74)]),
    }})
    monkeypatch.setattr(sec,"cik_for",lambda _:"0000123456")
    monkeypatch.setattr(sec,"get_submissions",lambda _:dict(filings=dict(recent=recent)))
    monkeypatch.setattr(sec,"get_company_facts",lambda _:data)
    output = filing_facts(dict(subject="DEMO.US",sec_accession=accession),["DEMO.US"])
    values = {v["metric"]:v for v in output["facts"]}
    assert (values["cash"]["period_kind"],values["cash"]["as_of_date"],values["cash"]["value"]) == ("instant",end,28)
    assert values["current_debt"]["value"] == 3 and values["long_debt"]["value"] == 40
    assert values["long_term_debt_total"]["value"] == 43
    assert "short_debt" not in values
    shares = values["diluted_shares"]
    assert (shares["value"],shares["unit"],shares["currency"],shares["period_start"]) == (74,"shares",None,"2026-04-01")
    data["facts"]["us-gaap"]["CashAndCashEquivalentsAtCarryingValue"]["units"]["USD"].append(dict(point,val=99))
    with pytest.raises(ValueError,match="ambiguous cash"):
        filing_facts(dict(subject="DEMO.US",sec_accession=accession),["DEMO.US"])


def test_basket_summary_window():
    rows = [dict(day=str(i), fills=[{}], fee=.25, cash=i, target={"A": 0.5}, inputs="f" * 200) for i in range(30)]
    note = dict(schema="basket-replay/v1", revision="r", document=dict(input={}, result=dict(rows=rows, count=60)))
    result = revision_summary(note)
    assert result["latest"]["cash"] == 29 and result["stored_window"]["rows"] == 30
    assert result["stored_window"]["fees"] == 7.5 and result["document"]["result"]["count"] == 60
    assert len(json.dumps(result)) < 2000
