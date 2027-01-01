"""Offline filings, revisions and the synthetic 2026-12-25 valuation example."""

import pytest

from src.projects.thesis_case import CASE, FACTS, REVIEW, research, write

FIRST = "2025-02-28T12:00:00Z"
SECOND = "2025-10-30T12:00:00Z"


def filing(at=FIRST, values=(), revenue=1000, currency="USD", scale="thousands"):
    def fact(name, value, start, end, unit, money=None):
        return dict(
            metric=name,
            definition="GAAP",
            scope="consolidated",
            period_kind="duration",
            period_start=start,
            period_end=end,
            value=value,
            unit=unit,
            currency=money,
            verification_status="verified",
            source_id="annual",
            source_section="Income statement",
        )

    sources = [
        dict(
            id="annual",
            url="https://example.org/annual",
            available_at=at,
            retrieved_at=at,
            method="manual",
            excerpt="Renewal pricing held. Discounts rose.",
        )
    ]
    facts = [fact("revenue", revenue, "2024-01-01", "2024-12-31", scale, currency)]
    for i, val in enumerate(values):
        facts.append(fact("gross_margin", val, ["2025-04-01", "2025-07-01"][i], ["2025-06-30", "2025-09-30"][i], "%"))
    return dict(schema=FACTS, as_of=at, input=dict(schema_version=FACTS, subject="DEMO", sources=sources, facts=facts))


def thesis(ref):
    opening = dict(
        revenue=1000,
        cash=200,
        net_working_capital=150,
        ppe=800,
        revolver_balance=300,
        paid_in_capital=500,
        retained_earnings=350,
    )
    drivers = dict(
        revenue_growth=[0.10, 0.08, 0.05],
        opex_pct_revenue=[0.20, 0.19, 0.18],
        capex_pct_revenue=[0.05, 0.05, 0.04],
        nwc_pct_revenue=[0.15, 0.15, 0.14],
        tax_rate=[0.25] * 3,
        dividend_payout_ratio=[0.30] * 3,
        depreciation_amortization=[60, 65, 68],
        interest_rate=[0.06] * 3,
        minimum_cash=[200] * 3,
    )
    dcf = dict(
        minority_interest=0,
        preferred_equity=0,
        associate_investments=0,
        diluted_shares=100,
        risk_free_rate=0.04,
        beta=1.2,
        equity_risk_premium=0.05,
        size_premium=0.01,
        country_risk_premium=0,
        pretax_cost_of_debt=0.06,
        target_equity_weight=0.7,
        target_debt_weight=0.3,
        terminal_growth=0.03,
        exit_multiple=8.0,
    )
    return dict(
        instrument="DEMO",
        as_of=FIRST,
        valuation_date="2024-12-31",
        currency="USD",
        scale="thousands",
        claim="Switching costs protect margins",
        alternative="Inputs got cheaper",
        evidence_refs=[
            dict(revision=ref, locator="annual", side="for", quote="Renewal pricing held."),
            dict(revision=ref, locator="annual", side="against", quote="Discounts rose."),
        ],
        facts=[ref],
        mapped=["revenue"],
        driver="gross_margin",
        unit="ratio",
        periods=[2025, 2026, 2027],
        opening=opening,
        drivers=drivers,
        dcf=dcf,
        basis="Two points of stress",
        kind="stress",
        baseline_basis="Synthetic opening, fixed terminal growth and multiples",
        scenarios=[
            dict(id="base", values=[0.4, 0.42, 0.42]),
            dict(id="recovery", values=[0.4, 0.4, 0.42]),
            dict(id="persistent", values=[0.4] * 3),
        ],
        test=dict(
            metric="gross_margin",
            frequency="quarter",
            scope="consolidated",
            definition="GAAP",
            mode="alert",
            op="lt",
            value=0.4,
            consecutive=2,
            window=[
                dict(start="2025-04-01", end="2025-06-30", due="2025-07-30T00:00:00Z"),
                dict(start="2025-07-01", end="2025-09-30", due="2025-10-29T00:00:00Z"),
            ],
        ),
    )


def setup_case(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Pricing power", instruments=["DEMO"])

    def save(config):
        return write(store, idea, config, "user")

    spec = thesis(save(filing())["revision"])
    return idea, save, spec


def test_full_bridge(store, project):
    idea, save, spec = setup_case(store, project)
    a = save(dict(schema=CASE, input=spec))
    assert not save(dict(schema=CASE, input=spec))["created"]
    rows = a["document"]["valuation"]["scenarios"]
    assert [r["per_share"] for r in rows] == pytest.approx([29.69067, 29.53418, 26.81835], abs=0.00001)
    for row in rows[1:]:
        assert row["delta"] == pytest.approx(row["explicit"] + row["terminal"])
        assert row["baseline_per_share"] == rows[0]["per_share"]
        assert row["change_ratio"] == pytest.approx(row["per_share"] / rows[0]["per_share"] - 1)
        assert row["inputs"] and row["ebit"] != rows[0]["ebit"] and row["fcff"] != rows[0]["fcff"]
    ref = save(filing(SECOND, [39, 39], 1100))["revision"]
    request = dict(schema=REVIEW, input=dict(case_ref=a["revision"], observations=[ref], as_of=SECOND))
    b = save(request)
    assert not save(request)["created"]
    assert b["document"]["alignment"]["test"]["outcome"] == "triggered"
    spec.update(as_of=SECOND, review_ref=b["revision"], reason="Persistent discounts in the filing")
    spec["facts"].append(ref)
    spec["opening"]["revenue"] = 1100
    spec["scenarios"][0]["values"] = [0.4] * 3
    for period in spec["test"]["window"]:
        for k, v in period.items():
            period[k] = v.replace("2025", "2026")
    c = save(dict(schema=CASE, input=spec))
    bridge = c["document"]["valuation"]["bridge"]
    assert bridge["facts"] > 0 > bridge["assumptions"]
    assert bridge["total"] == pytest.approx(bridge["facts"] + bridge["assumptions"])
    documents = research(store, idea)["documents"]
    from src.portfolio.service import PortfolioService

    saved = PortfolioService().review(dict(research=dict(idea=idea.idea_id, revision=b["revision"])))["research"]
    assert saved["rows"][0]["outcome"] == "triggered"
    assert saved["rows"][0]["scenarios"][0]["price"] == b["document"]["valuation"]["scenarios"][0]["per_share"]
    assert len(documents) == 5
    assert {row["idea_id"] for row in documents} == {idea.idea_id}


@pytest.mark.parametrize(
    "values,mode,op,n,outcome",
    [
        ([40, 39], "alert", "lt", 2, "not_triggered"),
        ([39], "alert", "lt", 2, "unknown"),
        ([39, 39], "prediction", "ge", 1, "failed"),
        ([39, 39], "prediction", "lt", 2, "met"),
    ],
)
def test_review(store, project, values, mode, op, n, outcome):
    _, save, spec = setup_case(store, project)
    spec["test"].update(mode=mode, op=op, consecutive=n)
    a = save(dict(schema=CASE, input=spec))
    for currency in ["USD", "EUR"]:
        ref = save(filing(SECOND, values, 1, currency, "millions"))["revision"]
        doc = save(dict(schema=REVIEW, input=dict(case_ref=a["revision"], observations=[ref], as_of=SECOND)))[
            "document"
        ]
        assert doc["alignment"]["test"]["outcome"] == outcome
        if currency == "EUR":
            assert doc["valuation"]["gaps"] and not doc["valuation"]["scenarios"]
        else:
            assert doc["valuation"]["impact"]["delta"] == 0


def test_no_inferred_numbers(store, project):
    _, save, spec = setup_case(store, project)
    spec.update(scenarios=[], kind="direction")
    assert not save(dict(schema=CASE, input=spec))["document"]["valuation"]["scenarios"]
    spec["evidence_refs"][0]["quote"] = "invented"
    with pytest.raises(ValueError):
        save(dict(schema=CASE, input=spec))


def test_evidence_history_and_correction(store, project):
    from types import SimpleNamespace
    from datetime import datetime
    from src.projects.research_hooks import scheduled_review

    idea, save, spec = setup_case(store, project)
    a = save(dict(schema=CASE, input=spec))
    initial = filing(SECOND, [39, 39])
    initial["input"]["sources"][0].update(
        section="Risk factors", excerpt="1. Costs increased\n2. Funding", complete=True
    )
    b = save(initial)
    correction = filing("2025-11-02T00:00:00Z", [40, 39])
    correction["input"]["sources"][0].update(
        section="Risk factors", excerpt="2. Costs decreased\n3. Fraud", complete=False
    )
    c = save(dict(correction, previous=b["revision"]))
    job = SimpleNamespace(prompt="review:" + a["revision"], project_id=idea.project_id)
    for ref in (b, b, c):
        scheduled_review(
            store,
            job,
            "facts:" + ref["revision"],
            int(datetime.fromisoformat("2025-11-04T00:00:00Z").timestamp() * 1000),
        )
    results = [
        r["document"]["alignment"]["test"]["outcome"]
        for r in research(store, idea)["documents"]
        if r["schema"] == REVIEW
    ]
    assert sorted(results) == ["not_triggered", "triggered"]
    from src.projects.disclosure import compare

    diffs = compare([store.get_revision(x["revision"]) for x in (b, c)], datetime.fromisoformat("2025-11-04T00:00:00Z"))
    assert {d["kind"] for d in diffs["sections"][0]["changes"]} == {"modified", "added", "incomplete"}


def test_macro_time_and_event(store, project, monkeypatch):
    from src.projects import observations

    idea, save, _ = setup_case(store, project)
    data = dict(
        series="GDP",
        zone="America/New_York",
        license="synthetic",
        source="local",
        definition="real",
        unit="index",
        rows=[
            dict(period="2024-01-01", published=d, retrieved=SECOND, vintage=d, value=v)
            for d, v in [(FIRST, 1), ("2025-05-01", 2)]
        ],
    )
    for at, values in [(FIRST, [1]), ("2025-05-01T14:00:00Z", []), (SECOND, [2])]:
        doc = save(dict(schema=observations.MACRO, input=dict(data, as_of=at)))["document"]
        assert [x["value"] for x in doc["result"]["selected"]] == values
    from src.projects import store as module

    monkeypatch.setattr(module, "now_iso", lambda: FIRST)
    monkeypatch.setattr(observations, "now_iso", lambda: FIRST)
    f = dict(
        event="Rate cut",
        probability=0.7,
        market=0.4,
        market_at=FIRST,
        source="market",
        locator="ID",
        rule="Official cut",
        closes=SECOND,
    )
    pin = save(dict(schema=observations.EVENT, input=f))
    monkeypatch.setattr(observations, "now_iso", lambda: SECOND)
    with pytest.raises(ValueError):
        save(dict(schema=observations.EVENT, input=dict(f, event="Late")))
    save(
        dict(
            schema=observations.SETTLE,
            input=dict(forecast=pin["revision"], result="yes", published=SECOND, source="official", locator="notice"),
        )
    )
    assert research(store, idea)["calibration"]["paired_brier"] == pytest.approx(0.09)


def test_watch(store, project):
    from src.projects.watch import WATCH, watch_prompt
    from types import SimpleNamespace

    idea, save, _ = setup_case(store, project)
    preview = save(dict(schema=WATCH, input=dict(rule="check filings")))
    assert preview["added"] == ["DEMO"]
    saved = save(dict(schema=WATCH, input=preview, confirm=True))
    job = SimpleNamespace(project_id=idea.project_id, prompt=saved["prompt"])
    store.update_idea(idea.idea_id, instruments=["ABC"])
    assert '"added": ["ABC"]' in watch_prompt(job)
    with pytest.raises(ValueError):
        watch_prompt(job)
    with pytest.raises(ValueError):
        save(dict(schema=WATCH, input=dict(account="missing", rule="check filings")))


def test_last_member_removal_browser_and_agent_share_watch_history(store, project):
    from src.projects.watch import preview, confirm

    idea, _, _ = setup_case(store, project)
    old = preview(store, idea, dict(account="", rule="check filings"))
    first = confirm(store, idea, old, "user")
    store.update_idea(idea.idea_id, instruments=[])
    empty = preview(store, store.get_idea(idea.idea_id), dict(rule="check filings"))
    assert empty["removed"] == ["DEMO"] and empty["previous"] == first["revision"]
    assert not empty["members"]
    with pytest.raises(ValueError):
        confirm(store, store.get_idea(idea.idea_id), old, "user")
    confirm(store, store.get_idea(idea.idea_id), empty, "user")
    store.update_idea(idea.idea_id, instruments=["DEMO"])
    assert preview(store, store.get_idea(idea.idea_id), dict(account="", rule="check filings"))["added"] == ["DEMO"]


def test_guards(store, project):
    from src.projects.store import ProjectRefused

    _, save, spec = setup_case(store, project)
    with pytest.raises(ProjectRefused):
        save(dict(schema=CASE, input=dict(spec, claim="4111111111111111")))


def test_preliminary_vintages_and_future_redaction(store, project):
    from datetime import datetime
    from src.projects.disclosure import compare

    _, save, spec = setup_case(store, project)
    a = save(dict(schema=CASE, input=spec))
    refs = []
    for at, stage, bounds in [
        ("2024-12-10T00:00:00Z", "forecast", [-30, -20]),
        ("2025-01-02T00:00:00Z", "amendment", [-20, -10]),
        ("2025-01-10T00:00:00Z", "flash", None),
        ("2025-02-08T00:00:00Z", "final", None),
    ]:
        doc = filing(at)
        f = doc["input"]["facts"][0]
        f.update(metric="parent_profit", stage=stage, value=-15)
        if bounds:
            f.update(range=bounds, value=None, verification_status="partial")
        refs.append(store.get_revision(save(doc)["revision"]))
    for n, ref in enumerate(refs, 1):
        result = compare(refs, datetime.fromisoformat(ref.data_as_of))
        assert len(result["announcements"][0]["history"]) == n
        assert bool(result["matrix"]) == (n == 4)
    new = filing(SECOND, [39, 39], 11234)
    new["input"]["sources"][0]["excerpt"] = "Unpublished paragraph"
    future = save(new)
    review = save(
        dict(schema=REVIEW, input=dict(case_ref=a["revision"], observations=[future["revision"]], as_of=FIRST))
    )
    assert "Unpublished paragraph" not in str(review) and "11234" not in str(review)
    assert review["document"]["alignment"]["test"]["outcome"] == "pending"
    new["input"]["facts"][-1]["stage"] = "flash"
    flash = save(new)
    review = save(
        dict(schema=REVIEW, input=dict(case_ref=a["revision"], observations=[flash["revision"]], as_of=SECOND))
    )
    assert review["document"]["alignment"]["test"]["outcome"] == "unknown"


def test_peers_and_claims(store, project):
    from datetime import datetime
    from src.projects.disclosure import compare

    refs = []
    for symbol, currency in (("AAA", "USD"), ("BBB", "EUR"), ("CCC", "USD")):
        idea = store.create_idea(project.project_id, kind="hypothesis", title=symbol, instruments=[symbol])
        data = filing(currency=currency)
        data["input"]["subject"] = symbol
        data["input"]["sources"][0]["excerpt"] = "revenue 1000. revenue 11000."
        refs.append(store.get_revision(write(store, idea, data, "user")["revision"]))
    c = dict(
        issuer="AAA",
        metric="revenue",
        end="2024-12-31",
        scope="consolidated",
        definition="GAAP",
        currency="USD",
        quote="revenue 1000",
        revision=refs[0].revision_id,
        op="eq",
        value=1000000,
    )
    result = compare(
        refs,
        datetime.fromisoformat(SECOND),
        [c, dict(c, op="lt"), dict(c, issuer="BBB"), dict(c, quote="revenue 11000"), dict(c, revision="unavailable")],
    )
    assert result["matrix"][0]["ranking"] == ["AAA", "CCC"] and result["matrix"][0]["cells"]["BBB"] is None
    assert [r["status"] for r in result["checks"]] == [
        "supported",
        "contradicted",
        "wrong_issuer",
        "unsupported",
        "insufficient",
    ]


def test_desk_recomputes_only_visible_runs(store, project):
    from types import SimpleNamespace
    from datetime import datetime
    from src.projects.research_hooks import desk_case

    _, save, spec = setup_case(store, project)
    doc = save(dict(schema=CASE, input=spec))
    run = SimpleNamespace(
        playbook=SimpleNamespace(goal="thesis:" + doc["revision"], supplied_only=False),
        frozen=False,
        cutoff=datetime.fromisoformat(SECOND),
        registry=SimpleNamespace(policy=SimpleNamespace(denies=lambda _: False)),
    )
    assert desk_case(run)["scenarios"][0]["per_share"] == pytest.approx(29.69067, abs=0.00001)
    run.cutoff = datetime.fromisoformat("2024-01-01T00:00:00Z")
    assert "gap" in desk_case(run)
    run.playbook.supplied_only = True
    assert not desk_case(run)


def test_binary_calibration_exclusions():
    from src.projects.observations import EVENT, SETTLE, calibration

    records = []
    for key, p, y, market in [
        ("A", 0.8, "yes", 0.6),
        ("B", 0.3, "no", None),
        ("C", 0.7, None, 0.5),
        ("D", 0.1, "cancelled", 0.3),
    ]:
        records.append(dict(schema=EVENT, revision=key, document=dict(input=dict(probability=p, market=market))))
        if y:
            records.append(dict(schema=SETTLE, document=dict(input=dict(forecast=key, result=y))))
    result = calibration(records)
    assert result["brier"] == pytest.approx(0.065)
    assert (
        result["settled"] == 2
        and result["missing_market"] == result["paired"] == result["pending"] == result["cancelled"] == 1
    )
    assert result["paired_brier"] == pytest.approx(0.04)
    assert result["market_brier"] == pytest.approx(0.16)


def test_no_model_required_for_risk_sections(store, project):
    idea, save, _ = setup_case(store, project)
    ids = []
    for d, excerpt in [(FIRST, "1. Pricing pressure\n2. Costs"), (SECOND, "3. Pricing pressure\n4. Costs rise")]:
        src = dict(
            subject="DEMO",
            section="Item 1A",
            url="https://example.org/report",
            method="manual",
            excerpt=excerpt,
            complete=True,
            available_at=d,
            retrieved_at=SECOND,
        )
        ids.append(save(dict(schema="filing-section/v1", input=src))["revision"])

    def run(cutoff, retro):
        return save(
            dict(schema="disclosure-comparison/v1", input=dict(as_of=cutoff, revisions=ids, reconstruction=retro))
        )["document"]["comparison"]

    assert not run(FIRST, True)["sections"]
    result = run(SECOND, False)["sections"][0]
    assert [c["kind"] for c in result["changes"]] == ["modified"]
    assert result["before"]["revision"] == ids[0] and result["after"]["revision"] == ids[1]
    def focus(terms):
        return save(dict(schema="disclosure-comparison/v1",
                         input=dict(as_of=SECOND, revisions=ids, terms=terms)))["document"]["comparison"]
    assert [r["kind"] for r in focus(["PRICING"])["sections"][0]["changes"]] == ["unchanged"]
    assert focus(["absent"])["sections"][0]["changes"] == []
    with pytest.raises(ValueError, match="words or phrases"):
        focus([" "])


def test_guard_known_hash_only_and_direct_watch(store, project):
    from evals.harness.research_arms import fingerprint, ARMS
    from src.projects.store import ProjectRefused

    idea, save, _ = setup_case(store, project)
    data = {
        "21_sign": {
            k: dict(
                answer=dict(answer="contradicted"),
                receipt=dict(task_sha256=fingerprint("21_sign"), roles=v, model="control", seconds=1, cny=0.1),
            )
            for k, v in ARMS.items()
        }
    }
    report = save(dict(schema="desk-comparison/v1", input=data))["document"]["result"]
    assert report["summary"]["team"]["correct"] == 1
    data["21_sign"]["single"]["receipt"]["task_sha256"] = "4111111111111111"
    with pytest.raises(ProjectRefused):
        save(dict(schema="desk-comparison/v1", input=data))
    with pytest.raises(ValueError, match="preview"):
        store.save_note(
            project_id=project.project_id,
            idea_id=idea.idea_id,
            subject="watch",
            source="user",
            schema="research-watch/v1",
            data_as_of=FIRST,
            content="{}",
        )


def test_missing_disclosure_after_deadline(store, project):
    from src.projects.research_hooks import scheduled_review
    from types import SimpleNamespace
    from datetime import datetime

    idea, save, spec = setup_case(store, project)
    pin = save(dict(schema=CASE, input=spec))["revision"]
    job = SimpleNamespace(project_id=project.project_id, prompt="review:" + pin)
    for _ in range(2):
        scheduled_review(store, job, "no observations", int(datetime.fromisoformat(SECOND).timestamp() * 1000))
    reviews = [r["document"] for r in research(store, idea)["documents"] if r["schema"] == REVIEW]
    assert len(reviews) == 1 and reviews[0]["alignment"]["test"]["outcome"] == "unknown"
    assert not reviews[0]["valuation"]["scenarios"]


def test_watch_real_positions_and_approval_change(store, project, home):
    from src.paper.ledger import Ledger
    from src.projects.watch import WATCH, watch_prompt
    from types import SimpleNamespace
    from datetime import datetime

    idea, save, _ = setup_case(store, project)
    (home / "paper").mkdir(exist_ok=True)
    with Ledger.open(home / "paper/paper.db") as ledger:
        aid = ledger.create(
            "Research", "USD", 10000, datetime.fromisoformat(FIRST), request_id="watch", automatic=False
        )
        with ledger.transaction() as db:
            for symbol in ("AAPL.US", "MSFT.US"):
                db.execute("INSERT INTO symbols VALUES(?,'us','USD',NULL,0)", (symbol,))
                db.execute(
                    """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                         VALUES(?,?,'us','USD',1,'10',1)""",
                    (aid, symbol),
                )
        selection = dict(account=aid, rule="review new disclosures")
        preview = save(dict(schema=WATCH, input=selection))
        assert preview["members"] == ["AAPL.US", "MSFT.US"]
        pin = save(dict(schema=WATCH, input=preview, confirm=True))
        job = SimpleNamespace(prompt=pin["prompt"], project_id=project.project_id)
        with ledger.transaction() as db:
            db.execute("DELETE FROM positions WHERE account_id=? AND symbol='MSFT.US'", (aid,))
        text = watch_prompt(job)
        assert '"members": ["AAPL.US"]' in text and '"removed": ["MSFT.US"]' in text
        with pytest.raises(ValueError, match="already dispatched"):
            watch_prompt(job)
        with ledger.transaction() as db:
            db.execute("UPDATE accounts SET hidden=1 WHERE id=?", (aid,))
        with pytest.raises(ValueError, match="unavailable"):
            watch_prompt(job)
        assert len([n for n in store.list_notes(idea.project_id) if n.schema == "watch-day/v1"]) == 1


@pytest.mark.parametrize("driver", ["gross_margin", "revenue_growth", "capex_pct_revenue"])
def test_inverse_driver(store, project, driver):
    idea, save, spec = setup_case(store, project)
    spec["driver"] = spec["test"]["metric"] = driver
    if driver != "gross_margin":
        spec["drivers"].pop(driver)
        spec["drivers"]["gross_margin"] = [0.4] * 3
    target = 0.4 if driver == "gross_margin" else 0.06
    spec["scenarios"][0]["values"] = [target] * 3
    price = save(dict(schema=CASE, input=spec))["document"]["valuation"]["scenarios"][0]["per_share"]
    spec["inverse"] = dict(
        price=price,
        low=target - 0.03,
        high=target + 0.04,
        currency=spec["currency"],
        scale=spec["scale"],
        diluted_shares=100,
    )
    result = save(dict(schema=CASE, input=spec))["document"]["valuation"]["inverse"]
    assert result["status"] == "solved" and result["rows"][0]["value"] == pytest.approx(target)


def test_indexed_form4_and_sync_receipts(store, project, monkeypatch):
    import json
    from pathlib import Path
    from src.tools import sec_filings_tool as tool
    from backtest.loaders import sec_edgar_client as sec

    sample = Path(__file__).resolve().parents[3] / "frontend/src/components/projects/examples/ownership.json"
    filing = json.loads(sample.read_text())["input"]["filings"][0]
    accession = filing["accession"]
    index = dict(form=["4"], accessionNumber=[accession], filingDate=["2026-01-06"],
                 acceptanceDateTime=[filing["published"]], primaryDocument=["xslF345X06/form4.xml"])
    monkeypatch.setattr(tool, "cik_for", lambda ticker: "1")
    monkeypatch.setattr(tool, "get_submissions", lambda cik: dict(filings=dict(recent=index)))

    def fetch(url, ownership=False):
        assert ownership and url == "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/form4.xml"
        return filing["xml"]

    monkeypatch.setattr(sec, "_read_document", fetch)
    doc = json.loads(tool.SecFilingsTool().execute(ticker="DEMO", accession_number=accession))
    assert doc["ok"] and doc["data"]["ownership"]["rows"]
    with pytest.raises(ValueError):
        sec.get_primary_document(doc["data"]["xml_url"])
    with pytest.raises(ValueError):
        sec.get_ownership_document("https://example.com/form4.xml")
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Owner", instruments=["DEMO.US"])
    payload = dict(schema="ownership/v1", input=dict(instrument="DEMO.US", sec_accession=accession))
    out = write(store, idea, payload, "user")
    assert write(store, idea, payload, "user")["revision"] == out["revision"]
    assert write(store, idea, dict(schema="ownership/v1", input=out["document"]["input"]), "user")["created"] is False
    material = dict(instrument="DEMO.US", period_end="2025-12-31", required=["call"], due="2026-02-01T10:00:00Z")
    original = write(store, idea, dict(schema="quarter-material/v1", input=material), "user")
    material["previous"] = original["revision"]
    assert write(store, idea, dict(schema="quarter-material/v1", input=material), "user")["revision"] == original["revision"]


def test_local_inquiry_revisions_and_sensitivities(store, project):
    import json

    idea = store.create_idea(project.project_id, kind="hypothesis", title="Margins", instruments=["DEMO"])

    def save(data):
        return write(store, idea, data, "user")

    def inquiry(action, **values):
        return save(dict(schema="research-inquiry/v1", input=dict(action=action, **values)))

    baseline = filing()
    fact = baseline["input"]["facts"][0]
    baseline["input"]["facts"].append(dict(fact, metric="gross_margin", currency=None, unit="%", value=42))
    first = save(baseline)["revision"]
    spec = thesis(first)
    case = save(dict(schema=CASE, input=spec))["revision"]
    revenue = dict(statement="Volume", revision=first, metric="revenue", period="2024-12-31", scope="consolidated")
    margin = dict(revenue, statement="Pricing", metric="gross_margin")
    prediction = dict(metric="gross_margin", material="Income statement", scope="consolidated", definition="GAAP",
                      claim=.42, alternative=.39, tolerance=.005)
    tied = dict(prediction, alternative=.421)
    plan = dict(case_ref=case, expectations=[tied], dependencies=[margin, revenue])
    assert inquiry("plan", **plan)["document"]["result"]["status"] == "deferred"
    plan["expectations"].append(prediction)
    selected = inquiry("plan", **plan)
    assert selected["document"]["result"]["selected"]["prior_samples"] == 1
    anomaly = inquiry("plan", **dict(plan, anomaly=margin, dependencies=[revenue]))
    assert anomaly["document"]["result"]["anomaly"]["value"] == .42
    incoming = save(filing(SECOND, [39, 39], 1100))["revision"]
    review = save(dict(schema=REVIEW, input=dict(case_ref=case, observations=[incoming], as_of=SECOND)))["revision"]
    check = inquiry("evaluate", plan=selected["revision"], review=review)
    summary = check["document"]["result"]
    assert summary["historical"] and summary["outcome"] == "alternative"
    assert summary["affected"] == ["Volume"]
    assert summary["dependencies"][0]["status"] == "preserved"
    assert summary["dependencies"][0]["new_period"] == [incoming]
    assert summary["dependencies"][1]["correction"]["delta"] == 100000
    for kind, field, value in [("fact", "revenue", 1000), ("assumption", "gross_margin", .35),
                               ("scope", "scope", "division")]:
        fork = inquiry("scenario", assessment=check["revision"], kind=kind, field=field, value=value,
                       rationale="Sensitivity")["document"]["result"]
        assert fork["simulated"]
        if kind == "scope":
            assert fork["outcome"] == "unknown" and fork["prior"] == "alternative"
        else:
            assert fork["per_share"] < fork["baseline_per_share"]
            assert fork["delta"] == pytest.approx(fork["explicit"] + fork["terminal"] + fork["equity"])
    assert json.loads(store.get_revision(case).content)["input"]["opening"]["revenue"] == 1000
    spec.update(as_of=SECOND, review_ref=review, reason="Quarterly margin", claim="Check mix")
    spec["facts"].append(incoming)
    spec["opening"]["revenue"] = 1100
    for period in spec["test"]["window"]:
        for key, value in period.items():
            period[key] = value.replace("2025", "2026")
    revised = save(dict(schema=CASE, input=spec))["revision"]
    second = inquiry("plan", case_ref=revised, previous=check["revision"], expectations=[prediction],
                     dependencies=[dict(revenue, revision=incoming)])
    assert second["document"]["result"]["previous_outcome"] == "alternative"
    with pytest.raises(ValueError, match="same thesis"):
        inquiry("evaluate", plan=second["revision"], review=review)


def test_explicit_xbrl_claims_require_pinned_cells(store, project):
    from datetime import datetime
    from src.projects.disclosure import compare

    idea = store.create_idea(project.project_id, kind="hypothesis", title="Facts", instruments=["DEMO"])
    data = filing(scale="USD")
    ref = "0000320193-25-000073"
    source = data["input"]["sources"][0]
    source.pop("excerpt")
    source.update(id=ref, method="SEC Companyfacts XBRL", form="10-Q", cik="0000320193",
                  url="https://www.sec.gov/Archives/edgar/data/320193/000032019325000073/aapl-20250628.htm")
    f = data["input"]["facts"][0]
    f.update(source_id=ref, definition="us-gaap:Revenues",
             source_section="us-gaap:Revenues / USD / 2024-01-01..2024-12-31")

    def check():
        rev = store.get_revision(write(store, idea, data, "user")["revision"])
        claim = dict(issuer="DEMO", metric="revenue", end="2024-12-31", scope="consolidated",
                     definition=f["definition"], currency="USD", quote="", revision=rev.revision_id,
                     op="eq", value=1000, citation="xbrl")
        return compare([rev], datetime.fromisoformat(SECOND), [
            claim, dict(claim, op="gt"), dict(claim, issuer="OTHER"), dict(claim, metric="unknown"),
            dict(claim, quote="invented"), dict(claim, citation=""), dict(claim, currency="EUR"),
        ])["checks"]

    checks = check()
    assert [c["status"] for c in checks] == [
        "supported", "contradicted", "wrong_issuer", "insufficient", "unsupported", "unsupported", "unsupported"
    ]
    assert checks[0]["xbrl"]["value"] == 1000
    source["url"] = "https://example.org/archives"
    assert check()[0]["status"] == "unsupported"


def test_annual_valuation_expands_only_verified_cells_and_explicit_assumptions(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Annual", instruments=["DEMO"])
    data = filing(scale="USD", revenue=1000_000_000)
    ref = "0000123456-25-000001"
    source = data["input"]["sources"][0]
    source.pop("excerpt")
    source.update(id=ref, method="SEC Companyfacts XBRL", form="10-K", cik="0000123456",
                  url="https://www.sec.gov/Archives/edgar/data/123456/000012345625000001/demo.htm")
    facts = data["input"]["facts"]
    f = facts[0]
    f.update(source_id=ref, definition="us-gaap:Revenues",
             source_section="us-gaap:Revenues / USD / 2024-01-01..2024-12-31")
    for key, metric, value, unit in (
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "diluted_shares", 100, "shares"),
        ("PaymentsToAcquirePropertyPlantAndEquipment", "capex", 15, "USD"),
    ):
        facts.append(dict(f, metric=metric, value=value * 10**6, unit=unit, currency="USD" if unit == "USD" else None,
                          definition="us-gaap:" + key,
                          source_section=f"us-gaap:{key} / {unit} / 2024-01-01..2024-12-31"))
    revision = write(store, idea, data, "user")["revision"]
    spec = thesis(revision)
    spec["opening"].pop("revenue")
    spec["dcf"].pop("diluted_shares")
    compact = dict(annual_revision=revision, years=3, base=.4, stress=.35, supporting="revenue", opposing="capex",
                   opening_assumptions=spec["opening"], drivers={k: v[0] for k, v in spec["drivers"].items()},
                   **{k: spec[k] for k in ("instrument", "claim", "alternative", "basis", "driver", "dcf",
                                           "valuation_date", "as_of", "test")})
    result = write(store, idea, dict(schema=CASE, input=compact), "user")["document"]
    assert result["input"]["opening"]["revenue"] == 1000
    assert result["input"]["dcf"]["diluted_shares"] == 100
    assert result["input"]["mapped"] == ["revenue"]
    assert result["valuation"]["scenarios"][1]["delta"] < 0
    assert all(item["quote"].startswith("us-gaap:") for item in result["input"]["evidence_refs"])
    for patch in (dict(as_of="2025-02-27T00:00:00Z"), dict(opposing="unfiled"), dict(instrument="OTHER"),
                  dict(opening_assumptions={"debt": 10}), dict(dcf=dict(spec["dcf"], diluted_shares=5))):
        with pytest.raises(ValueError):
            write(store, idea, dict(schema=CASE, input=dict(compact, **patch)), "user")


def test_inverse_reuses_only_original_base_with_identical_value(store, project):
    import json

    idea = store.create_idea(project.project_id, kind="hypothesis", title="Reverse", instruments=["DEMO"])
    facts = write(store, idea, filing(), "user")
    case = thesis(facts["revision"])
    original = write(store, idea, dict(schema=CASE, input=case), "user")
    old = store.get_revision(original["revision"]).content
    price = original["document"]["valuation"]["scenarios"][0]["per_share"]
    inputs = dict(inverse_of=original["revision"], driver="revenue_growth",
                  inverse=dict(price=price, low=.01, high=.2, currency="USD", scale="thousands", diluted_shares=100))
    tested = write(store, idea, dict(schema=CASE, input=inputs), "user")["document"]
    assert tested["valuation"]["inverse_of"] == original["revision"]
    assert len(tested["valuation"]["scenarios"]) == 1
    assert tested["valuation"]["scenarios"][0]["per_share"] == price
    assert tested["valuation"]["inverse"]["rows"][0]["price"] == pytest.approx(price)
    assert json.loads(store.get_revision(original["revision"]).content) == json.loads(old)
    with pytest.raises(ValueError):
        write(store, idea, dict(schema=CASE, input=dict(inputs, opening={})), "user")


def test_explicit_now_uses_server_clock_and_retains_review_guards(store, project):
    from datetime import datetime, timezone

    _, save, spec = setup_case(store, project)
    original = save(dict(schema=CASE, input=spec))
    observed = save(filing(SECOND, [.2], 1, "USD", "millions"))
    request = dict(case_ref=original["revision"], observations=[observed["revision"]])
    start = datetime.now(timezone.utc)
    review = save(dict(schema=REVIEW, input=dict(request, as_of="now")))
    cutoff = datetime.fromisoformat(review["document"]["input"]["as_of"])
    assert start <= cutoff <= datetime.now(timezone.utc)
    for invalid in ("", "2999-01-01T00:00:00Z", "yesterday", "2000-01-01T00:00:00Z"):
        with pytest.raises(ValueError):
            save(dict(schema=REVIEW, input=dict(request, as_of=invalid)))


def test_current_recall_counts_distinct_cases_and_preserves_past_cutoffs(store, project):
    _, save, spec = setup_case(store, project)
    original = save(dict(schema=CASE, input=spec))
    args = dict(instrument="DEMO", currency="USD", metric="gross_margin", definition="GAAP",
                scope="consolidated", query="margin")
    current = save(dict(schema="claim-recall/v1", input=dict(args, as_of="now")))["document"]
    assert current["result"]["samples"] == 1
    assert current["result"]["rows"][0]["revision"] == original["revision"]
    previous = save(dict(schema="claim-recall/v1", input=dict(args, as_of=SECOND)))["document"]
    assert previous["result"]["samples"] == 0


def test_mainland_disclosure_dates_dont_invent_publication_times():
    from datetime import datetime
    from types import SimpleNamespace
    from src.projects.disclosure import compare
    from src.projects.financial_facts import encode_financial_facts

    def record(stage, day, *, subject="300750.SZ", basis="GAAP"):
        doc = filing(SECOND, currency="CNY")["input"]
        doc["subject"] = subject
        doc["sources"][0].update(available_date=day, available_at=None)
        f = doc["facts"][0]
        f.update(metric="parent_profit", definition=basis, stage=stage, value=51000000, unit="thousands_yuan")
        if stage != "final":
            f.update(value=None, range=[4900000, 5300000], verification_status="partial", unit="万元")
        return SimpleNamespace(content=encode_financial_facts(doc), schema=FACTS, revision_id=stage)

    refs = [record("forecast", "2025-01-21"), record("final", "2025-03-15")]
    before = datetime.fromisoformat("2025-03-15T23:59:59+08:00")
    after = datetime.fromisoformat("2025-03-16T00:00:00+08:00")
    assert not compare(refs, after)["announcements"]
    first = compare(refs, before, reconstruction=True)["announcements"][0]["history"]
    assert len(first) == 1 and first[0]["source"]["available_at"] is None
    actual = compare(refs, after, reconstruction=True)["announcements"][0]["history"][-1]
    assert actual["comparison_range"] == dict(revision="forecast", inside=True, minus_low=2e9, minus_high=-2e9)
    assert not compare([record("final", "2025-03-01", subject="AAPL.US")], after, reconstruction=True)["matrix"]
    mismatched = compare([refs[0], record("final", "2025-03-15", basis="non-GAAP")], after, reconstruction=True)
    assert mismatched["gaps"][0]["issue"] == "different_reporting_basis"
    assert all("comparison_range" not in f for h in mismatched["announcements"] for f in h["history"])
    refs.append(record("amendment", "2025-01-21"))
    final = compare(refs, after, reconstruction=True)["announcements"][0]["history"][-1]
    assert final["range_issue"] == "ambiguous" and "comparison_range" not in final
