"""Research can begin from a claim or fact anomaly without constructing a DCF."""
from copy import deepcopy

import pytest

from src.projects.thesis_case import write
from .test_thesis_case import FIRST, SECOND, filing, thesis


def test_research_only_plan_keeps_missing_evidence_deferred(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Research", instruments=["DEMO"], source="user")
    source = dict(instrument="DEMO", as_of=FIRST, claim="Pricing holds", alternative="Mix improved", facts=[], window=[])
    config = dict(schema="research-inquiry/v1", input=dict(action="plan",baseline=source,expectations=[],dependencies=[]))
    rec = write(store,idea,config,"user")
    assert rec["document"]["result"]["status"] == "deferred"
    assert rec["document"]["result"]["baseline"]["claim"] == source["claim"]
    assert [n.schema for n in store.list_notes(project.project_id)] == ["research-inquiry/v1"]
    both = dict(config["input"],case_ref="not-a-case")
    with pytest.raises(ValueError,match="choose one"):
        write(store,idea,dict(schema="research-inquiry/v1",input=both),"user")


def test_baseline_errors_distinguish_dates_clocks_and_ratios(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Dates", instruments=["DEMO"], source="user")
    baseline = dict(instrument="DEMO", as_of=FIRST, claim="Demand", alternative="Mix", facts=[],
                    window=[dict(start="2027-01-01", end="2027-03-31", due="2027-05-31T23:59:59+08:00")])
    prediction = dict(metric="revenue_growth", material="Quarterly report", claim=.18, alternative=.10,
                      tolerance=.01, scope="consolidated", definition="GAAP")
    def submit(b, p=prediction):
        return write(store, idea, dict(schema="research-inquiry/v1", input=dict(
            action="plan", baseline=b, expectations=[p], dependencies=[])), "user")
    for key, value, error in (("as_of", "2026-12-27", "baseline.as_of"),):
        with pytest.raises(ValueError, match=error):
            submit(dict(baseline, **{key:value}))
    bad = deepcopy(baseline)
    bad["window"][0]["start"] = "2027-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="require dates only"):
        submit(bad)
    bad = deepcopy(baseline)
    bad["window"][0]["due"] = "2027-05-31"
    with pytest.raises(ValueError, match="window.due requires an ISO timestamp"):
        submit(bad)
    with pytest.raises(ValueError, match="18%=0.18"):
        submit(baseline, dict(prediction, claim=18, alternative=10, tolerance=1))
    result = submit(baseline)["document"]["result"]
    assert result["tests"][0]["claim"] == .18 and result["tests"][0]["tolerance"] == .01


def test_research_anomaly_evidence_updates_and_scenarios_keep_original_facts(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Pricing", instruments=["DEMO"], source="user")
    def save(cfg):return write(store,idea,cfg,"user")
    def step(action,**values):return save(dict(schema="research-inquiry/v1",input=dict(action=action,**values)))
    cfg = filing()
    cfg["input"]["facts"].append(dict(cfg["input"]["facts"][0],metric="gross_margin",currency=None,unit="%",value=42))
    first = save(cfg)["revision"]
    frozen = store.get_revision(first).content
    baseline = dict(instrument="DEMO",as_of=FIRST,claim="Pricing holds",alternative="Inputs improved",facts=[first],
                    window=thesis(first)["test"]["window"])
    dep = dict(statement="Pricing",revision=first,metric="gross_margin",period="2024-12-31",scope="consolidated")
    prediction = dict(metric="gross_margin",material="Next quarterly report",scope="consolidated",definition="GAAP",
                      claim=.42,alternative=.39,tolerance=.005)
    planned = step("plan",baseline=baseline,anomaly=dep,
                   dependencies=[dict(dep,statement="Volume",metric="revenue")],expectations=[prediction])
    assert planned["document"]["result"]["status"] == "planned"
    assert planned["document"]["result"]["anomaly"]["value"] == .42
    incoming = save(filing(SECOND,[39,39],1100))["revision"]
    result = step("evaluate",plan=planned["revision"],observations=[incoming],as_of=SECOND)
    assessed = result["document"]["result"]
    assert assessed["outcome"] == "alternative" and assessed["historical"]
    assert assessed["case_ref"] == "" and assessed["observations"] == [incoming]
    assert [r["status"] for r in assessed["dependencies"]] == ["review","preserved"]
    assert assessed["dependencies"][1]["new_period"] == [incoming]
    assert assessed["affected"] == ["Volume"]
    scenario = step("scenario",assessment=result["revision"],kind="assumption",field="gross_margin",value=.44,rationale="Local contrast")
    value = scenario["document"]["result"]
    assert value["simulated"] and value["after"] == .44 and value["gaps"] == ["no_valuation_model"]
    assert "per_share" not in value
    scope = step("scenario",assessment=result["revision"],kind="scope",field="scope",value="division",rationale="Uncovered scope")
    assert scope["document"]["result"]["outcome"] == "unknown"
    assert store.get_revision(first).content == frozen
    with pytest.raises(ValueError,match="without review"):
        step("evaluate",plan=planned["revision"],review="foreign",observations=[incoming],as_of=SECOND)
    with pytest.raises(ValueError,match="current or historical cutoff"):
        step("plan",baseline=dict(baseline,as_of="2099-01-01T00:00:00Z"),dependencies=[],expectations=[])


def test_public_replay_preserves_cutoffs_and_derives_one_filing_ratio(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Evidence", instruments=["DEMO"], source="user")

    def step(action, **data):
        return write(store, idea, dict(schema="research-inquiry/v1", input=dict(action=action, **data)), "user")

    cfg = filing()
    cfg["input"]["sources"][0]["retrieved_at"] = SECOND
    cfg["input"]["facts"][0]["definition"] = "us-gaap:Revenues"
    first = write(store, idea, cfg, "user")["revision"]
    baseline = dict(instrument="DEMO", as_of=FIRST, claim="Mix", alternative="Costs", facts=[first],
                    window=[dict(start="2025-04-01", end="2025-06-30", due="2025-08-31T16:00:00Z")])
    dep = dict(statement="Demand", revision=first, metric="revenue", period="2024-12-31", scope="consolidated")
    forecast = dict(metric="gross_margin", material="US GAAP", scope="consolidated",
                    definition="gross_profit/revenue", claim=.42, alternative=.39, tolerance=.005)
    with pytest.raises(ValueError, match="visible verified"):
        step("plan", baseline=baseline, dependencies=[dep], expectations=[forecast])
    plan = step("plan", baseline=dict(baseline, reconstruction=True),
                dependencies=[dep], expectations=[forecast])["revision"]
    cfg = filing("2025-08-01T13:00:00Z")
    cfg["input"]["sources"][0]["retrieved_at"] = SECOND
    sales = cfg["input"]["facts"][0]
    sales.update(period_start="2025-04-01", period_end="2025-06-30", definition="us-gaap:Revenues")
    profit = dict(sales, metric="gross_profit", definition="us-gaap:GrossProfit", value=420)
    cfg["input"]["facts"].append(profit)

    def observe(cutoff):
        ref = write(store, idea, cfg, "user")["revision"]
        return step("evaluate", plan=plan, observations=[ref], as_of=cutoff)

    assert observe("2025-08-01T12:59:59Z")["document"]["result"]["rows"][0]["issue"] == "pending"
    result = observe("2025-08-01T13:00:00Z")
    actual = result["document"]["result"]
    assert actual["historical"] and actual["outcome"] == "claim" and actual["mean"] == .42
    assert "420000" in actual["rows"][0]["calculation"]
    assert actual["dependencies"][0]["status"] == "preserved" and actual["dependencies"][0]["new_period"]
    scenario = step("scenario", assessment=result["revision"], kind="fact", field="gross_margin",
                    value=.39, rationale="Change the outcome only")["document"]["result"]
    assert scenario["outcome"] == "alternative" and scenario["rows"][0]["calculation"] is None
    profit["currency"] = "EUR"
    assert observe(SECOND)["document"]["result"]["outcome"] == "unknown"
