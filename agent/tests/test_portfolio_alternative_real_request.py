"""Regression from the real Seed Paper request: whole-share sales past a soft goal."""

from datetime import UTC, datetime
from contextlib import closing
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.portfolio_routes import register_portfolio_routes
from src.paper.ledger import Ledger
from src.portfolio.service import PortfolioService
from src.projects import ProjectStore
from src.projects.thesis_case import write


@pytest.fixture
def request_case(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Isolated request regression", "USD", 5000, datetime(2026, 1, 2, tzinfo=UTC),
                            request_id="source", automatic=False)
        with ledger.transaction() as db:
            for symbol, qty in (("AAPL.US", 8), ("SPY.US", 5)):
                db.execute("INSERT INTO symbols VALUES(?, 'us', 'USD', NULL, 0)", (symbol,))
                db.execute("INSERT INTO positions(account_id,symbol,market,currency,qty,available_qty,avg_cost) "
                           "VALUES(?,?,'us','USD',?,?, '0')", (aid, symbol, qty, qty))
    # Keep the research revision visible at valuation and all planned sessions
    # strictly later, even when the suite runs after the historical scenario.
    monkeypatch.setattr("src.projects.store.now_iso", lambda: "2026-12-28T21:00:00+00:00")
    with closing(ProjectStore()) as store:
        project = store.create_project("Candidate request regression")
        idea = store.create_idea(project.project_id, kind="hypothesis", title="User's MSFT scenario", source="user",
                                 instruments=["MSFT.US"])
        revision = write(store, idea, dict(schema="theme/v1", input=dict(
            source="Yahoo 2026-12-24 close; real request ed990d161be8 seq314, manual valuation scenario",
            tests=[dict(metric="close", op="gt", value=0)], cutoffs=["2026-12-24T21:00Z"],
            rows=[dict(symbol="MSFT.US", day="2026-12-24", available_at="2026-12-24T21:00Z",
                       values=dict(close=466.63))])), "user")["revision"]
    at = "2026-12-29T21:00:00+00:00"
    payload = dict(paper_account=aid, paper_marks=dict(at=at, prices={"AAPL.US": 345.67, "SPY.US": 740.23},
                       source="Manual valuation using Yahoo 2026-12-24 closes; not live quotes"),
                   candidates=[dict(symbol="MSFT.US", currency="USD", account="account_1", minimum_fee_usd=0,
                       price=466.63, at=at, source="Same historical quote scenario", lot=1, settled_usd=5000,
                       eligible=True, pin=dict(idea=idea.idea_id, revision=revision))],
                   plan=dict(targets={"US:AAPL": .35, "US:SPY": .25, "US:MSFT": .1, "CASH": .3},
                             fee_bps=10, max_weight=.25, turnover_limit=2, find_alternative=True))
    return path, aid, payload


def test_actual_price_request_can_sell_two_shares_to_meet_hard_cap(request_case):
    path, aid, payload = request_case
    app = FastAPI()
    register_portfolio_routes(app)
    response = TestClient(app).post("/api/portfolio/review", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["candidates"][0]["gaps"] == []
    assert result["candidates"][0]["project"].startswith("prj_")
    assert result["candidates"][0]["pin"]["revision"] == payload["candidates"][0]["pin"]["revision"]
    assert next(r for r in result["allocation"]["rows"] if r["id"] == "US:AAPL")["target"] == .35
    alternative = result["alternative"]
    assert alternative["status"] == "feasible"
    amounts = {key: sum(r["quantity"] for r in alternative["rows"] if r["id"] == key)
               for key in ("US:AAPL", "US:SPY", "US:MSFT")}
    assert amounts == {"US:AAPL": 0, "US:SPY": -2, "US:MSFT": 2}
    assert all(w <= .25 + 1e-9 for k, w in alternative["weights"].items() if k != "CASH")
    assert alternative["shortfall"]["US:SPY"] > 0
    assert result["allocation"]["plans"][-1]["violations"] == []
    with Ledger.open(path) as ledger:
        assert ledger.cash(aid, "USD") == Decimal("5000")
        assert dict(ledger.connection.execute("SELECT symbol,qty FROM positions")) == {"AAPL.US": 8, "SPY.US": 5}


@pytest.mark.parametrize("limits", [dict(no_sell=True), dict(turnover_limit=.1), dict(new_cash=1000)])
def test_whole_lot_alternative_keeps_original_hard_limits(request_case, limits):
    _, _, payload = request_case
    payload["plan"].update(limits)
    assert PortfolioService().review(payload)["alternative"]["status"] == "infeasible"


def cash_plan(payload, periods, **kw):
    payload["plan"]["max_weight"] = 1.0
    payload["flows"] = [dict(account="account_1", listings=["US:AAPL", "US:SPY", "US:MSFT"],
                             settled_usd=5000.0, reserve_usd=0.0, lot=1, sessions=1,
                             source="Explicit local constant-quote funding scenario", periods=periods, **kw)]
    return payload


def test_shared_cash_plan_credits_one_deposit_for_three_securities(request_case):
    path, aid, payload = request_case
    original = path.read_bytes()
    periods = [dict(id="incoming", day="2026-12-31", amount_usd=1000.0)]
    result = PortfolioService().review(cash_plan(payload, periods))
    for name in ("once", "staged"):
        rows = [r for r in result["flows"]["rows"] if r["plan"] == name]
        assert sum(r["credited"] for r in rows) == 1000
        assert rows[-1]["nav"] == pytest.approx(11466.51 + 1000 - rows[-1]["fees"])
        assert next(r for r in rows if r["entries"])["flow_basis"] == "planned_projection"
        assert rows[0]["target_basis"] == "account_nav"
        assert rows[0]["quote_basis"] == "constant_snapshot"
        assert set(rows[-1]["holdings"]) == {"US:AAPL", "US:SPY", "US:MSFT"}
        assert rows[-1]["settled_usd"] >= 0 and abs(sum(rows[-1]["weights"].values()) - 1) < 1e-9
    assert path.read_bytes() == original


def test_shared_plan_reserves_withdrawal_and_does_not_advance_unsettled_sales(request_case):
    _, _, payload = request_case
    periods = [dict(id="first", day="2026-12-30", amount_usd=0.0),
               dict(id="withdraw", day="2026-12-31", amount_usd=-1000.0),
               dict(id="incoming", day="2027-01-04", amount_usd=2000.0)]
    result = PortfolioService().review(cash_plan(payload, periods))
    rows = [r for r in result["flows"]["rows"] if r["plan"] == "staged"]
    first = next(r for r in rows if r["day"] == "2026-12-30")
    assert first["reserve_usd"] == 1000
    assert first["unsettled"] > 0 and first["settled_usd"] >= 1000
    assert first["nav"] == pytest.approx(11466.51 - first["fees"])
    outgoing = next(r for r in rows if r["day"] == "2026-12-31")
    assert outgoing["release"] > 0 and outgoing["withdrawn"] == 1000
    assert outgoing["credited"] == 0 and outgoing["shortfall"] == 0
    assert rows[-1]["day"] == "2027-01-04" and rows[-1]["credited"] == 2000
    assert sum(r["flow"] for r in rows) == 1000


def test_shared_cash_receipts_replace_plans_and_reject_duplicates(request_case):
    _, _, payload = request_case
    period = dict(id="one", day="2026-12-31", amount_usd=2000.0,
                  actual_day="2027-01-04", actual_usd=1000.0, receipt="receipt-x")
    actual = PortfolioService().review(cash_plan(payload, [period]))["flows"]["rows"]
    assert all(r["day"] == "2027-01-04" for r in actual if r["entries"])
    assert all(r["credited"] == 0 for r in actual if r["day"] < "2027-01-04")
    assert all(sum(v["credited"] for v in actual if v["plan"] == name) == 1000 for name in ("once", "staged"))
    with pytest.raises(ValueError, match="distinct dated receipt"):
        PortfolioService().review(cash_plan(payload, [period, dict(period, id="two")]))
    different = PortfolioService().review(cash_plan(payload, [period, dict(period, id="two", receipt="receipt-y")]))
    assert sum(r["credited"] for r in different["flows"]["rows"] if r["plan"] == "staged") == 2000


def test_legacy_repeated_account_guard_and_shared_risk_constraints_remain(request_case):
    _, _, payload = request_case
    cash_plan(payload, [dict(id="cash", day="2026-12-31", amount_usd=0.0)])
    payload["flows"].append(dict(payload["flows"][0], listing="US:AAPL", listings=[]))
    with pytest.raises(ValueError, match="one account per target"):
        PortfolioService().review(payload)
    payload["flows"].pop()
    payload["plan"].update(max_weight=.25, no_sell=True)
    rows = PortfolioService().review(payload)["flows"]["rows"]
    assert any((r["reason"] or "").startswith("infeasible") for r in rows)
    assert all(r["trades"] == [] for r in rows)


def test_shared_year_end_sale_stays_unsettled_until_january_fourth(request_case):
    _, _, payload = request_case
    periods = [dict(id="withdraw", day="2026-12-31", amount_usd=-1000.0),
               dict(id="incoming", day="2027-01-04", amount_usd=2000.0)]
    rows = PortfolioService().review(cash_plan(payload, periods))["flows"]["rows"]
    first = next(r for r in rows if r["plan"] == "staged" and r["day"] == "2026-12-31")
    assert first["withdrawn"] == 1000 and first["credited"] == 0
    assert first["unsettled"] > 0 and first["due"] == "2027-01-04"
    buys = sum(t["quantity"] * t["price"] + t["fee"] for t in first["trades"] if t["quantity"] > 0)
    assert first["settled_usd"] == pytest.approx(4000 - buys)
    released = next(r for r in rows if r["plan"] == "staged" and r["day"] == "2027-01-04")
    assert released["release"] == first["unsettled"]
    assert released["nav"] == pytest.approx(11466.51 + 1000 - released["fees"])


def test_shared_cash_refuses_to_offset_two_accounts(request_case):
    from copy import deepcopy
    from src.portfolio.review import sample_snapshot
    from src.portfolio.review_flows import Schedule
    from src.portfolio.review_flow_account import shared_schedule
    _, _, payload = request_case
    cash_plan(payload, [dict(id="cash", day="2026-12-31", amount_usd=0.0)])
    snapshot = sample_snapshot()
    snapshot["accounts"].append(deepcopy(snapshot["accounts"][0]))
    with pytest.raises(ValueError, match="do not net funds across accounts"):
        shared_schedule(Schedule.model_validate_json(__import__("json").dumps(payload["flows"][0])),
                        snapshot, {}, None, [], None)


def test_real_shared_flow_tool_pages_both_original_and_alternative(request_case):
    import json
    from src.config.limits import TOOL_RESULT_LIMIT
    from src.tools.portfolio_tool import PortfolioSummaryTool
    _, _, payload = request_case
    periods = [dict(id="withdraw", day="2026-12-31", amount_usd=-1000.0),
               dict(id="incoming", day="2027-01-04", amount_usd=2000.0)]
    cash_plan(payload, periods)
    expected = PortfolioService().review(payload)
    assert expected["flows"]["target_source"] == "requested_targets"
    assert expected["flows"]["target_weights"] == payload["plan"]["targets"]
    assert expected["alternative"]["flows"]["target_source"] == "initial_alternative_weights"
    assert expected["alternative"]["flows"]["target_weights"] == expected["alternative"]["weights"]
    actual, alternate, inputs = [], [], dict(review=payload)
    tool = PortfolioSummaryTool()
    for _ in range(100):
        raw = tool.execute(**inputs)
        assert len(raw) <= TOOL_RESULT_LIMIT
        page = json.loads(raw)
        assert page["status"] == "ok", page
        actual.extend(page["flows"]["rows"])
        alternate.extend(page["alternative"]["flows"]["rows"])
        if "next_page_cursor" not in page:
            break
        inputs["page_cursor"] = page["next_page_cursor"]
    else:
        pytest.fail("shared cash paging did not finish")
    assert actual == expected["flows"]["rows"]
    assert alternate == expected["alternative"]["flows"]["rows"]


@pytest.mark.parametrize("key", ["settled_usd", "reserve_usd"])
def test_funding_schema_rejects_negative_cash_and_reserve(request_case, key):
    from pydantic import ValidationError
    from src.portfolio.review import Review
    import json
    _, _, payload = request_case
    cash_plan(payload, [dict(id="cash", day="2026-12-31", amount_usd=0.0)])
    payload["flows"][0][key] = -1.0
    with pytest.raises(ValidationError):
        Review.model_validate_json(json.dumps(payload))


def test_real_structured_tree_uses_one_parent_budget_and_aliases(request_case):
    _, aid, payload = request_case
    payload["tree"] = [dict(id="root", share=1.0, accounts=["account_1"]),
        dict(id="equity", parent="root", share=.6),
        dict(id="fund", parent="root", share=.25, listing="US:SPY"),
        dict(id="cash", parent="root", share=.15, listing="CASH"),
        dict(id="apple", parent="equity", share=.5, listing="US:AAPL"),
        dict(id="microsoft", parent="equity", share=.5, listing="US:MSFT")]
    result = PortfolioService().review(payload)
    assert result["tree"]["targets"] == {"US:AAPL": .3, "US:MSFT": .3, "US:SPY": .25, "CASH": .15}
    assert all(row["allowed"] == ["account_1"] for row in result["tree"]["rows"])
    payload["tree"][0]["accounts"] = [aid]
    with pytest.raises(ValueError, match="captured aliases"):
        PortfolioService().review(payload)
    payload["tree"][0]["accounts"] = ["account_1"]
    payload["tree"][3].pop("listing")
    with pytest.raises(ValueError, match="leaf needs listing"):
        PortfolioService().review(payload)


def test_stock_pool_pin_date_is_not_silently_converted_to_a_paper_decision(request_case):
    _, _, payload = request_case
    payload["candidates"][0]["pin"]["day"] = "2026-12-24"
    with pytest.raises(ValueError, match="uses only idea and revision"):
        PortfolioService().review(payload)


def test_field_discovery_cannot_replace_the_paged_calculation():
    import json
    from src.tools.portfolio_tool import PortfolioSummaryTool
    result = json.loads(PortfolioSummaryTool().execute(review=dict(fields="flows"), page_cursor="old"))
    assert result["status"] == "error" and "repeat the entire original review" in result["message"]


def test_theme_pin_and_paper_fingerprint_have_distinct_owners(request_case):
    _, _, payload = request_case
    service = PortfolioService()
    sid = service.review(payload)["snapshot_id"]
    with pytest.raises(ValueError, match="snapshot_unavailable: .*paper_account.*paper_marks"):
        service.review(dict(snapshot_id=sid))
    candidate = payload["candidates"][0]
    candidate["pin"]["version"] = "a" * 64
    with pytest.raises(ValueError, match="version_mismatch: .*theme/v1.*idea and revision"):
        service.review(dict(payload, snapshot_id=sid))
    del candidate["pin"]["version"]
    assert service.review(dict(payload, snapshot_id=sid))["snapshot_id"] == sid
    payload["paper_marks"]["prices"]["AAPL.US"] += .01
    with pytest.raises(ValueError, match="prices changed"):
        service.review(dict(payload, snapshot_id=sid))


def test_hong_kong_equity_fx_is_an_included_component():
    from types import SimpleNamespace
    from src.portfolio.review_joint import Joint, revalue

    case = Joint(account="account_1", days=1, rate=.04, vol_change=.05, fx_changes={"HKD": -.02}, legs=[
        dict(contract="AAPL261228C00347500", kind="call", symbol="AAPL.US", currency="USD", contracts=-1,
             delivery="physical", strike=347.5, expiry="2026-12-28", volatility=.25, spot=345.67,
             source="local test", verified_at="2026-12-27T07:34:08Z", multiplier=100)])
    snapshot = dict(accounts=[{}], fx=dict(rates=dict(USD=1, HKD=7.836100101470947)),
                    totals=dict(usd=84567), created_at="2026-12-27T07:34:08Z")
    plan = SimpleNamespace(shocks={"HK:700": -.1, "US:AAPL": -.08})
    allocation = dict(nav=84567, plans=[dict(plan="target", feasible=True, fees=0,
                      weights={"HK:700": .1, "US:AAPL": .4, "CASH": .5})])
    book = dict(rows=[dict(id="US:AAPL", kind="equity", currency="USD")])
    r = revalue(case, snapshot, book, plan, allocation, [dict(id="HK:700", currency="HKD")])["rows"][0]
    assert r["equity_fx_included"] == pytest.approx(8456.7 * .9 * -.02)
    assert r["equity"] == pytest.approx(84567 * (.1 * -.118 + .4 * -.08))
    assert r["pnl"] == pytest.approx(r["equity"] + r["options"])
    assert r["nav"] == pytest.approx(84567 + r["pnl"])


def test_saved_readonly_annotations_cannot_replace_security_or_calculation(request_case):
    _, _, data = request_case
    service = PortfolioService()
    original = service.review(data)
    data.update(snapshot_id=original["snapshot_id"], mode="read_only")
    data["candidates"][0]["id"] = "US:MSFT"
    assert service.review(data)["alternative"] == original["alternative"]
    with pytest.raises(ValueError, match="read_only"):
        service.review(dict(data, mode="trade"))
    with pytest.raises(ValueError, match="Extra inputs"):
        service.review(dict(data, alternative={"status": "feasible"}))
    data["candidates"][0]["id"] = "US:AAPL"
    with pytest.raises(ValueError, match="candidate.id must match"):
        service.review(data)


def test_combined_stress_paging_never_substitutes_a_different_target():
    import json
    from copy import deepcopy
    from src.tools.portfolio_tool import _portfolio_page, TOOL_RESULT_LIMIT

    def row(plan, pnl):
        return dict(plan=plan, date="2026-12-28", feasible=True, equity=pnl - 105,
                    equity_fx_included=-82, options=105, pnl=pnl, margin=0, shortfall=0, gaps=[],
                    deliveries=["x" * 2400])

    source = dict(joint=dict(rows=[row("hold", -2660), row("target", -3658),
                                  row("rounded", -3201), row("alternative", -3201)]))
    args = dict(review={"snapshot_id": "sample"})
    result = _portfolio_page(deepcopy(source), None, args)
    assert len(result) <= TOOL_RESULT_LIMIT
    page = json.loads(result)
    assert page["joint"]["hold_vs_alternative"]["alternative"]["pnl"] == -3201
    tail = json.loads(_portfolio_page(deepcopy(source), page["next_page_cursor"], args))
    assert tail["joint"]["rows"][-1] == source["joint"]["rows"][-1]
    source["joint"]["rows"][-1]["gaps"] = ["unverified_contract"]
    assert "hold_vs_alternative" not in json.loads(_portfolio_page(source, None, args))["joint"]
