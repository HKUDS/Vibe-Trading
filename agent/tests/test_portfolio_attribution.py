"""Hand-reconciled journal with cash, shares, a split, dividends and fees."""

import json
import zlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.portfolio_routes import register_portfolio_routes, require_auth
from src.personal.store import store
from src.portfolio.attribution import journal_attribution
from src.tools.portfolio_tool import PortfolioSummaryTool

DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
SYMBOL = "AAPL.US"


def _save(*, initial=False, corrupt=None, second=False):
    a, b, c, d = DAYS
    inputs = {
        "cash": "1000",
        "initial": {},
        "flows": {b: "200", c: "-100"},
        "actions": {c: {SYMBOL: {"ratio": "2", "cash": "0"}}},
        "transfers": {b: {SYMBOL: 2}, d: {SYMBOL: -2}},
    }
    records = [
        dict(when=a, symbol=SYMBOL, side="buy", qty=10, price="50", fee="1"),
        dict(when=b, symbol=SYMBOL, side="sell", qty=4, price="54", fee="2"),
        dict(when=b, symbol=SYMBOL, side="dividend", amount="12", fee="1"),
        dict(when=c, symbol=SYMBOL, side="sell", qty=6, price="28", fee="2"),
    ]
    daily = {
        day: dict(cash=str(cash), nav=nav, flow=flow, positions={SYMBOL: dict(qty=n, value=value)})
        for day, cash, nav, flow, n, value in [
            (a, 499, 1019, 0, 10, 520),
            (b, 924, 1364, 304, 8, 440),
            (c, 990, 1260, -100, 10, 270),
            (d, 990, 1206, -54, 8, 216),
        ]
    }
    daily[b]["transfers"] = {SYMBOL: {"qty": 2, "mark": "52"}}
    daily[d]["transfers"] = {SYMBOL: {"qty": -2, "mark": "27"}}
    if initial:
        inputs.update(initial={SYMBOL: {"qty": 10, "avg_cost": "20"}}, cash="499")
        records.pop(0)
    if corrupt == "qty":
        daily[c]["positions"][SYMBOL]["qty"] = 11
    elif corrupt == "flow":
        daily[b]["flow"] = 200
    elif corrupt == "cash":
        daily[c]["cash"] = "989"
    elif corrupt == "nav":
        daily[d]["nav"] = 1207
    elif corrupt == "transfer":
        inputs["transfers"][d][SYMBOL] = -1
    elif corrupt == "balanced_mark":
        daily[d]["positions"][SYMBOL]["value"] += 8
        daily[d]["nav"] += 8
    elif corrupt == "balanced_transfer":
        daily[d]["transfers"][SYMBOL]["mark"] = "28"
        daily[d]["flow"] = -56
    with store() as db, db:
        prices = {SYMBOL: {"dates": DAYS, "columns": ["close"], "rows": [[52], [55], [27], [27]]}}
        prices["SPY.US"] = {"dates": DAYS if corrupt != "calendar" else [a, b, d]}
        if second:
            records.append(dict(when=d, symbol="MSFT.US", side="buy", qty=2, price="50", fee="0"))
            daily[d]["positions"]["MSFT.US"] = dict(qty=2, value=100)
            daily[d]["cash"] = "890"
            prices["MSFT.US"] = {"dates": [d], "columns": ["close"], "rows": [[50]]}
        if corrupt != "missing_history":
            db.execute("INSERT INTO histories VALUES(?,?)", ("v1", zlib.compress(json.dumps({"prices": prices}).encode())))
        db.execute(
            "INSERT INTO studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "v1",
                "source",
                "2026-12-11",
                d,
                "us",
                "{}",
                json.dumps(records),
                json.dumps(daily),
                json.dumps(inputs),
                None,
                None,
            ),
        )


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))


def test_versioned_attribution_and_pinned_period(tmp_path):
    with pytest.raises(ValueError, match="version_unavailable"):
        journal_attribution("unknown")
    assert not (tmp_path / "shadow").exists()
    _save()
    path = tmp_path / "shadow" / "sources.db"
    original = path.read_bytes()
    result = journal_attribution("v1")
    assert [result[k] for k in ("opening", "closing", "cash_flow", "asset_flow")] == [1000, 1206, 100, 50]
    assert result["positions"] == [dict(symbol=SYMBOL, price=50, dividends=12, fees=6, net=56)]
    assert result["twr"] == pytest.approx(1019 / 1000 * 1364 / 1323 * 1260 / 1264 - 1)
    assert result["max_drawdown"] == pytest.approx(1260 / 1264 - 1)
    assert result["net"] == 56
    assert result["curve"][-1]["flow"] == -54
    partial = journal_attribution("v1", DAYS[1], DAYS[2])
    assert partial["opening"] == 1019 and partial["net"] == 37
    assert partial["asset_flow"] == 104 and partial["cash_flow"] == 100
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    client = TestClient(app)
    assert client.get("/api/portfolio/attribution?version=v1").json() == result
    assert client.get("/api/portfolio/attribution?version=other").status_code == 422
    answer = json.loads(PortfolioSummaryTool().execute(journal_version="v1"))
    assert answer["attribution"]["net"] == 56 and "curve" not in answer["attribution"]
    assert path.read_bytes() == original


def test_initial_cost_is_not_the_opening_valuation():
    _save(initial=True)
    result = journal_attribution("v1")
    assert result["opening_close"] == DAYS[0] and result["opening"] == 1019
    assert result["net"] == 37
    with pytest.raises(ValueError, match="outside_coverage"):
        journal_attribution("v1", DAYS[0])


@pytest.mark.parametrize("corrupt", ["qty", "flow", "cash", "nav", "transfer", "balanced_mark", "balanced_transfer", "calendar"])
def test_unreconciled_evidence_has_no_result(corrupt):
    _save(corrupt=corrupt)
    with pytest.raises(ValueError, match="mismatch"):
        journal_attribution("v1")


def test_missing_price_panel_blocks_attribution():
    _save(corrupt="missing_history")
    with pytest.raises(ValueError, match="journal_history_missing"):
        journal_attribution("v1")


STATEMENT = """start,2026-12-07
end,2026-12-10
currency,USD
opening,1000
cash_flow,100
asset_flow,50
dividends,12
fees,6
closing,1206
closing_cash,990
positions,1
qty.AAPL.US,8
"""


def test_independent_statement_catches_offsetting_errors_across_surfaces(tmp_path):
    _save()
    path = tmp_path / "shadow" / "sources.db"
    original = path.read_bytes()
    assert journal_attribution("v1", statement_csv="\ufeff" + STATEMENT)["statement"] == {
        "matched": True, "checked": 8, "differences": [],
    }
    other = STATEMENT.replace("990", "989.99").replace("AAPL", "MSFT").replace("fees,6", "fees,7")
    expected = journal_attribution("v1", statement_csv=other)["statement"]
    assert not expected["matched"]
    assert {d["field"]: d["difference"] for d in expected["differences"]} == {
        "fees": "-1.00", "closing_cash": "0.01", "qty.AAPL.US": "8", "qty.MSFT.US": "-8",
    }
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        route = "/api/portfolio/attribution/statement"
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=other)
        assert client.post(route, json=body).json() == expected
        assert client.post(route, json={**body, "start": DAYS[1]}).status_code == 422
    result = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=other))
    assert result["attribution"]["statement"] == {**expected, "omitted_differences": 0}
    assert path.read_bytes() == original


@pytest.mark.parametrize("bad", [
    "", STATEMENT + "fees,6", STATEMENT + "account,123", STATEMENT + "qty.AAPL.US,8",
    STATEMENT.replace("USD", "HKD"), STATEMENT.replace("positions,1", "positions,0"),
    STATEMENT.replace("fees,6", "fees,6.001"), STATEMENT.replace("fees,6", "fees,NaN"),
    STATEMENT.replace("fees,6", "fees,-6"), STATEMENT.replace("qty.AAPL.US,8", "qty.AAPL.US,0"),
    STATEMENT.replace("opening,1000", ""), STATEMENT.replace("cash_flow,100", "cash_flow,1,000"),
])
def test_incomplete_or_incompatible_statement_never_passes(bad):
    _save()
    with pytest.raises(ValueError, match="statement_"):
        journal_attribution("v1", statement_csv=bad)


@pytest.mark.parametrize("damage", ["flow", "cash", "nav", "qty", "transfer"])
def test_later_window_requires_a_reconciled_opening_chain(damage):
    _save(corrupt=damage)
    with pytest.raises(ValueError, match="mismatch"):
        journal_attribution("v1", DAYS[-1])


def test_initial_inventory_must_explain_first_observed_close():
    _save(initial=True)
    with store() as db, db:
        inputs = json.loads(db.execute("SELECT inputs FROM studies").fetchone()[0])
        inputs["initial"][SYMBOL]["qty"] = 9
        db.execute("UPDATE studies SET inputs=?", (json.dumps(inputs),))
    with pytest.raises(ValueError, match="quantity_mismatch"):
        journal_attribution("v1", DAYS[-1])


def test_later_window_does_not_include_prior_income_or_fees():
    _save()
    report = journal_attribution("v1", DAYS[2])
    assert report["fees"] == 2 and report["dividends"] == 0
    assert report["opening"] == 1364 and report["net"] == -4
    assert report["twr"] == pytest.approx(1260 / 1264 - 1)
    assert [point["date"] for point in report["curve"]] == DAYS[2:]


FX = "USD,EUR\nopening,1\n2026-12-07,1.1\n2026-12-08,1.2\n2026-12-09,1.1\n2026-12-10,1.1\n"


def test_fx_cash_stock_and_income_across_surfaces():
    _save()
    native = journal_attribution("v1", fx_csv=FX, statement_csv=STATEMENT)
    translated = native.pop("translation")
    assert native == journal_attribution("v1", statement_csv=STATEMENT)
    # Local gains 19, 41, -4 and 0 at preceding rates. Closing balances
    # 1019, 1364, 1260 and 1206 get the full change in rate each day.
    assert translated["price"] == 52.8  # 20 + 32 × 1.1 − 2 × 1.2
    assert translated["dividends"] == 13.2
    assert translated["fees"] == 6.7
    assert translated["cash_flow"] == 100
    assert translated["asset_flow"] == 55
    assert translated["fx_effect"] == 112.3
    assert translated["net"] == 171.6
    assert translated["closing"] == 1326.6
    assert translated["opening"] == 1000
    assert translated["twr"] == pytest.approx((1 + native["twr"]) * 1.1 - 1)
    assert translated["max_drawdown"] == pytest.approx(1260 * 1.1 / (1264 * 1.2) - 1)
    assert [r["fx_effect"] for r in translated["curve"]] == [101.9, 136.4, -126, 0]
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        route = "/api/portfolio/attribution/fx"
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], fx_csv=FX)
        assert client.post(route, json=body).json() == translated
        assert client.post(route, json={**body, "fx_csv": ""}).status_code == 422
    result = json.loads(PortfolioSummaryTool().execute(journal_version="v1", fx_csv=FX))
    translated.pop("curve")
    assert result["attribution"]["translation"] == translated


def test_fx_slice_requires_previous_close_and_excludes_earlier_gains():
    _save(initial=True)
    rates = FX.replace("opening,1\n", "")
    result = journal_attribution("v1", fx_csv=rates)["translation"]
    assert result["opening_date"] == DAYS[0]
    assert result["opening"] == 1120.9
    assert result["net"] == 50.7
    with pytest.raises(ValueError, match="journal_fx"):
        journal_attribution("v1", fx_csv=rates.replace(DAYS[0], "opening"))


@pytest.mark.parametrize("bad", [
    FX.replace("USD,EUR", pair) for pair in ["EUR,USD", "USD,USD", "USD,XXX"]
] + [FX.replace("1.2", x) for x in ["0", "-1", "NaN", "1e5", "", "1,2"]]
    + [FX.replace(DAYS[1], DAYS[0]), FX.replace(DAYS[1] + ",1.2\n", ""), FX + "extra,1"])
def test_fx_invalid_or_missing_data_never_falls_back(bad):
    _save()
    with pytest.raises(ValueError, match="journal_fx"):
        journal_attribution("v1", fx_csv=bad)


def test_fx_gap_preserves_unknown_returns_and_missing_tail_names_date():
    _save()
    with store() as db, db:
        daily = {day: dict(cash="0", nav=0, flow=0, positions={}) for day in DAYS}
        daily[DAYS[-1]].update(cash="100", nav=100, flow=100)
        inputs = dict(initial={}, cash="0", flows={DAYS[-1]: "100"})
        db.execute("UPDATE studies SET daily=?, inputs=?, records='[]'", (json.dumps(daily), json.dumps(inputs)))
    with pytest.raises(ValueError, match=DAYS[-1]):
        journal_attribution("v1", fx_csv=FX.rsplit("\n", 2)[0])
    result = journal_attribution("v1", fx_csv=FX)["translation"]
    assert result["twr"] is None and result["max_drawdown"] is None
    assert result["cash_flow"] == result["closing"] == 110
    assert result["net"] == 0


def test_fx_assigns_proceeds_to_cash_after_exit():
    _save()
    with store() as db, db:
        row = db.execute("SELECT daily, records, payload FROM studies JOIN histories USING(version)").fetchone()
        daily, records = json.loads(row["daily"]), json.loads(row["records"])
        snapshot = json.loads(zlib.decompress(row["payload"]))
        other = "MSFT.US"
        snapshot["prices"][other] = dict(dates=DAYS, columns=["close"], rows=[[22], [24], [25], [26]])
        records += [
            dict(when=DAYS[0], symbol=other, side="buy", qty=1, price="20", fee="0"),
            dict(when=DAYS[1], symbol=other, side="sell", qty=1, price="24", fee="0"),
        ]
        daily[DAYS[0]]["positions"][other] = dict(qty=1, value=22)
        for i, day in enumerate(DAYS):
            daily[day]["cash"] = str(int(daily[day]["cash"]) + (4 if i else -20))
            daily[day]["nav"] += 4 if i else 2
        db.execute("UPDATE studies SET daily=?, records=?", (json.dumps(daily), json.dumps(records)))
        db.execute("UPDATE histories SET payload=?", (zlib.compress(json.dumps(snapshot).encode()),))
    result = journal_attribution("v1", fx_csv=FX)["translation"]
    # AAPL closing FX = 52 + 44 - 27. MSFT held only on the first close.
    assert result["positions"] == [
        dict(symbol=SYMBOL, price=52.8, dividends=13.2, fees=6.7, fx_effect=69, net=128.3),
        dict(symbol=other, price=4.2, dividends=0, fees=0, fx_effect=2.2, net=6.4),
    ]
    assert [r["cash_fx"] for r in result["curve"]] == [47.9, 92.8, -99.4, 0]
    assert result["cash_fx"] == 41.3
    assert result["net"] == 176
    assert result["closing"] == 1331
    sliced = journal_attribution("v1", DAYS[1], fx_csv=FX.replace("opening,1\n", ""))["translation"]
    assert sliced["positions"][1] == dict(symbol=other, price=2.2, dividends=0, fees=0, fx_effect=0, net=2.2)


def test_fx_cash_only_and_agent_limits_by_currency():
    _save()
    with store() as db, db:
        daily = {day: dict(cash="100", nav=100, flow=0, positions={}) for day in DAYS}
        inputs = dict(initial={}, cash="100", flows={})
        db.execute("UPDATE studies SET daily=?, inputs=?, records='[]'", (json.dumps(daily), json.dumps(inputs)))
    result = journal_attribution("v1", fx_csv=FX)["translation"]
    assert result["positions"] == []
    assert result["cash_fx"] == result["net"] == result["fx_effect"] == 10

    # Equal native dividends sort by symbol. The later distributions are
    # worth more in the reporting currency and must enter its top 20.
    records = []
    for index in range(24):
        day = DAYS[0] if index < 20 else DAYS[2]
        records.append(dict(when=day, symbol=f"S{index:02}.US", side="dividend", amount="1", fee="0"))
    for day in DAYS:
        balance = 120 if day < DAYS[2] else 124
        daily[day].update(nav=balance, cash=str(balance))
    with store() as db, db:
        db.execute("UPDATE studies SET daily=?, records=?", (json.dumps(daily), json.dumps(records)))
    full = journal_attribution("v1", fx_csv=FX)
    tool = PortfolioSummaryTool()
    page = json.loads(tool.execute(journal_version="v1", fx_csv=FX))
    summary = page["attribution"]
    last = json.loads(tool.execute(journal_version="v1", fx_csv=FX, page_cursor=page["next_page_cursor"]))
    assert "next_page_cursor" not in last
    assert last["attribution"]["positions"] == full["positions"][20:]
    assert last["attribution"]["translation"]["positions"] == full["translation"]["positions"][20:]
    assert summary["positions"] == full["positions"][:20]
    assert summary["translation"]["positions"] == full["translation"]["positions"][:20]
    assert summary["omitted_positions"] == summary["translation"]["omitted_positions"] == 4
    assert summary["positions"][0]["symbol"] == "S00.US"
    assert summary["translation"]["positions"][0]["symbol"] == "S20.US"


def test_mixed_execution_rates_precede_reporting_fx_and_remain_verifiable(tmp_path):
    from src.personal.study import journal

    _save()
    native = journal_attribution("v1", fx_csv=FX, statement_csv=STATEMENT)
    path = tmp_path / "settled.csv"
    path.write_text(
        "datetime,symbol,side,qty,price,amount,fee,price_currency,fee_currency,dividend_currency,fx_EUR,fx_HKD\n"
        f"{DAYS[0]},AAPL,buy,10,40,,8,EUR,HKD,,1.25,0.125\n"
        f"{DAYS[1]},AAPL,sell,4,54,,16,,HKD,,,0.125\n"
        f"{DAYS[1]},AAPL,dividend,0,0,10,1,,,EUR,1.2,\n"
        f"{DAYS[2]},AAPL,sell,6,28,,2,,,,,\n"
    )
    records = journal(path)
    with store() as db, db:
        db.execute("UPDATE studies SET records=?", (json.dumps(records),))
    settled = journal_attribution("v1", fx_csv=FX, statement_csv=STATEMENT)
    assert settled.pop("converted_records") == {"EUR": 2, "HKD": 2}
    assert settled == native
    assert journal_attribution("v1", DAYS[1])["converted_records"] == {"EUR": 1, "HKD": 1}
    assert "converted_records" not in journal_attribution("v1", DAYS[2])
    records[0]["settlement"]["legs"][0]["rate"] = "0.20"
    with store() as db, db:
        db.execute("UPDATE studies SET records=?", (json.dumps(records),))
    with pytest.raises(ValueError, match="journal_settlement_mismatch"):
        journal_attribution("v1", DAYS[2])


def test_returns_resume_in_independent_periods_in_both_currencies():
    _save()
    a, b, c, d = DAYS
    daily = {day: dict(cash=nav, nav=nav, flow=flow, positions={}) for day, nav, flow in [
        (a, 110, 0), (b, 0, -110), (c, 200, 200), (d, 190, 0),
    ]}
    records = [dict(when=day, symbol=SYMBOL, side="dividend", amount=amount, fee=fee)
               for day, amount, fee in [(a, 10, 0), (d, 1, 11)]]
    inputs = dict(initial={}, cash=100, flows={b: -110, c: 200})
    with store() as db, db:
        db.execute("UPDATE studies SET daily=?, inputs=?, records=?",
                   (json.dumps(daily), json.dumps(inputs), json.dumps(records)))
    native = journal_attribution("v1", fx_csv=FX)
    for report, first, last in [(native, .1, -.05), (native["translation"], .21, .95 * 1.1 / 1.2 - 1)]:
        assert report["twr"] is report["max_drawdown"] is None
        assert report["curve"][-1]["twr"] is None
        before, gap, after = report["return_periods"]
        assert before["twr"] == pytest.approx(first)
        assert gap == dict(start=b, end=b, sessions=1, funded=False)
        assert after["twr"] == after["max_drawdown"] == pytest.approx(last)
    assert journal_attribution("v1", start=c)["twr"] == -.05

DAILY = """daily,2026-12-07,1019,499,0,0,0,1
daily,2026-12-08,1364,924,200,104,12,3
daily,2026-12-09,1260,990,-100,0,0,2
daily,2026-12-10,1206,990,0,-54,0,0
"""


def test_daily_statement_localizes_offsetting_fees_and_checks_every_session():
    _save()
    exact = journal_attribution("v1", statement_csv=STATEMENT + DAILY)["statement"]
    assert exact["matched"] and exact["checked"] == 32
    assert exact["daily"]["sessions"] == 4 and exact["daily"]["first_difference"] is None
    swapped = DAILY.replace("12,3\n", "12,2\n").replace("990,-100,0,0,2", "990,-100,0,0,3")
    csv = STATEMENT + "\n".join(reversed(swapped.splitlines()))
    comparison = journal_attribution("v1", statement_csv=csv)["statement"]
    assert not comparison["matched"] and comparison["daily"]["mismatched_sessions"] == 2
    assert comparison["daily"]["first_difference"] == DAYS[1]
    assert [(d["field"], d["difference"]) for d in comparison["differences"]] == [
        ("daily.2026-12-08.fees", "1.00"), ("daily.2026-12-09.fees", "-1.00"),
    ]
    result = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=csv))
    assert result["attribution"]["statement"] == {**comparison, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        route = "/api/portfolio/attribution/statement"
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=csv)
        assert client.post(route, json=body).json() == comparison
        missing = client.post(route, json={**body, "statement_csv": csv.rsplit("\n", 1)[0]})
        assert missing.status_code == 422 and DAYS[0] in missing.json()["detail"]


def test_daily_statement_slice_excludes_prior_sessions():
    _save()
    totals = STATEMENT.replace(DAYS[0], DAYS[1]).replace("opening,1000", "opening,1019").replace("fees,6", "fees,5")
    balances = ["daily," + line.split(",", 1)[1].rsplit(",", 4)[0] for line in DAILY.splitlines()]
    check = journal_attribution("v1", start=DAYS[1], statement_csv=totals + "\n".join(balances[1:]))["statement"]
    assert check["matched"] and check["checked"] == 14
    assert check["daily"]["fields"] == ["closing", "closing_cash"]
    with pytest.raises(ValueError, match="statement_session_mismatch"):
        journal_attribution("v1", start=DAYS[1], statement_csv=totals + DAILY)


@pytest.mark.parametrize("rows", [
    DAILY + DAILY, DAILY.split("\n", 1)[1], DAILY.replace(DAYS[2], "2026-12-13"),
    DAILY.replace("1019,499,0,0,0,1", "1019,499"), DAILY.replace("499", "499.001"),
    DAILY.replace("499", ""), DAILY.replace("12,3\n", "-12,3\n"),
    DAILY.replace("12,3\n", "12,-3\n"), DAILY.replace("1019", "NaN"),
])
def test_daily_statement_never_ignores_incomplete_or_invalid_rows(rows):
    _save()
    with pytest.raises(ValueError, match="statement_"):
        journal_attribution("v1", statement_csv=STATEMENT + rows)


HOLDINGS = """holdings,2026-12-07,1,AAPL.US,10
holdings,2026-12-08,1,AAPL.US,8
holdings,2026-12-09,1,AAPL.US,10
holdings,2026-12-10,1,AAPL.US,8
"""


def test_statement_checks_intermediate_inventory_even_if_every_balance_matches(tmp_path):
    _save()
    correct = journal_attribution("v1", statement_csv=STATEMENT + HOLDINGS)["statement"]
    assert correct["matched"] and correct["checked"] == 16
    assert correct["daily"]["fields"] == ["positions", "qty"]
    rows = HOLDINGS.replace("08,1,AAPL.US,8", "08,1,MSFT.US,8").replace("09,1,AAPL.US,10", "09,1,AAPL.US,5")
    csv = STATEMENT + DAILY + rows
    check = journal_attribution("v1", statement_csv=csv)["statement"]
    assert not check["matched"] and check["checked"] == 41
    assert check["daily"]["mismatched_sessions"] == 2
    assert check["daily"]["first_difference"] == DAYS[1]
    assert [(d["field"], d["difference"]) for d in check["differences"]] == [
        ("daily.2026-12-08.qty.AAPL.US", "8"), ("daily.2026-12-08.qty.MSFT.US", "-8"),
        ("daily.2026-12-09.qty.AAPL.US", "5"),
    ]
    result = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=csv))
    assert result["attribution"]["statement"] == {**check, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=csv)
        assert client.post("/api/portfolio/attribution/statement", json=body).json() == check


def test_statement_counts_each_day_once_including_flat_and_multi_symbol_days():
    _save()
    rows = HOLDINGS.replace("07,1,AAPL.US,10", "07,0").replace("09,1,AAPL.US,10", "09,2,AAPL.US,9,MSFT.US,1")
    csv = STATEMENT + DAILY.replace("1019", "1020") + rows
    result = journal_attribution("v1", statement_csv=csv)["statement"]
    assert result["daily"]["mismatched_sessions"] == 2
    assert [d["field"] for d in result["differences"]] == [
        "daily.2026-12-07.closing", "daily.2026-12-07.positions", "daily.2026-12-07.qty.AAPL.US",
        "daily.2026-12-09.positions", "daily.2026-12-09.qty.AAPL.US", "daily.2026-12-09.qty.MSFT.US",
    ]


@pytest.mark.parametrize("replacement", [
    "", "holdings,2026-12-10,0", "holdings,2026-12-11,0", "holdings,2026-12-07,",
    "holdings,2026-12-07,2,AAPL.US,5,AAPL.US,5", "holdings,2026-12-07,0,AAPL.US,10",
    "holdings,2026-12-07,1,AAPL.US", "holdings,2026-12-07,1,AAPL.US,0",
    "holdings,2026-12-07,1,AAPL.US,0.5", "holdings,2026-12-07,1,AAPL,10",
])
def test_holdings_coverage_is_independent_of_daily_balances(replacement):
    _save()
    with pytest.raises(ValueError, match="statement_"):
        journal_attribution("v1", statement_csv=STATEMENT + DAILY + HOLDINGS.replace(HOLDINGS.splitlines()[0], replacement))


def test_agent_can_recover_every_statement_difference_without_repeating_totals():
    _save()
    statement = STATEMENT.replace("positions,1", "positions,51") + "".join(
        f"qty.S{i:02}.US,1\n" for i in range(50)
    )
    expected = journal_attribution("v1", statement_csv=statement)
    tool = PortfolioSummaryTool()
    params = dict(journal_version="v1", statement_csv=statement)
    differences = []
    for _ in range(3):
        page = json.loads(tool.execute(**params))
        report = page["attribution"]
        assert report["net"] == expected["net"]
        assert not report["statement"]["matched"]
        differences.extend(report["statement"]["differences"])
        if "next_page_cursor" not in page:
            break
        params["page_cursor"] = page["next_page_cursor"]
    assert "next_page_cursor" not in page
    assert differences == expected["statement"]["differences"]
    assert len(differences) == 50
    assert json.loads(tool.execute(page_cursor=params["page_cursor"]))["status"] == "error"


VALUED = """valued,2026-12-07,1,AAPL.US,10,520
valued,2026-12-08,1,AAPL.US,8,440
valued,2026-12-09,1,AAPL.US,10,270
valued,2026-12-10,2,AAPL.US,8,216,MSFT.US,2,100
"""


def test_statement_offsetting_marks_across_surfaces():
    _save(second=True)
    totals = STATEMENT.replace("990", "890").replace("positions,1", "positions,2") + "qty.MSFT.US,2\n"
    exact = totals + VALUED + DAILY.replace("990,0,-54", "890,0,-54")
    verified = journal_attribution("v1", statement_csv=exact)["statement"]
    assert verified["matched"] and verified["checked"] == 47
    assert verified["daily"]["fields"][-3:] == ["positions", "qty", "market_value"]
    csv = exact.replace("216,MSFT.US,2,100", "215.99,MSFT.US,2,100.01")
    result = journal_attribution("v1", statement_csv=csv)["statement"]
    assert not result["matched"] and result["daily"]["mismatched_sessions"] == 1
    assert result["daily"]["first_difference"] == DAYS[-1]
    assert [(d["field"], d["difference"]) for d in result["differences"]] == [
        ("daily.2026-12-10.market_value.AAPL.US", "0.01"),
        ("daily.2026-12-10.market_value.MSFT.US", "-0.01"),
    ]
    output = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=csv))
    assert output["attribution"]["statement"] == {**result, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=csv)
        assert client.post("/api/portfolio/attribution/statement", json=body).json() == result


@pytest.mark.parametrize("first", [
    "holdings,2026-12-07,1,AAPL.US,10", "valued,2026-12-07,1,AAPL.US,10",
    "valued,2026-12-07,1,AAPL.US,10,-1", "valued,2026-12-07,1,AAPL.US,10,520.001",
    "valued,2026-12-07,2,AAPL.US,5,260,AAPL.US,5,260", "",
])
def test_valued_inventory_rejects_incomplete_or_mixed_rows(first):
    _save(second=True)
    with pytest.raises(ValueError, match="statement_"):
        journal_attribution("v1", statement_csv=STATEMENT + first + "\n" + VALUED.split("\n", 1)[1])


def test_valued_inventory_empty_or_missing_position_is_not_silently_skipped():
    _save(second=True)
    rows = VALUED.replace("07,1,AAPL.US,10,520", "07,0").replace(
        "08,1,AAPL.US,8,440", "08,2,AAPL.US,8,440,MSFT.US,2,100"
    )
    totals = STATEMENT.replace("990", "890").replace("positions,1", "positions,2") + "qty.MSFT.US,2\n"
    result = journal_attribution("v1", statement_csv=totals + rows)["statement"]
    assert result["daily"]["mismatched_sessions"] == 2
    assert [(d["field"], d["difference"]) for d in result["differences"]] == [
        ("daily.2026-12-07.positions", "1"),
        ("daily.2026-12-07.qty.AAPL.US", "10"),
        ("daily.2026-12-07.market_value.AAPL.US", "520.00"),
        ("daily.2026-12-08.positions", "-1"),
        ("daily.2026-12-08.qty.MSFT.US", "-2"),
        ("daily.2026-12-08.market_value.MSFT.US", "-100.00"),
    ]


def test_session_effects_reconcile_native_and_translated_balances():
    _save()
    report = journal_attribution("v1", fx_csv=FX)
    for book in (report, report["translation"]):
        opening = book["opening"]
        for row in book["curve"]:
            assert row["opening"] == pytest.approx(opening)
            assert row["flow"] == pytest.approx(row["cash_flow"] + row["asset_flow"])
            assert row["net"] == pytest.approx(row["price"] + row["dividends"] - row["fees"] + row.get("fx_effect", 0))
            assert row["nav"] == pytest.approx(opening + row["flow"] + row["net"])
            opening = row["nav"]
        assert opening == pytest.approx(book["closing"])
        for key in ("net", "price", "dividends", "fees", "cash_flow", "asset_flow"):
            assert sum(row[key] for row in book["curve"]) == pytest.approx(book[key])
    second = report["curve"][1]
    assert (second["cash_flow"], second["asset_flow"], second["net"]) == (200, 104, 41)
    assert report["translation"]["curve"][1]["net"] == pytest.approx(41 * 1.1 + 136.4)
    assert report["curve"][-1]["net"] == 0
    params = dict(journal_version="v1", fx_csv=FX, include_curve=True)
    reply = json.loads(PortfolioSummaryTool().execute(**params))["attribution"]
    assert reply["curve"] == report["curve"]
    assert reply["translation"]["curve"] == report["translation"]["curve"]
    assert json.loads(PortfolioSummaryTool().execute(include_curve=True))["status"] == "error"


TRADES = """trades,2026-12-07,1,AAPL.US,buy,10,500,1
trades,2026-12-08,1,AAPL.US,sell,4,216,2
trades,2026-12-09,1,AAPL.US,sell,6,168,2
trades,2026-12-10,0
"""


def test_gross_trades_find_hidden_round_trip_across_surfaces():
    _save()
    # Four additional shares bought and sold at the same price. Neither
    # closing cash nor inventory changes. Keep the buys as two partial fills.
    with store() as db, db:
        records = json.loads(db.execute("SELECT records FROM studies WHERE version='v1'").fetchone()[0])
        for side, qty in (("buy", 1), ("buy", 3), ("sell", 4)):
            records.append(dict(when=DAYS[-1], symbol=SYMBOL, side=side, qty=qty, price="27", fee="0"))
        db.execute("UPDATE studies SET records=? WHERE version='v1'", (json.dumps(records),))
    assert journal_attribution("v1", statement_csv=STATEMENT + DAILY)["statement"]["matched"]
    exact = TRADES.replace("12-10,0", "12-10,2,AAPL.US,buy,4,108,0,AAPL.US,sell,4,108,0")
    verified = journal_attribution("v1", statement_csv=STATEMENT + exact)["statement"]
    assert verified["matched"] and verified["checked"] == 27
    csv = STATEMENT + DAILY + TRADES
    check = journal_attribution("v1", statement_csv=csv)["statement"]
    assert not check["matched"] and check["daily"]["first_difference"] == DAYS[-1]
    assert check["daily"]["mismatched_sessions"] == 1
    assert {d["field"]: d["difference"] for d in check["differences"]} == {
        "daily.2026-12-10.trade_groups": "2",
        "daily.2026-12-10.buy.qty.AAPL.US": "4", "daily.2026-12-10.buy.gross.AAPL.US": "108.00",
        "daily.2026-12-10.sell.qty.AAPL.US": "4", "daily.2026-12-10.sell.gross.AAPL.US": "108.00",
    }
    output = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=csv))
    assert output["attribution"]["statement"] == {**check, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=csv)
        assert client.post("/api/portfolio/attribution/statement", json=body).json() == check


@pytest.mark.parametrize("bad", [
    "1,AAPL.US,buy,2,50", "1,AAPL.US,sell,1,45,-1", "1,AAPL.US,buy,0,20,1",
    "1,AAPL.US,transfer,2,50,0", "1,AAPL.US,buy,2,50.001,0", "0,AAPL.US,buy,2,50,0",
    "2,AAPL.US,buy,2,50,0,AAPL.US,buy,3,75,0",
])
def test_trade_statement_refuses_ambiguous_groups(bad):
    _save()
    with pytest.raises(ValueError, match="statement_invalid"):
        journal_attribution("v1", statement_csv=STATEMENT + TRADES.replace("12-10,0", "12-10," + bad))


def test_trade_statement_requires_explicit_empty_sessions_and_checks_trade_fees():
    _save()
    with pytest.raises(ValueError, match="statement_session_mismatch"):
        journal_attribution("v1", statement_csv=STATEMENT + TRADES.split("trades,2026-12-10")[0])
    result = journal_attribution("v1", statement_csv=STATEMENT + TRADES.replace("216,2", "216,3"))["statement"]
    assert result["differences"] == [dict(field="daily.2026-12-08.sell.fees.AAPL.US",
                                          journal="2.00", statement="3.00", difference="-1.00")]


FILLS = """fills,2026-12-07,3,AAPL.US,buy,4,49.9999,0.20,AAPL.US,buy,2,50.0004,0.60,AAPL.US,buy,4,49.9999,0.20
fills,2026-12-08,1,AAPL.US,sell,4,54,2
fills,2026-12-09,1,AAPL.US,sell,6,28,2
fills,2026-12-10,0
"""


def test_statement_distinguishes_offsetting_and_repeated_partial_fills(tmp_path, capsys):
    from argparse import Namespace
    from cli.commands.portfolio import _dispatch_portfolio

    _save()
    with store() as db, db:
        records = json.loads(db.execute("SELECT records FROM studies WHERE version='v1'").fetchone()[0])
        partial = dict(records[0], qty=4, price="49.9999", fee="0.2")
        records[:1] = [partial, partial, dict(partial, qty=2, price="50.0004", fee="0.6")]
        db.execute("UPDATE studies SET records=? WHERE version='v1'", (json.dumps(records),))
    totals = STATEMENT + TRADES
    assert journal_attribution("v1", statement_csv=totals)["statement"]["matched"]
    path = tmp_path / "check.csv"
    args = Namespace(portfolio_command="attribution", version="v1", statement=path, start=DAYS[0], end=DAYS[-1])
    path.write_text(totals + FILLS)
    assert _dispatch_portfolio(args) == 0
    capsys.readouterr()
    exact = journal_attribution("v1", statement_csv=totals + FILLS)["statement"]
    assert exact["matched"] and "fill_count" in exact["daily"]["fields"]
    other = totals + FILLS.replace("49.9999,0.20", "50.0000,0.20", 1).replace("50.0004", "50.0002")
    path.write_text(other)
    assert _dispatch_portfolio(args) != 0
    result = journal_attribution("v1", statement_csv=other)["statement"]
    assert not result["matched"] and result["daily"]["first_difference"] == DAYS[0]
    assert result["daily"]["mismatched_sessions"] == 1
    assert len(result["differences"]) == 4
    diff = next(d for d in result["differences"] if "49.9999" in d["field"])
    assert (diff["journal"], diff["statement"], diff["difference"]) == ("2", "1", "1")
    reply = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=other))
    assert reply["attribution"]["statement"] == {**result, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=other)
        assert client.post("/api/portfolio/attribution/statement", json=body).json() == result


@pytest.mark.parametrize("bad", ["0", "NaN", "1e3", "0.000000001", "-1", ""])
def test_fill_statement_rejects_bad_price_or_incomplete_dates(bad):
    _save()
    with pytest.raises(ValueError, match="statement_invalid"):
        journal_attribution("v1", statement_csv=STATEMENT + FILLS.replace("49.9999", bad))
    with pytest.raises(ValueError, match="statement_session_mismatch"):
        journal_attribution("v1", statement_csv=STATEMENT + FILLS.split("fills,2026-12-10")[0])


def test_subcent_cash_mismatch_before_period_is_not_a_float_mark():
    _save()
    with store() as db, db:
        daily = json.loads(db.execute("SELECT daily FROM studies WHERE version='v1'").fetchone()[0])
        daily[DAYS[0]]["cash"] = "499.004"
        db.execute("UPDATE studies SET daily=? WHERE version='v1'", (json.dumps(daily),))
    with pytest.raises(ValueError, match=f"journal_balance_mismatch: {DAYS[0]}"):
        journal_attribution("v1", DAYS[1])


@pytest.mark.parametrize("field, amount", [("cash_flow", "199.99"), ("flow", 304.001)])
def test_legacy_transfer_requires_consistent_cash_leg_and_total(field, amount):
    _save()
    with store() as db, db:
        daily = json.loads(db.execute("SELECT daily FROM studies WHERE version='v1'").fetchone()[0])
        daily[DAYS[1]][field] = amount
        db.execute("UPDATE studies SET daily=? WHERE version='v1'", (json.dumps(daily),))
    with pytest.raises(ValueError, match=f"journal_flow_mismatch: {DAYS[1]}"):
        journal_attribution("v1", DAYS[-1])


CREDITS = """credits,2026-12-07,0
credits,2026-12-08,1,AAPL.US,12,1
credits,2026-12-09,0
credits,2026-12-10,0
"""


def test_statement_detects_misallocated_dividends_despite_unchanged_totals():
    _save()
    csv = STATEMENT + DAILY + CREDITS
    good = journal_attribution("v1", statement_csv=csv)["statement"]
    assert good["matched"] and "credit_count" in good["daily"]["fields"]
    wrong = csv.replace("AAPL.US,12,1", "MSFT.US,12,1")
    result = journal_attribution("v1", statement_csv=wrong)["statement"]
    assert not result["matched"] and result["daily"]["first_difference"] == DAYS[1]
    assert {d["field"]: d["difference"] for d in result["differences"]} == {
        "daily.2026-12-08.credit|AAPL.US|12|1": "1",
        "daily.2026-12-08.credit|MSFT.US|12|1": "-1",
    }
    tool = json.loads(PortfolioSummaryTool().execute(journal_version="v1", statement_csv=wrong))
    assert tool["attribution"]["statement"] == {**result, "omitted_differences": 0}
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        body = dict(version="v1", start=DAYS[0], end=DAYS[-1], statement_csv=wrong)
        assert client.post("/api/portfolio/attribution/statement", json=body).json() == result
    split = csv.replace("08,1,AAPL.US,12,1", "08,2,AAPL.US,6,0.5,AAPL.US,6,0.5")
    diff = journal_attribution("v1", statement_csv=split)["statement"]["differences"]
    assert any(d["field"].endswith("credit|AAPL.US|6|0.5") and d["difference"] == "-2" for d in diff)


@pytest.mark.parametrize("row", ["", "credits,2026-12-07,0", "credits,2026-12-08,1,AAPL.US,12",
                                 "credits,2026-12-08,1,AAPL.US,0,1", "credits,2026-12-08,1,AAPL.US,12,-1",
                                 "credits,2026-12-08,1,AAPL.US,12.123456789,1", "credits,2026-12-08,1,AAPL,12,1"])
def test_statement_invalid_dividend_entries(row):
    _save()
    with pytest.raises(ValueError, match="statement_"):
        journal_attribution("v1", statement_csv=STATEMENT + CREDITS.replace(CREDITS.splitlines()[1], row))


@pytest.mark.parametrize("damage", ["field", "column", "trailing", "row_width"])
def test_legacy_history_never_selects_between_conflicting_closes(damage):
    _save()
    with store() as db, db:
        raw = db.execute("SELECT payload FROM histories WHERE version='v1'").fetchone()[0]
        history = json.loads(zlib.decompress(raw))
        frame = history["prices"][SYMBOL]
        if damage in ("column", "row_width"):
            if damage == "column":
                frame["columns"].append("close")
            for row in frame["rows"]:
                row.append(999)
        text = json.dumps(history)
        if damage == "field":
            text = text.replace('"rows":', '"rows": [[999]], "rows":', 1)
        payload = zlib.compress(text.encode())
        if damage == "trailing":
            payload += zlib.compress(b'{"prices":{}}')
        db.execute("UPDATE histories SET payload=? WHERE version='v1'", (payload,))
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        journal_attribution("v1")


def test_legacy_subtotal_checked_before_slice_across_surfaces(capsys):
    from argparse import Namespace
    from cli.commands.portfolio import _dispatch_portfolio

    _save()
    with store() as db, db:
        original = db.execute("SELECT daily FROM studies WHERE version='v1'").fetchone()[0]
        daily = json.loads(original)
        daily[DAYS[0]]["value"] = 521
        db.execute("UPDATE studies SET daily=?", (json.dumps(daily),))
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    path = "/api/portfolio/attribution"
    expected = f"journal_balance_mismatch: {DAYS[0]}"
    with TestClient(app) as client:
        response = client.get(path, params={"version": "v1", "start": DAYS[1]})
        assert response.status_code == 422 and response.json()["detail"] == expected
        result = json.loads(PortfolioSummaryTool().execute(journal_version="v1", start=DAYS[1]))
        assert result == {"status": "error", "message": expected}
        args = Namespace(portfolio_command="attribution", version="v1", start=DAYS[1], end=None)
        assert _dispatch_portfolio(args) != 0
        assert expected in capsys.readouterr().out
        daily[DAYS[0]]["value"] = 520
        with store() as db, db:
            db.execute("UPDATE studies SET daily=?", (json.dumps(daily),))
        assert client.get(path, params={"version": "v1"}).json()["net"] == 56
