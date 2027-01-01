"""Read-only integration tests with dated synthetic evidence."""

import json
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.portfolio_routes import register_portfolio_routes
from src.portfolio.service import PortfolioService
from src.portfolio.review import example, sample_snapshot
from src.portfolio.rebalance import propose_rebalance
from src.portfolio.review_scenarios import Plan, scenarios
from src.tools._arguments import normalize_tool_run_dir
from src.tools.portfolio_tool import PortfolioSummaryTool


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    return PortfolioService().review


def test_review_through_router_and_agent(run):
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app)
    endpoint = "/api/portfolio/review"
    payload = client.post(endpoint, json={"example": True}).json()["input"]
    response = client.post(endpoint, json=payload)
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    assert result == run(payload)
    assert result["mode"] == "read_only"
    tool = PortfolioSummaryTool()

    def invoke(directory, **kwargs):
        return json.loads(tool.execute(**normalize_tool_run_dir({"review": payload, **kwargs}, directory)))

    assert invoke("/tmp/first", snapshot_id="sample")["status"] == "error"
    assert invoke("/tmp/first", history_limit=1)["status"] == "error"
    mixed = invoke("/tmp/first", history_limit=2000, review={"fields": "history"})
    assert mixed["status"] == "error" and "Remove history_limit" in mixed["message"]
    mixed = invoke("/tmp/first", review={"fields": "history", "history": {}})
    assert mixed["status"] == "error" and "remove fields" in mixed["message"]
    assert invoke("/tmp/first", review={"fields": "history"})["status"] == "ok"
    assert invoke("/tmp/first", review={"fields": ["list"]})["schema"]["fields"]
    assert invoke("/tmp/first", review={"fields": ["plan", "tree"]})["status"] == "error"
    assert "budget" in invoke("/tmp/first", review={"fields": "tree"})["schema"]["usage"]
    agent = invoke("/tmp/first")
    plans = agent["allocation"]["plans"]
    rows = agent["allocation"]["rows"]
    while agent.get("next_page_cursor"):
        cursor = agent["next_page_cursor"]
        agent = invoke("/tmp/next", page_cursor=cursor)
        rows.extend(agent["allocation"]["rows"])
        plans.extend(agent["allocation"]["plans"])
        assert json.loads(tool.execute(review={"snapshot_id": "sample"}, page_cursor=cursor))["status"] == "error"
    assert rows == result["allocation"]["rows"]
    assert plans == result["allocation"]["plans"]
    assert not result["accounts"][0]["write_verified"]
    assert result["accounts"][0]["environment"] == "paper"
    assert client.post(endpoint, json={"snapshot_id": "missing"}).status_code == 400
    assert client.post(endpoint, json={"action": "send"}).status_code == 400


def test_coverage_and_asof(run):
    data = example()
    r = run(data)["book"]
    assert (r["coverage"], r["cash_weight"]) == (0.25, 0.45)
    assert sum(x["basket"] or 0 for x in r["rows"]) == 1
    x = next(r for r in r["lookthrough"] if r["id"] == "US:DEMO")
    assert x["weight"] == 0.07 and len(x["contributions"]) == 3
    assert sum(p["usd"] for p in r["residual"]) == 2800
    data["disclosures"][1]["available_at"] = "2027-01-01T10:00Z"
    assert run(data)["book"]["residual"][1]["reason"] == "unsupported_or_unavailable"
    data["disclosures"][0]["holdings"] *= 2
    with pytest.raises(ValueError, match="duplicate_constituent"):
        run(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", "Feed A"),
        ("currency", "HKD"),
        ("symbol", "DEMO.HK"),
        ("at", "2026-12-25T10:00Z"),
        ("session", "after"),
        ("adjustment", "split"),
        ("unit", "lot"),
    ],
)
def test_quote_comparison(run, field, value):
    data = example()["quotes"]
    assert run(dict(quotes=data))["quotes"]["difference"] == pytest.approx(0.1)
    data[1][field] = value
    assert run(dict(quotes=data))["quotes"]["difference"] is None
    assert run(dict(quotes=[data[0], None]))["quotes"]["conflicts"]


def test_same_us_close_at_display_precision_keeps_the_original_marks(run):
    pair = example()["quotes"]
    for q, price in zip(pair, (740.22998046875, 740.23)):
        q.update(symbol="SPY.US", currency="USD", session="close", price=price)
    result = run(dict(quotes=pair))["quotes"]
    assert [r["display_price"] for r in result["rows"]] == [740.23, 740.23]
    assert result["rows"][0]["price"] == 740.22998046875
    assert result["difference"] == 0 and result["raw_difference"] > 0
    pair[1]["price"] = 740.235
    assert run(dict(quotes=pair))["quotes"]["difference"] == 0.01


def test_tracking_error_not_difference(run):
    data = example()["funds"]
    row = run(dict(funds=data))["funds"]["rows"][0]
    assert row["tracking_error"] is not None and row["spread"] and row["premium"]
    data[1]["quote_at"] = None
    for d in data:
        d["periods"] = d["periods"][:1]
    row = run(dict(funds=data))["funds"]["rows"][0]
    assert row["tracking_error"] is row["spread"] is row["premium"] is None
    data[1]["benchmark"] = "price index"
    with pytest.raises(ValueError):
        run(dict(funds=data))


def test_no_sale_plan_does_not_inherit_ideal_stress():
    snapshot = sample_snapshot()
    rows = [snapshot["positions"][0], snapshot["positions"][-1]]
    for row, qty in zip(rows, (0.6, 0.4)):
        row.update(quantity=qty, market_value_usd=100 * qty, market_value=100 * qty)
    snapshot.update(
        positions=rows,
        combined_holdings=PortfolioService._combine_holdings(rows),
        valuation={"cash_usd": 10},
        totals={"usd": 110, "display": 110},
    )
    snapshot["accounts"][0].update(total_usd=110, cash_usd=10)
    plan = Plan(
        targets={"US:DEMO": 0.5, "US:TEST": 0.5},
        shocks={"US:DEMO": -0.1, "US:TEST": 0},
        new_cash=10,
        no_sell=True,
        fee_bps=0,
        turnover_limit=1,
    )
    proposal = propose_rebalance(snapshot, plan.targets)

    def result():
        return {p["plan"]: p for p in scenarios(proposal, plan, set(plan.targets))["plans"]}

    p = result()
    assert p["hold"]["stress"] == pytest.approx(-6)
    assert p["target"]["stress"] == pytest.approx(-5.5)
    assert p["target"]["sells"] == 5 and p["target"]["buys"] == 15
    assert p["target"]["violations"] == ["no_sell", "new_cash"]
    cash = p["cash_only"]
    assert cash["feasible"] and cash["buys"] == 10 and cash["sells"] == 0
    assert cash["stress"] == pytest.approx(-6) and cash["delta"] == pytest.approx(0)
    assert cash["deviation"] == pytest.approx(5 / 110)
    plan.band = 15 / 110
    assert result()["band"]["traded"] == 0
    plan.fee_bps = 10
    plan.band = 0.01
    plan.turnover_limit = 0.02
    p = result()
    assert p["limited"]["turnover"] == pytest.approx(0.02)
    assert "outside_band" in p["cash_only"]["violations"]
    assert p["cash_only"]["buys"] + p["cash_only"]["fees"] == pytest.approx(10)


def test_stale_fx_and_options(run, monkeypatch):
    sample = sample_snapshot()
    sample["fx"]["stale"] = True
    monkeypatch.setattr("src.portfolio.review.sample_snapshot", lambda: sample)
    data = example()
    data["options"].append(dict(data["options"][0], delivery="unknown"))
    result = run(data)
    assert result["allocation"]["blocked"]
    a, b, c, d, e = result["options"]
    assert (a["shares_after"], a["cash_after"]) == (0, 10000)
    assert (b["shares_after"], b["cash_after"]) == (100, 0)
    assert c["outcome"] == "worthless"
    assert (d["shares_delta"], d["cash_delta"]) == (0, -1000)
    assert e["reason"] == "unverified_contract"


def test_recovery_never_resends(run):
    d = example()["execution"]
    result = run(dict(execution=d))["execution"]
    assert result["first"]["stage"] == "fill" and not result["resend"]
    assert "unknown_fill" in result["recovery"]
    d["actual"]["events"][2]["status"] = "unknown"
    assert run(dict(execution=d))["execution"]["unknown"] == 1
    d["actual"]["version"] = "other"
    assert run(dict(execution=d))["execution"]["conflicts"] == ["version"]


def test_two_formats_restart_late_fill_and_cancel(run):
    d = example()["imports"]
    r = run(dict(imports=d))["imports"]
    assert r["status"] == "unknown" and r["cursor"] is None
    assert r["duplicates"] == 1 and r["positions"] == {"DEMO.US": 6}
    order = r["orders"][0]
    assert (order["fees"], order["resting"], order["unfilled"]) == (0.6, 0, 4)
    header, *lines = d["csv_text"].splitlines()
    d["csv_text"] = "\n".join([header, *reversed(lines)])
    assert PortfolioService().review(dict(imports=d))["imports"] == r
    assert run(dict(imports=dict(d, cutoff="2026-12-21T15:03Z")))["imports"]["deferred"] == 2
    futu = dict(
        d,
        format="futu",
        csv_text=d["csv_text"]
        .replace("datetime", "Date,Time")
        .replace("symbol,side,quantity,price,fee", "Symbol,Side,Quantity,Price,Commission")
        .replace("21T15:01Z,", "21,10:01:00,")
        .replace("21T15:02Z,", "21,10:02:00,"),
    )
    assert run(dict(imports=futu))["imports"]["orders"] == r["orders"]
    d["csv_text"] += "\n" + lines[1].replace("101", "99")
    assert run(dict(imports=d))["imports"]["positions"] is None
    with pytest.raises(ValueError, match="account_scope"):
        run(dict(imports=dict(d, account="B")))


def test_paths_and_lots(run):
    j = example()["journal"]
    row = run(dict(journal=j))["journal"]["rows"][0]
    assert (row["mfe"], row["mae"], row["net"]) == (60, -48, 58.74)
    assert row["rule_net"] == pytest.approx(-1.2)
    j["bars"].pop(0)
    j["rule"]["defined_at"] = "2026-12-24T15:00Z"
    row = run(dict(journal=j))["journal"]["rows"][0]
    assert row["mfe"] is None and row["reason"] == "late_rule"
    d = example()["imports"]
    header = d["csv_text"].splitlines()[0]
    lines = [header]
    for i, (day, side, qty) in enumerate(
        [(21, "buy", 6), (21, "buy", 4), (22, "sell", 3), (23, "sell", 4), (24, "sell", 8)]
    ):
        at = f"2026-12-{day}T15:0{i}Z"
        lines.append(f"Example,A,USD,paper,{at},{at},o{i},{qty},fill,f{i},,DEMO.US,{side},{qty},100,1")
    d["csv_text"] = "\n".join(lines)
    j.update(fills=[], source="Example", use_import=True, start="2026-12-23", lots={"f2": "f1"})
    result = run(dict(imports=d, journal=j))["journal"]
    assert result["prior"] == [dict(lot="f1", close_id="f2", quantity=3)]
    assert sum(r["quantity"] for r in result["rows"]) == 12
    assert result["open_lots"][0]["quantity"] == 5


def test_protected_slices(run):
    d = example()["simulation"]

    def replay():
        return run(dict(simulation=d))["simulation"]["twap"]

    r = replay()
    assert sum(r["schedule"]) == r["bought"] + r["unfilled"] == 30
    assert r["rows"][1]["protected"] == 8 and r["trigger"] == "take" and r["sold"] == 18
    before = deepcopy(d)
    d["bars"][-1].update(low=80)
    assert replay()["reason"] == "ambiguous_bar"
    d["bars"][-1].update(cancel="unknown")
    assert replay()["reason"] == "cancel_unknown"
    assert PortfolioService().review(dict(simulation=before))["simulation"]["twap"] == r


def test_budget_overlaps_and_relative(run):
    d = example()
    d["disclosures"][0]["holdings"][0]["pct_of_net_assets"] = 18
    d["budget"] = dict(
        caps={"US:DEMO": 0.1},
        sleeves=[
            dict(label=f"p{i}", share=0.5, symbol="DEMO.US", day="2026-12-23", mode="absolute", weight=w)
            for i, w in enumerate([0.08, 0.06])
        ],
    )
    result = run(d)
    assert result["budget"]["targets"]["US:DEMO"] == pytest.approx(0.07)
    target = result["allocation"]["plans"][1]
    assert target["checks"][0]["weight"] == pytest.approx(0.11)
    assert target["checks"][0]["reason"] == "cap_exceeded" and not target["feasible"]
    assert target["checks"][0]["unknown"] > 0
    derived = deepcopy(d)
    del derived["plan"]["targets"]
    assert run(derived)["budget"]["targets"] == result["budget"]["targets"]
    del derived["budget"]
    with pytest.raises(ValueError, match="targets"):
        run(derived)
    invalid = deepcopy(d)
    invalid["budget"]["sleeves"][0]["symbol"] = "US:DEMO"
    with pytest.raises(ValueError, match="TICKER.US"):
        run(invalid)
    parts = result["relative"]
    assert [
        parts[k] for k in ("portfolio_return", "benchmark_return", "allocation", "selection", "interaction")
    ] == pytest.approx([0.06, 0.04, 0.008, 0.01, 0.002])
    assert parts["factors"]["style"] + parts["factors"]["specific"] == pytest.approx(0.06) and parts["volatility"] > 0
    d["budget"]["sleeves"][1].update(mode="increment", weight=0.01)
    assert run(d)["budget"]["targets"]["US:DEMO"] == pytest.approx(0.07)
    d["budget"]["sleeves"][1]["day"] = "2026-12-22"
    with pytest.raises(ValueError, match="align dates"):
        run(d)


def test_actions_reuse_and_recovery(run):
    d = example()
    h = d["history"]
    result = run(d)["history"]
    assert (result["remaining"], result["cash"], result["receivable"], result["symbol"]) == (12, 0, 6, "NEW.US")
    assert result["rows"][1]["reference"] == 50
    h["actions"].append(dict(symbol="NEW.US", day="2026-12-24", delist=True, cash=10))
    assert run(d)["history"]["cash"] == 120
    h["listings"].append(dict(h["listings"][0], security="issuer-B"))
    with pytest.raises(ValueError, match="ambiguous"):
        run(d)
    imp = d["imports"]
    imp["csv_text"] = "\n".join(
        line + "," + n for line, n in zip(imp["csv_text"].splitlines(), ["sequence", "2", "1", "1"])
    )
    imp.update(
        cursor=0,
        disconnected_at="2026-12-21T15:00Z",
        restored_at="2026-12-21T15:07Z",
        restored_positions={"DEMO.US": 6},
    )
    recovered = run(dict(imports=imp))["imports"]
    assert recovered["cursor"] == 2 and recovered["status"] == "matched"
    imp["cursor"] = 1
    assert "sequence_gap" in run(dict(imports=imp))["imports"]["conflicts"]


def test_portfolio_to_queue_and_back(run):
    from pathlib import Path

    tape = json.loads((Path(__file__).parents[2] / "frontend/src/components/projects/examples/tape.json").read_text())
    d = dict(execution=example()["execution"], tape=tape)
    tape["depth"]["observations"][0]["target"] = 9
    with pytest.raises(ValueError, match="signed parent"):
        run(d)
    tape["depth"]["observations"][0]["target"] = 10
    pytest.importorskip("nautilus_trader")
    result = run(d)["tape"]
    assert result["parent"]["order"] == "leg1" and result["identical"]
    assert (result["orders"][0]["ahead"], result["orders"][0]["filled"], result["orders"][0]["cancelled"]) == (5, 6, 4)


def test_execution_import_requires_exact_scope(run):
    d = example()
    execution = d["execution"]
    execution["actual"]["events"] = []
    execution["use_import"] = True
    execution["expected"]["events"] = [
        dict(
            key="f1",
            order="o1",
            symbol="DEMO.US",
            stage="fill",
            side="buy",
            quantity=10,
            price=101,
            fee=0.6,
            at="2026-12-21T15:01Z",
        )
    ]
    assert run(d)["execution"]["first"]["differences"] == ["quantity"]
    execution["restart"]["account"] = "other"
    with pytest.raises(ValueError, match="match account"):
        run(d)


def test_account_switch_and_missing_counters(monkeypatch):
    from datetime import datetime, UTC
    from types import SimpleNamespace as NS
    from src.portfolio.review_execution import _quota
    from src.portfolio.store import _login_key
    from src.live.mandate import model, store
    from src.live import daily_count, halt

    now = datetime(2026, 12, 26, tzinfo=UTC)
    mandate = NS(
        schema_version=model.MANDATE_SCHEMA_VERSION,
        consent=NS(broker="alpaca", account_ref="a"),
        hard_caps=NS(max_trades_per_day=5),
    )
    monkeypatch.setattr(store, "load_mandate", lambda broker: mandate)
    monkeypatch.setattr(model, "consent_current", lambda *args: True)
    monkeypatch.setattr(halt, "halt_flag_set", lambda broker: False)
    monkeypatch.setattr(daily_count, "_read_counter", lambda b, day: (day, 3, []))
    a = dict(broker="alpaca", environment="live", binding_key="conn", observed_account_key=_login_key("conn", "a"))
    assert _quota(a, now)["remaining"] == 2
    assert _quota(dict(a, environment="paper"), now) == dict(reason="scope_unverified")
    assert _quota(dict(a, binding_key="new"), now) == dict(reason="account_mismatch")
    monkeypatch.setattr(daily_count, "_read_counter", lambda b, day: (None, 0, []))
    assert _quota(a, now) == dict(limit=5, reason="usage_unknown")


def test_income_calendar_pages_survive_workspace_change(run):
    event = dict(event="d", kind="dividend", source="issuer", symbol="DEMO.US", ex="2026-12-24",
                 pay="2026-12-28", currency="USD", status="receivable", eligible=100, unit_amount=1)
    plan = dict(account="account_1", as_of="2026-12-28", settled_usd=0, horizon=30,
                periods=[dict(id="withdraw", day="2026-12-29", amount_usd=-80)],
                events=[dict(event, event=str(i)) for i in range(32)])
    review = {"income": plan}
    tool = PortfolioSummaryTool()
    args = {"review": review}
    events = []
    for i in range(32):
        data = json.loads(tool.execute(**normalize_tool_run_dir(args, f"/tmp/run-{i}")))
        assert data["status"] == "ok", data
        events.extend(data["income"]["events"])
        if "next_page_cursor" not in data:
            break
        args["page_cursor"] = data["next_page_cursor"]
    assert i > 0 and events == run(review)["income"]["events"]
    plan["horizon"] = 90
    assert json.loads(tool.execute(**normalize_tool_run_dir(args, "/tmp/next")))["status"] == "error"


def test_loss_reduction_uses_signed_gain_and_absolute_baseline():
    from src.portfolio.review_scenarios import stress_change

    change = stress_change(-17.66, -16.25)
    assert change["loss_reduction"] == pytest.approx(1.41)
    assert change["loss_reduction_ratio"] == pytest.approx(1.41 / 17.66)
    assert stress_change(-16.25, -17.66)["loss_reduction"] == pytest.approx(-1.41)
    for args in ((0, -1), (None, -1), (-1, None), (-1, 1)):
        assert stress_change(*args)["loss_reduction_ratio"] is None


def test_local_paper_account_book(run, tmp_path):
    from datetime import UTC, datetime
    from src.paper.ledger import Ledger
    from src.paper.fees import decimal

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir(exist_ok=True)
    with Ledger.open(path) as ledger:
        aid = ledger.create("Local", "USD", 500, datetime(2026, 1, 2, tzinfo=UTC), request_id="paper", automatic=False)
        with ledger.transaction() as db:
            db.execute("INSERT INTO symbols VALUES ('AAPL.US','us','USD',NULL,0)")
            db.execute("INSERT INTO positions(account_id,symbol,market,currency,qty,available_qty,avg_cost)"
                       " VALUES(?,'AAPL.US','us','USD',5,5,'10')", (aid,))
        with pytest.raises(ValueError, match="paper_marks"):
            run(dict(paper_account=aid))
        payload = dict(paper_account=aid, paper_marks=dict(at="2026-09-04T20:00Z", source="file",
                                                           prices={"AAPL.US": 100}))
        preview = run(payload)
        assert preview["book"]["nav_usd"] == 1000
        assert preview["accounts"][0]["environment"] == "paper" and not preview["book"]["issues"]
        payload.update(snapshot_id=preview["snapshot_id"],
                       plan=dict(targets={"US:AAPL":.3, "CASH":.7}, turnover_limit=1, fee_bps=0,
                                 shocks={"US:AAPL":-.1}, find_alternative=True),
                       flows=[dict(account="account_1", listing="US:AAPL", settled_usd=500, reserve_usd=0, lot=1,
                                   sessions=1, source="local", periods=[dict(id="a", day="2026-09-08", amount_usd=50)])])
        app = FastAPI()
        register_portfolio_routes(app)
        result = TestClient(app).post("/api/portfolio/review", json=payload).json()
        assert result["allocation"]["before"] == -50 and result["flows"]["rows"]
        assert json.loads(PortfolioSummaryTool().execute(review=payload))["allocation"]["before"] == -50
        with ledger.transaction():
            ledger.set_cash(aid, "USD", decimal("499"))
        with pytest.raises(ValueError, match="changed"):
            run(payload)
        with pytest.raises(ValueError):
            run(dict(payload, snapshot_id="sample"))


def test_protection_from_workspace_receipts(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.product.result_artifacts import persist_calculation_result

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    roots = FileRoots.from_config(get_env_config().api)
    tool = PortfolioSummaryTool(roots=roots)
    root = tmp_path / "runs" / "receipt"
    symbol = "AAPL.US"

    def pin(rows, basis, adjustment="raw"):
        meta = dict(source="local", quote_currency="USD", volume_unit="shares", adjustment=adjustment,
                    timestamp_basis=basis, timezone="America/New_York")
        saved = persist_calculation_result(json.dumps({symbol: rows, "_provenance": {symbol: meta}}),
                                           root, roots=roots, export_csv=True)
        return json.loads(saved)["_result_file"]["sha256"]

    first = datetime.fromisoformat("2025-01-03T09:30:00-05:00")
    minute = [dict(trade_date=(first+timedelta(minutes=i*5)).isoformat(), low=95 if i else 99,
                   high=103 if i else 105, close=100, volume=100.) for i in range(78)]
    daily = [dict(trade_date=f"2025-01-0{d}", low=95, high=105, close=100, volume=7800.) for d in (2, 3)]
    args = dict(symbol=symbol, currency="USD", participation=.1, slices=2, cash=5000, quantity=20, take=104, stop=96,
                market_result=pin(daily, "session_date"), detail_day="2025-01-03",
                detail_result=pin(minute, "bar_open"))

    def call(**changes):
        return json.loads(tool.execute(review=dict(simulation=dict(args, **changes)), run_dir=str(root)))

    result = call()["simulation"]["twap"]
    assert result["trigger"] == "take" and result["rows"][-1]["trigger_at"].startswith("2025-01-03T09:35")
    assert call(detail_result=pin(minute[:-1], "bar_open"))["simulation"]["twap"]["reason"] == "ambiguous_bar"
    assert call(detail_result=pin(minute, "bar_open", "split_dividend"))["status"] == "error"
    assert call(bars=[])["status"] == "error"
    assert call(detail_result="../other")["status"] == "error"
    assert json.loads(tool.execute(review=dict(simulation=args), run_dir=str(root.parent/"other")))["status"] == "error"
    (root/"tool-results"/args["market_result"]/"result.json").write_text("{}")
    assert call()["status"] == "error"


def test_fee_only_comparison_does_not_invent_total_returns_or_quotes(run):
    data = [dict(symbol=symbol, currency="USD", source="issuer", benchmark="S&P 500 TR",
                 as_of="2026-12-24", periods=[], fee=fee)
            for symbol, fee in (("SPY.US", 0.000945), ("VOO.US", 0.0003))]
    result = run(dict(funds=data))["funds"]
    assert result["matched_return_periods"] == 0 and result["quote_times_aligned"] is False
    a, b = result["rows"]
    assert a["fee"] == 0.000945 and b["fee"] == 0.0003
    for row in (a, b):
        assert row["periods"] == []
        assert row["tracking_error"] is row["spread"] is row["premium"] is None
    data[0]["periods"] = [dict(start="2026-01-01", end="2026-01-31", benchmark_return=0.1)]
    with pytest.raises(ValueError, match="period_mismatch"):
        run(dict(funds=data))
    data[1]["periods"] = data[0]["periods"]
    comparison = run(dict(funds=data))["funds"]
    assert comparison["matched_return_periods"] == 1
    assert comparison["aligned"] is comparison["quote_times_aligned"] is False
    for row in data:
        row.update(periods=[], fee=None)
    with pytest.raises(ValueError, match="Supply dated"):
        run(dict(funds=data))


def test_contract_symbol_must_identify_underlying_and_report_recovery(run):
    options = example()["options"][:1]
    options[0].update(symbol="AAPL", currency="USD")
    with pytest.raises(ValueError, match="exchange-qualified underlying"):
        run(dict(options=options))
    options[0]["symbol"] = "AAPL.US"
    assert run(dict(options=options))["options"][0]["symbol"] == "AAPL.US"


def test_model_delivery_labels_cannot_override_calculations(run):
    raw = example()["options"][0]
    expected = run(dict(options=[raw]))["options"][0]
    labeled = run(dict(options=[dict(raw, case="price shock")]))["options"][0]
    assert labeled == dict(expected, case="price shock")
    with pytest.raises(ValueError):
        run(dict(options=[dict(raw, case="price shock", cash_after=999)]))
