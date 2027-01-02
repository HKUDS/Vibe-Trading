"""Portfolio and project extension scenarios in isolated projects."""

import pytest
from src.portfolio.review import example
from src.portfolio.service import PortfolioService
from src.projects.thesis_case import write
from .test_review_research import sample


def test_active():
    d = example()
    risk = dict(
        benchmark="study",
        source="archive",
        as_of="2026-12-23",
        weights={"US:DEMO": 0.1, "US:AAA": 0.2, "US:BBB": 0.1, "US:TEST": 0.2, "CASH": 0.4},
        sectors={"US:DEMO": "A", "US:TEST": "B", "US:AAA": "B", "US:BBB": "B"},
        sector_cap=0.08,
        tracking_cap=0.01,
        window=[
            dict(day=f"2026-12-2{i}", returns={"US:DEMO": v, "US:TEST": 0.0, "US:AAA": 0.0, "US:BBB": 0.0})
            for i, v in enumerate([-0.02, 0.0, 0.02], 1)
        ],
    )
    d["plan"].update(
        targets={"US:DEMO": 0.25, "US:AAA": 0.2, "US:BBB": 0.1, "US:TEST": 0.2, "CASH": 0.25},
        fee_bps=0.0,
        max_weight=0.4,
        new_cash=None,
        turnover_limit=1.0,
        find_alternative=True,
        active_risk=risk,
    )
    a = PortfolioService().review(d)["alternative"]
    assert (
        a["status"] == "feasible"
        and a["active_risk"]["projected_te"] <= 0.01
        and a["weights"]["US:DEMO"] == pytest.approx(0.13)
    )
    risk["window"].pop()
    assert PortfolioService().review(d)["alternative"]["status"] == "missing"


def test_derivatives():
    first = "2026-09-08T15:00Z"
    second = "2026-09-08T15:01Z"

    def quote(k, p, t):
        return dict(contract=k, received=t, bid=p, ask=p + 1.0, expiry="2026-12-18", margin=10000.0)

    d = dict(
        continuous="ES",
        source="local",
        cash=30000.0,
        stale_seconds=20,
        rows=[
            dict(at=first, effective=first, contract="ESU26", target=1, quotes=[quote("ESU26", 5000.0, first)]),
            dict(
                at=second,
                effective=second,
                contract="ESZ26",
                target=1,
                quotes=[quote("ESU26", 5001.0, second), quote("ESZ26", 5050.0, second)],
            ),
        ],
    )
    r = PortfolioService().review(dict(futures=d))["futures"]["rows"][-1]
    assert len(r["trades"]) == 2 and r["spread"] == 50 and r["change"] == -4.5
    d["rows"][1]["quotes"].pop()
    assert PortfolioService().review(dict(futures=d))["futures"]["rows"][-1]["reason"] == "missing_quote"

    def call(name, price, t):
        return dict(
            contract=name,
            received=t,
            bid=price,
            ask=price + 0.1,
            kind="call",
            strike=100.0 if name == "A" else 105.0,
            expiry="2026-09-18",
            multiplier=100,
            delivery="cash",
            listed=first,
            venue="TEST",
            bid_size=1,
            ask_size=1,
        )

    a, b = call("A", 2.0, first), call("B", 1.0, second)
    p = dict(
        symbol="DEMO.US",
        source="test",
        spot=100.0,
        net_limit=125.0,
        fee=1.0,
        stale_seconds=30,
        mode="atomic",
        legs=[
            dict(venue="TEST", contract="A", quantity=1, limit=3.0),
            dict(venue="TEST", contract="B", quantity=-1, limit=0.9),
        ],
        marks=[dict(at=first, quotes=[a]), dict(at=second, quotes=[b])],
    )
    with pytest.raises(ValueError, match="AAPL.US"):
        PortfolioService().review(dict(package=dict(p, symbol="DEMO")))
    assert PortfolioService().review(dict(package=p))["package"]["status"] == "unfilled"
    p["mode"] = "sequential"
    result = PortfolioService().review(dict(package=p))["package"]
    assert (
        result["status"] == "filled"
        and result["rows"][-1]["seconds"] == 60
        and result["payoff"][0] == pytest.approx(-112)
    )

    b["delivery"] = "physical"
    p.update(
        expiration=dict(
            day="2026-09-18", spot=110.0, shares=100, cash=1000.0, stock_margin=0.25, stock_sell=100, source="local"
        ),
        marks=[dict(at=second, quotes=[b])],
    )
    result = PortfolioService().review(dict(package=p))["package"]
    assert result["status"] == "unhedged" and result["expiration"]["shares_after"] == 0
    assert result["expiration"]["gaps"] == ["short_stock"] and result["expiration"]["stock_sell"] == 0
    p["mode"] = "atomic"
    assert PortfolioService().review(dict(package=p))["package"]["expiration"]["legs"] == []


def test_disagreement(store, project):
    h = store.create_idea(project.project_id, kind="hypothesis", title="Opinions", instruments=["DEMO"], source="user")
    config = sample("consensus")
    data = config["input"]
    for v, aliases in zip(data["rows"], ("ab", "bc", "bc")):
        v["contributors"] = [dict(alias=k, value=v["value"] + i * 2 - 1.0) for i, k in enumerate(aliases)]
    r = write(store, h, config, "user")["document"]["result"]["contributors"]
    assert r[1]["exited"] == ["a"] and r[1]["entered"] == ["c"]
    first = sample("guidance")["input"]["passages"][0]
    previous = ""
    for i, status in enumerate(("partial", "final", "correction")):
        p = dict(first, revision=str(i + 1), status=status, replaces=str(i) if i else "")
        cfg = dict(
            schema="call-stream/v1",
            input=dict(
                instrument="DEMO", event=p["event"], as_of="2026-12-01T00:00Z", previous=previous, passages=[p, p]
            ),
        )
        receipt = write(store, h, cfg, "user")
        previous = receipt["revision"]
        result = receipt["document"]["result"]
        assert result["added"] == 1
    assert result["rows"][0]["prior_alert"]
    screen = write(
        store,
        h,
        dict(
            schema="evidence-grid/v1",
            input=dict(
                revisions=[previous], questions=[dict(question="What?", terms=[p["quote"]])], as_of="2026-12-01T00:00Z"
            ),
        ),
        "user",
    )
    assert screen["document"]["result"]["rows"][0]["status"] == "verified"


def test_transcript_exposure(store, project):
    from src.projects.store import now_iso

    h = store.create_idea(
        project.project_id, kind="hypothesis", title="Evidence", instruments=["DEMO.US"], source="user"
    )
    p = dict(sample("guidance")["input"]["passages"][0], revision="1", status="final")
    revision = write(
        store,
        h,
        dict(
            schema="call-stream/v1",
            input=dict(instrument="DEMO.US", event=p["event"], as_of="2026-12-01T00:00Z", passages=[p]),
        ),
        "user",
    )["revision"]
    disclosure = example()["disclosures"][0]
    disclosure.update(holdings=[dict(symbol="DEMO.US", pct_of_net_assets=18.0)])
    d = dict(
        schema="evidence-impact/v1",
        input=dict(
            instrument="DEMO.US",
            as_of=now_iso(),
            snapshot_id="sample",
            disclosures=[disclosure],
            revisions=[revision],
            logic="all",
            tests=[dict(metric="statement", op="ge", value=1)],
        ),
    )
    r = write(store, h, d, "user")["preview"]
    assert r["holdings"][0]["symbol"] == "DEMO.US" and r["indirect"][0]["weight"] == pytest.approx(0.036)
    assert r["status"] == "pending_review" and not r["authority"]


def test_expressions(store, project):
    st = store.create_idea(project.project_id, kind="strategy", title="Expr", universe="US", source="user")
    cfg = sample("search")
    f = dict(field="close", operator="ts_mean", window=2, scale=1.0)
    cfg["input"].update(formulas=[f, dict(f, scale=2.0), dict(f, window=3)], budget=3)
    a = write(store, st, cfg, "user")["document"]["result"]["attempts"]
    assert a[0]["status"] != "failed" and a[1]["status"] == "duplicate" and a[2]["similar"]


def test_receipts():
    x = dict(
        account="A",
        source="Statement A",
        receipt="tx",
        day="2026-09-08",
        symbol="DEMO.US",
        currency="USD",
        quantity=20.0,
        fx=1.0,
        fee=2.0,
    )
    y = dict(x, account="B", source="Statement B", receipt="rx", quantity=30.0, symbol="NEW.US")
    item = dict(
        reference="one",
        lot="lot",
        lot_cost=2000.0,
        lot_quantity=100.0,
        origin=x,
        destination="B",
        received=[y, y],
        ratio=2.0,
        action_source="issuer",
        confirmed=True,
    )
    result = PortfolioService().review(dict(transfers=[item, item]))["transfers"]["rows"]
    assert len(result) == 1 and result[0]["cost_usd"] == 300 and result[0]["in_transit"] == 10
    for leg in (x, y):
        leg["fx"] = 7.0
        with pytest.raises(ValueError, match="USD"):
            PortfolioService().review(dict(transfers=[item]))
        leg["fx"] = 1.0
    assert result[0]["statements"][1]["source"] == "Statement B"
    item["received"] = []
    assert PortfolioService().review(dict(transfers=[item]))["transfers"]["rows"][0]["status"] == "pending_review"
    event = dict(
        event="d",
        kind="dividend",
        source="issuer",
        symbol="DEMO.US",
        ex="2026-09-08",
        pay="2026-09-10",
        currency="USD",
        status="receivable",
        eligible=100.0,
        unit_amount=1.0,
    )
    paid = dict(event="d", source="book", receipt="payment", currency="USD", amount=60.0, fx=1.0, at="2026-09-11")
    plan = dict(
        account="A",
        settled_usd=0.0,
        as_of="2026-09-11",
        horizon=30,
        events=[event, event],
        receipts=[paid, paid],
        periods=[
            dict(
                id="cash", day=paid["at"], amount_usd=100.0, actual_day=paid["at"], actual_usd=60.0, receipt="payment"
            ),
            dict(id="withdraw", day="2026-09-14", amount_usd=-80.0),
        ],
    )
    result = PortfolioService().review(dict(income=plan))["income"]
    annotated = PortfolioService().review(dict(income=dict(plan, scope_note="dividend budget only")))["income"]
    assert annotated.pop("scope_note") == "dividend budget only" and annotated == result
    for invalid in (dict(scope_note="x" * 241), dict(scope_note={"account": "B"}), dict(paid_twice=True)):
        with pytest.raises(ValueError):
            PortfolioService().review(dict(income=dict(plan, **invalid)))
    assert result["events"][0]["receivable"] == 40 and result["rows"][-1]["shortfall"] == 20

    for pay in ("2026-09-07", "2026-09-12"):
        with pytest.raises(ValueError, match="payment dates"):
            PortfolioService().review(dict(income=dict(plan, events=[event, dict(event, pay=pay)])))
    earlier = PortfolioService().review(dict(income=dict(plan, events=[dict(event, pay="2026-09-12")])))["income"]
    assert earlier["events"][0]["before_pay_date"] and earlier["rows"][-1]["shortfall"] == 20
    assert not result["events"][0]["before_pay_date"]

    plan["events"] += [
        dict(event, event="future", status="forecast", ex="2026-11-05", pay="2026-11-10"),
        dict(event, event="unknown", pay=None),
    ]
    result = PortfolioService().review(dict(income=plan))["income"]
    assert [v["event"] for v in result["events"]] == ["d", "unknown"]
    assert result["events"][0]["late"] and result["events"][1]["payment_date"] == "unknown"
    assert sum(v.get("actual_usd") or 0 for v in result["funding"]) == 60
    assert len(PortfolioService().review(dict(income=dict(plan, horizon=90)))["income"]["events"]) == 3

    demo = example()
    plan.update(
        account="account_1",
        as_of="2026-12-28",
        periods=[dict(id="w", day="2026-12-29", amount_usd=-80.0)],
        events=[event],
        receipts=[dict(paid, at="2026-12-28", amount=30.0, receipt=k) for k in ("a", "b")],
    )
    demo["income"] = plan
    for _ in range(2):
        data = PortfolioService().review(demo)["income"]
        demo["flows"] = [
            dict(
                account="account_1",
                listing="US:TEST",
                lot=1,
                source="income",
                settled_usd=0.0,
                reserve_usd=0.0,
                sessions=1,
                periods=data["funding"],
            )
        ]
        paths = PortfolioService().review(demo)["flows"]["rows"]
        assert [v["shortfall"] for v in paths if v["flow"] < 0] == [20.0, 20.0]
        assert sum(v["flow"] for v in paths if v["flow"] > 0) == 120.0
    plan["receipts"] = [paid]
    old = PortfolioService().review(demo)["income"]
    assert old["archived"][0]["receipt"] == "payment" and len(old["funding"]) == 1


def test_cny_delivery_and_missing_quote():
    day = "2025-04-02T06:50Z"
    contract = "RB2505.SHFE"
    q = dict(contract=contract, received=day, bid=3165., ask=3166., expiry="2025-05-15", margin=3000.)
    r = dict(at=day, effective=day, contract=contract, target=1, quotes=[q])
    f = dict(currency="CNY", continuous="RB", source="synthetic", cash=6000., stale_seconds=60, rows=[r])
    calc = PortfolioService().review
    result = calc(dict(futures=f))["futures"]
    assert result["currency"] == "CNY"
    assert result["rows"][0]["trades"][0]["fee"] == pytest.approx(3.166)
    assert result["rows"][0]["equity"] == pytest.approx(5986.834)
    q["ask"] = None
    assert calc(dict(futures=f))["futures"]["rows"][0]["reason"] == "missing_quote"
    with pytest.raises(ValueError):
        calc(dict(futures=dict(f, currency="USD")))
    q["contract"] = "RB2505.DCE"
    with pytest.raises(ValueError):
        calc(dict(futures=f))
