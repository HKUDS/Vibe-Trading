"""Cross-surface acceptance of the December 27 extension."""

from datetime import date, timedelta
import json
import pytest
from pathlib import Path
from src.projects.store import now_iso
from src.projects.thesis_case import write
from src.portfolio.review import example
from src.portfolio.service import PortfolioService


def save(s, i, schema, **data):
    return write(s, i, dict(schema=schema + "/v1", input=data), "user")


def fixture(name):
    return json.loads(
        (Path(__file__).parents[3] / "frontend/src/components/projects/examples" / (name + ".json")).read_text()
    )["input"]


def create(s, p, symbol="DEMO.US", kind="hypothesis"):
    return s.create_idea(
        p.project_id,
        kind=kind,
        title=kind + " " + symbol + " " + p.project_id,
        instruments=[symbol],
        source="user",
        universe="US",
    )


def material(s, i, excerpt="Demand increased.", **kw):
    m = dict(
        kind="filing",
        version="1",
        source="local report",
        published="2026-09-04T21:00Z",
        received="2026-09-08T12:00Z",
        excerpt=excerpt,
    )
    m.update(kw)
    return save(
        s,
        i,
        "quarter-material",
        instrument=i.instruments[0],
        due="2026-09-07T00:00Z",
        period_end="2026-06-30",
        local=[m],
        required=["filing", "call"],
    )


def test_grid(store, project):
    refs = []
    for symbol in ("ONE.US", "TWO.US", "THREE.US"):
        h = create(store, project, symbol)
        refs.extend(
            [
                material(store, h, "Demand increased.\nDemand did not increase.")["revision"],
                save(store, h, "call-guidance", **dict(fixture("guidance"), instrument=symbol))["revision"],
            ]
        )
    q = [dict(question=t, terms=[t]) for t in ("Demand", "9 to 10", "Backlog")]
    d = dict(revisions=refs, questions=q, as_of=now_iso())
    a = save(store, h, "evidence-grid", **d)
    rows = a["document"]["result"]["rows"]
    assert len(rows) == 18 and [rows[i]["status"] for i in [0, 4, 5]] == ["conflict", "question", "missing"]
    refs[-2] = material(store, h, version="2")["revision"]
    b = save(store, h, "evidence-grid", **d, previous=a["revision"], edits={rows[0]["key"]: "verify"})
    assert b["document"]["result"]["recomputed"] == 3 and b["document"]["result"]["rows"][0]["manual"] == "verify"


def test_weekend_reaction(store, project):
    from src.paper.calendar import session

    h = create(store, project)
    news = fixture("news")
    news.update(instrument="DEMO.US", cutoffs=[now_iso()])
    for i, v in enumerate(news["editions"]):
        v.update(published=f"2026-09-0{4 + i}T21:00Z", received=f"2026-09-08T12:0{i}Z")
    ref = save(store, h, "news-editions", **news)["revision"]
    bars = []
    for i in range(100):
        day = date(2026, 6, 3) + timedelta(days=i)
        if session("us", day):
            bars.append(dict(day=str(day), asset=-0.02 if str(day) == "2026-09-08" else i * 0.0001, benchmark=0.0))
    for clock in ("published", "received"):
        r = save(
            store,
            h,
            "event-reaction",
            instrument="DEMO.US",
            source="local",
            benchmark="INDEX",
            bars=bars,
            clock=clock,
            as_of=now_iso(),
            revisions=[ref],
        )["document"]["result"]
        assert r["samples"] == 1 and r["distribution"] == [-0.02], r
        assert (r["model"], r["alpha"], r["beta"]) == ("market_adjusted", 0.0, 1.0)
        assert "No OLS" in r["definition"]
        assert r["rows"][-1]["reaction"].startswith("2026-09-08")
    with pytest.raises(ValueError, match="later than study as_of=.*event publication/receipt"):
        save(store, h, "event-reaction", instrument="DEMO.US", source="local", benchmark="INDEX",
             bars=bars, clock="published", as_of="2026-09-04T21:00:00Z", revisions=[ref])
    with pytest.raises(ValueError, match="market_adjusted"):
        save(store, h, "event-reaction", instrument="DEMO.US", source="local", benchmark="INDEX",
             bars=bars, clock="published", as_of=now_iso(), revisions=[ref], model="market")


def test_explanation_and_diff(store, project):
    st = create(store, project, kind="strategy")
    refs = [save(store, st, "trained-model", **fixture(name))["revision"] for name in ("model-a", "model-b")]
    pair = fixture("pair")
    pair["models"] = refs
    a = save(store, st, "model-pair", **pair)
    first, second = [dict(at=b["cutoff"], values=b["values"]) for b in pair["days"][:2]]
    result = save(store, st, "prediction-change", left=refs[0], right=refs[1], first=first, second=second)["document"][
        "result"
    ]
    assert result["delta"] == pytest.approx(result["input_change"] + result["version_change"])
    for r in result["rows"]:
        assert r["baseline"] + sum(p["contribution"] for p in r["contributions"]) == pytest.approx(r["value"])
    pair["days"][1]["close"] += 3
    b = save(store, st, "model-pair", **pair)

    def pin(rec):
        return dict(stage="model", revision=rec["revision"], model=refs[0])

    r = save(
        store, st, "stage-diff", left=pin(a), right=pin(b), start=pair["days"][0]["day"], end=pair["days"][-1]["day"]
    )["document"]["result"]
    assert r["first"]["stage"] == "inputs"
    pair["days"][1]["close"] -= 3
    c = save(store, st, "model-pair", fee_per_unit=0.001, **pair)
    costs = save(
        store, st, "stage-diff", left=pin(a), right=pin(c), start=pair["days"][0]["day"], end=pair["days"][-1]["day"]
    )["document"]["result"]
    assert costs["first"]["stage"] == "fee"
    from src.projects.divergence import differences

    old = {"day": dict(fee=0, cash=99, nav=100)}
    new = {"day": dict(fee=1, cash=98, nav=99)}
    assert differences(old, new, "day", "day", "v")["first"]["stage"] == "fee"


def test_lineage(store, project):
    st = create(store, project, kind="strategy")
    a = save(store, st, "factor-search", **fixture("search"))
    dest = create(store, store.create_project("Derivative"), kind="strategy")
    parent = dict(project=project.project_id, idea=st.idea_id, revision=a["revision"], round=1)
    b = save(store, dest, "factor-search", ancestor=parent, **fixture("search"))
    assert b["document"]["result"]["attempts"][0]["reused"]
    with pytest.raises(ValueError, match="independent"):
        save(store, dest, "factor-search", resume=b["revision"], finalize=True)


def candidate(d, weight=0.15):
    d["plan"].update(
        targets={
            "US:DEMO": 0.05,
            "US:AAA": 0.2,
            "US:BBB": 0.1,
            "US:TEST": 0.2,
            "US:NEW": weight,
            "CASH": 0.45 - weight,
        },
        fee_bps=0,
        turnover_limit=1,
        new_cash=None,
    )
    d["candidates"] = [
        dict(
            symbol="NEW.US",
            currency="USD",
            source="fixture",
            price=40,
            at="2026-12-24T21:00Z",
            lot=10,
            account="account_1",
            settled_usd=4500,
            eligible=True,
            minimum_fee_usd=0,
        )
    ]
    return d


def test_network(store, project):
    h = create(store, project)
    quote = "Client One accounted for 23% of net sales."
    ref = material(store, h, quote)["revision"]
    link = dict(
        revision=ref,
        supplier="DEMO.US",
        customer="ONE.US",
        name="Client One",
        locator="1#1",
        quote=quote,
        start="2026-01-01",
        end="2027-01-01",
    )
    params = dict(instrument="DEMO.US", as_of=now_iso(), links=[link], snapshot_id="sample")
    row = save(store, h, "supply-links", **params)["document"]["result"]["rows"][0]
    assert row["percent"] is None and row["direct"] == ["US:DEMO"]
    unknown = dict(link, start=None, end=None)
    row = save(store, h, "supply-links", **dict(params, links=[unknown]))["document"]["result"]["rows"][0]
    assert row["active"] is None and row["issue"] == "unknown_validity"
    assert row["holdings"] is None and row["direct"] == ["US:DEMO"]
    assert row["source"] == "local report" and row["percent"] is None
    auto = dict(unknown)
    auto.pop("locator")
    row = save(store, h, "supply-links", **dict(params, links=[auto]))["document"]["result"]["rows"][0]
    assert row["locator"] == link["locator"] and row["quote"] == quote
    repeated = material(store, h, quote + "\n" + quote, version="ambiguous")
    with pytest.raises(ValueError, match="multiple visible source paragraphs.*ambiguous#1.*ambiguous#2"):
        save(store, h, "supply-links", **dict(params, links=[dict(auto, revision=repeated["revision"])]))
    with pytest.raises(ValueError, match="both disclosed relationship dates"):
        save(store, h, "supply-links", **dict(params, links=[dict(link, start=None)]))
    with pytest.raises(ValueError, match="invalid relationship identity"):
        save(store, h, "supply-links", **dict(params, links=[dict(link, end="2025-01-01")]))
    with pytest.raises(ValueError, match="percentage"):
        save(store, h, "supply-links", **dict(params, links=[dict(link, percent=42)]))


def test_alert_restart(store, project):
    from src.projects.cadence import tick

    h = create(store, project)
    guidance = fixture("guidance")
    guidance["passages"].pop()
    ref = save(store, h, "call-guidance", **dict(guidance, instrument="DEMO.US"))["revision"]
    marks = [dict(day=f"2025-08-0{d}", received=f"2025-08-0{d}T20:00Z", close=89.0) for d in (1, 5, 6)]
    params = dict(
        revision=ref, below=90.0, consecutive=2, within=5, freshness=2, source="local", require_held=False, closes=marks
    )
    name = "sequence-alert"
    preview = save(store, h, name, rule=params)
    assert [v["status"] for v in preview["document"]["result"]["rows"]] == [
        "waiting",
        "unknown",
        "waiting",
        "hit",
        "unknown",
    ]
    cfg = dict(action="enable", previous=preview["revision"])
    with pytest.raises(ValueError, match="owner"):
        write(store, h, dict(schema=name + "/v1", input=cfg), "agent")
    enabled = save(store, h, name, **cfg)
    assert len(enabled["document"]["result"]["tickets"]) == 1
    tick()
    tick()
    assert len([n for n in store.list_notes() if n.schema == name + "/v1"]) == 2
    save(store, h, name, action="pause", previous=enabled["revision"])
    tick()
    assert len([n for n in store.list_notes() if n.schema == name + "/v1"]) == 3


def test_rolling(store, project):
    st = create(store, project, kind="strategy")
    m = fixture("model-a")
    m["end"] = "2026-01-05T00:00Z"
    m["predict"] = []
    ref = save(store, st, "trained-model", **m)["revision"]

    def stamp(n, h):
        return f"2026-01-{n:02d}T{h:02d}:00Z"

    rule = dict(
        revision=ref,
        window_size=2,
        drift=2.0,
        cooldown=1,
        windows=[
            dict(through=stamp(n, 1), start=stamp(n, 3), end=stamp(n + 2, 3), finished=stamp(n, 15 if n == 7 else 2))
            for n in (5, 6, 7)
        ],
        samples=[
            dict(at=stamp(n, 13), label_at=stamp(n, 21), values=[2, 4] if n < 6 else [1, 2], label=1.0)
            for n in (4, 5, 6)
        ],
        points=[dict(at=stamp(n, 12), nav=100.0, values=[1, 1], current=0.0) for n in (5, 6, 7, 8)],
    )
    preview = save(store, st, "rolling-model", rule=rule)
    result = preview["document"]["result"]
    assert [r["status"] for r in result["runs"]] == ["trained", "failed", "late"]
    assert result["rows"][2]["status"] == "expired"
    assert result["rows"][1]["status"] == "failed" and not result["rows"][1]["version"]
    expired = save(store, st, "rolling-model", rule=dict(rule, restore=ref))["document"]["result"]
    assert expired["rows"][1]["status"] == "expired"
    previous = save(store, st, "trained-model", **dict(m, end=stamp(7, 0)))["revision"]
    replay = save(store, st, "rolling-model", rule=dict(rule, restore=previous, drift=100.0))["document"]["result"]
    assert replay["rows"][1]["rechecked"] == previous and replay["rows"][1]["status"] == "paper"
    enabled = save(store, st, "rolling-model", action="enable", previous=preview["revision"])
    assert all(r["backfill"] and r["status"] == "expired" for r in enabled["document"]["result"]["rows"])


def test_intrabar_detail():
    from datetime import datetime

    d = example()
    sim = d["simulation"]
    last = sim["bars"][-1]
    last["low"] = 80
    run = PortfolioService().review
    assert run(d)["simulation"]["twap"]["reason"] == "ambiguous_bar"
    end = datetime.fromisoformat(last["at"])
    bars = [
        dict(
            at=(end - timedelta(minutes=(6 - i) * 30)).isoformat(),
            high=112 if i in (0, 6) else 103,
            low=80 if i == 1 else 95,
            close=111 if i == 6 else 100,
            volume=80 if i == 6 else 70,
        )
        for i in range(7)
    ]
    sim["detail"] = dict(parent="Sample", source="local", symbol="DEMO.US", end=last["at"], minutes=30, bars=bars)
    assert run(d)["simulation"]["twap"]["trigger"] == "take"
    bars[0].update(high=103, low=80)
    bars[1].update(high=112, low=95)
    assert run(d)["simulation"]["twap"]["trigger"] == "stop"
    bars.pop()
    assert run(d)["simulation"]["twap"]["reason"] == "ambiguous_bar"


def test_workflow_refresh(store, project, monkeypatch):
    from src.projects.cadence import tick
    from src.projects import materials

    a = create(store, project, "A.US")
    b = create(store, project, "B.US")
    x = material(store, a)
    y = material(store, b, excerpt="No matching passage.")
    grid = save(
        store,
        a,
        "evidence-grid",
        revisions=[x["revision"], y["revision"]],
        questions=[dict(question="trend", terms=["Demand"])],
        as_of=now_iso(),
    )
    trial = save(store, a, "evidence-workflow", rule=dict(grid=grid["revision"]))
    enabled = save(store, a, "evidence-workflow", previous=trial["revision"], action="enable")
    before = enabled["document"]["result"]
    initial = {k: v for k, v in x["document"]["input"].items() if k not in ("imported", "issue")}
    updated = save(
        store,
        a,
        "quarter-material",
        **dict(
            initial,
            local=[dict(initial["local"][0], version="2", excerpt="Demand weakened.", published="2026-09-07T15:00Z")],
            previous=x["revision"],
        ),
    )
    assert before["rows"][1]["status"] == "needs_review"
    seen = []
    original = materials.grid

    def observed(store, idea, data):
        seen.extend(data["revisions"])
        return original(store, idea, data)

    monkeypatch.setattr(materials, "grid", observed)
    tick()
    after = json.loads(next(r.content for r in store.list_notes() if r.schema == "evidence-workflow/v1"))["result"]
    assert after["changed"] == [updated["revision"]] and before["rows"][1] == after["rows"][1]
    tick()
    assert seen == [updated["revision"]]
    assert len([r for r in store.list_notes() if r.schema == "evidence-workflow/v1"]) == 3
