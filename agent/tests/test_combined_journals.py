"""Two independent cash journals spanning the US July 4 holiday."""

import json
import zlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.portfolio_routes import register_portfolio_routes, require_auth
from src.personal.store import store
from src.portfolio.combined import combined_attribution
from src.tools.portfolio_tool import PortfolioSummaryTool

FIRST, HOLIDAY, LAST = "2025-07-03", "2025-07-04", "2025-07-07"
FX = f"USD,HKD\n{FIRST},0.125\n{HOLIDAY},0.10\n{LAST},0.125"


def _save(version, market, balances, source=None, parent=None):
    benchmark = {"us": "SPY.US", "hk": "02800.HK"}[market]
    daily, flows, records = {}, {}, []
    for day, nav, flow, credit, fee in balances:
        daily[day] = dict(cash=nav, nav=nav, flow=flow, positions={})
        if flow:
            flows[day] = flow
        if credit:
            records.append(dict(when=day, symbol=benchmark, side="dividend", amount=credit, fee=fee))
    inputs = dict(initial={}, flows=flows, cash=balances[0][1])
    if parent:
        inputs["reconciled_from"] = parent
    prices = {benchmark: {"dates": list(daily)}}
    with store() as db, db:
        db.execute("INSERT INTO histories VALUES(?,?)", (version, zlib.compress(json.dumps({"prices": prices}).encode())))
        db.execute("INSERT INTO studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (version, source or version, max(daily), max(daily), market, "{}", json.dumps(records),
                    json.dumps(daily), json.dumps(inputs), None, None))


US = [(FIRST, 100, 0, 0, 0), (LAST, 114, 10, 5, 1)]
HK = [(FIRST, 800, 0, 0, 0), (HOLIDAY, 888, 80, 8, 0), (LAST, 888, 0, 0, 0)]


@pytest.fixture(autouse=True)
def sources(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    _save("a", "us", US)
    _save("b", "hk", HK)


def test_holiday_flow_and_source_attribution_across_surfaces():
    report = combined_attribution(["a", "b"], "USD", fx_csv=FX)
    assert report["opening"] == 200 and report["closing"] == 225
    assert report["cash_flow"] == 20 and report["net"] == 5 and report["fx_effect"] == 0
    assert report["fees"] == 1 and report["dividends"] == 6
    assert [r["net"] for r in report["accounts"]] == [4, 1]
    assert report["curve"][1]["closed"] == ["us"]
    assert report["curve"][1]["nav"] == 188.8
    assert report["curve"][1]["flow"] == 10
    assert report["twr"] == pytest.approx(188.8 / 210 * 225 / 198.8 - 1)
    assert report["max_drawdown"] == pytest.approx(188.8 / 210 - 1)
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        url = "/api/portfolio/attribution/combine"
        body = dict(versions=["a", "b"], currency="USD")
        template = client.post(url, json=body).json()
        assert template["status"] == "rates_required"
        assert template["template"] == f"USD,HKD\n{FIRST},\n{HOLIDAY},\n{LAST},"
        assert client.post(url, json={**body, "fx_csv": FX}).json() == report
        assert client.post(url, json={**body, "account_ids": ["demo"]}).status_code == 422
    tool = PortfolioSummaryTool()
    params = dict(journal_versions=["a", "b"], reporting_currency="USD", fx_csv=FX)
    result = json.loads(tool.execute(**params))
    assert result["non_common_sessions"] == 1 and result["accounts"] == report["accounts"]
    assert "curve" not in result and "rates" not in result
    assert json.loads(tool.execute(**params, snapshot_id="live"))["status"] == "error"


def test_duplicate_sources_and_correction_forks_are_excluded():
    _save("v2", "us", US, source="a")
    _save("fork", "us", US, parent="v2")
    _save("child", "us", US, parent="fork")
    for dup in ("a", "v2", "fork", "child"):
        with pytest.raises(ValueError, match="distinct_journal"):
            combined_attribution(["a", dup], "USD")
    _save("missing", "us", US, parent="lost")
    with pytest.raises(ValueError, match="invalid_source_lineage"):
        combined_attribution(["b", "missing"], "USD")


def test_same_currency_needs_no_fx_and_a_missing_open_session_is_not_a_holiday():
    _save("independent", "us", US)
    result = combined_attribution(["a", "independent"], "USD")
    assert result["net"] == 8 and result["twr"] == pytest.approx(114 / 110 - 1)
    _save("missing", "hk", [HK[0], (LAST, 800, 0, 0, 0)])
    with pytest.raises(ValueError, match="journal_missing_close: hk 2025-07-04"):
        combined_attribution(["a", "missing"], "USD", fx_csv=FX)


@pytest.mark.parametrize("bad", [FX.replace("0.10", "0"), FX.replace("USD,HKD", "HKD,USD"),
                                 FX.replace(HOLIDAY, FIRST), FX.rsplit("\n", 1)[0], FX + "\nextra,1"])
def test_no_synthetic_fx(bad):
    with pytest.raises(ValueError, match="journal_fx"):
        combined_attribution(["a", "b"], "USD", fx_csv=bad)


def test_spurious_holiday_balance_is_not_a_trading_session():
    _save("extra", "us", [US[0], (HOLIDAY, 100, 0, 0, 0), US[-1]])
    with pytest.raises(ValueError, match="journal_unexpected_close: us 2025-07-04"):
        combined_attribution(["extra", "b"], "USD")


def test_internal_transfer_and_refunding_never_link_across_empty_portfolio():
    dates = [FIRST, LAST, "2025-07-08", "2025-07-09", "2025-07-10", "2025-07-11"]
    for version, balances in [
        ("left", [(100, 0), (0, -100), (0, 0), (0, 0), (50, 50), (50, 0)]),
        ("right", [(100, 0), (200, 100), (0, -200), (0, 0), (50, 50), (50, 0)]),
    ]:
        _save(version, "us", [(d, nav, flow, 0, 0) for d, (nav, flow) in zip(dates, balances, strict=True)])
    versions = ["left", "right"]
    result = combined_attribution(versions, "USD")
    assert result["curve"][1]["flow"] == 0
    assert result["curve"][1]["twr"] == 0
    assert result["net"] == 0 and result["cash_flow"] == -100
    assert result["twr"] is None and result["max_drawdown"] is None
    assert result["zero_capital_sessions"] == 2
    assert result["return_periods"] == [
        dict(start=LAST, end=LAST, sessions=1, funded=True, twr=0, max_drawdown=0),
        dict(start=dates[2], end=dates[3], sessions=2, funded=False),
        dict(start=dates[4], end=dates[5], sessions=2, funded=True, twr=0, max_drawdown=0),
    ]
    assert combined_attribution(versions, "USD", anchor=dates[3])["twr"] == 0
    agent = json.loads(PortfolioSummaryTool().execute(journal_versions=versions, reporting_currency="USD"))
    assert agent["return_periods"] == result["return_periods"]


def test_daily_bridge_includes_holiday_fx_without_a_synthetic_native_close():
    args = dict(versions=["a", "b"], currency="HKD",
                fx_csv=f"HKD,USD\n{FIRST},8\n{HOLIDAY},9\n{LAST},8")
    report = combined_attribution(**args)
    assert "daily_detail" not in report
    days = [combined_attribution(**args, detail_date=d)["daily_detail"] for d in (HOLIDAY, LAST)]
    us, hk = days[0]["accounts"]
    assert us["closed"] and us["source_close"] == FIRST
    assert us["native_opening"] == us["native_closing"] == "100"
    assert us["opening_rate"] == "8" and us["closing_rate"] == "9"
    assert us["net"] == us["fx_effect"] == 100
    assert hk["cash_flow"] == 80 and hk["dividends"] == 8
    assert days[1]["accounts"][0]["source_opening"] == FIRST
    assert days[1]["previous_date"] == HOLIDAY
    for key in ("cash_flow", "asset_flow", "price", "dividends", "fees", "fx_effect", "net"):
        assert sum(day[key] for day in days) == report[key]
    for invalid in (FIRST, "2025-07-05", "2025-07-08"):
        with pytest.raises(ValueError, match="journal_detail_date"):
            combined_attribution(**args, detail_date=invalid)
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        data = client.post("/api/portfolio/attribution/combine", json={**args, "detail_date": HOLIDAY}).json()
        assert data["daily_detail"] == days[0]
    tool = PortfolioSummaryTool()
    result = json.loads(tool.execute(journal_versions=args["versions"], reporting_currency="HKD",
                                     detail_date=HOLIDAY, fx_csv=args["fx_csv"]))
    assert result["daily_detail"] == days[0]


def test_twenty_account_delivery_pages_after_runtime_redaction_without_a_workspace():
    from hashlib import sha256

    from src.agent.tools import ToolRegistry
    from src.config.accessor import get_env_config
    from src.config.limits import TOOL_RESULT_LIMIT
    from src.product.result_artifacts import deliver_tool_result
    from src.product.tool_policy import ToolPolicy

    versions = [sha256(str(i).encode()).hexdigest() for i in range(20)]
    for i, version in enumerate(versions):
        _save(version, "hk" if i % 2 else "us", HK if i % 2 else US)
    expected = combined_attribution(versions, "USD", fx_csv=FX, detail_date=HOLIDAY)
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(PortfolioSummaryTool())
    params = dict(journal_versions=versions, reporting_currency="USD", fx_csv=FX, detail_date=HOLIDAY)
    accounts, daily = [], []
    for _ in range(len(versions)):
        out = registry.execute("portfolio_summary", params)
        delivered = deliver_tool_result(out, None, registry, tool_name="portfolio_summary")
        assert len(delivered) <= TOOL_RESULT_LIMIT
        page = json.loads(delivered)
        assert page["page"]["row_offset"] == len(accounts)
        assert page["net"] == expected["net"]
        assert page["daily_detail"]["net"] == expected["daily_detail"]["net"]
        accounts.extend(page["accounts"])
        daily.extend(page["daily_detail"]["accounts"])
        if "next_page_cursor" not in page:
            break
        params["page_cursor"] = page["next_page_cursor"]
    assert accounts == expected["accounts"]
    assert daily == expected["daily_detail"]["accounts"]
    assert "page_cursor" in params
    for altered in ({"detail_date": LAST}, {"fx_csv": FX.replace("0.10", "0.11")},
                    {"journal_versions": versions[::-1]}, {"page_cursor": 5}):
        assert json.loads(registry.execute("portfolio_summary", {**params, **altered}))["status"] == "error"


@pytest.mark.parametrize("include_curve", [False, True])
def test_pages_recover_earlier_disconnected_periods_without_linking_returns(include_curve):
    from datetime import date, timedelta

    from src.paper.calendar import session

    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(45)]
    dates = [day.isoformat() for day in days if session("us", day)][:26]
    balances = [(day, 0 if i % 2 else 100, -100 if i % 2 else 100 if i else 0, 0, 0)
                for i, day in enumerate(dates)]
    versions = ["cycle1", "cycle2"]
    for version in versions:
        _save(version, "us", balances)
    expected = combined_attribution(versions, "USD")
    params = dict(journal_versions=versions, reporting_currency="USD")
    if include_curve:
        params["include_curve"] = True
    periods, curve = [], []
    for i in range(3):
        page = json.loads(PortfolioSummaryTool().execute(**params))
        assert page["page"]["newer_periods"] == len(periods)
        assert page["twr"] is None
        assert page["accounts"] == (expected["accounts"] if not i else [])
        periods[:0] = page["return_periods"]
        if include_curve:
            curve.extend(page["curve"])
        else:
            assert "curve" not in page
        if "next_page_cursor" not in page:
            break
        params["page_cursor"] = page["next_page_cursor"]
    if include_curve:
        assert curve == expected["curve"]
    assert len(periods) == 25 and periods == expected["return_periods"]
    assert "next_page_cursor" not in page


def test_recapitalization_after_full_loss_starts_new_return_period():
    from src.portfolio.attribution import journal_attribution

    refund = "2025-07-08"
    balances = [(FIRST, 1, 0, 0, 0), (LAST, 0, 0, 1, 2), (refund, 110, 100, 10, 0)]
    for name in ("left", "right"):
        _save(name, "us", balances)
    native = journal_attribution("left", start=LAST, fx_csv=f"USD,HKD\n{FIRST},8\n{LAST},8\n{refund},7")
    versions = ["left", "right"]
    combined = combined_attribution(versions, "USD")
    assert combined["net"] == 18 and combined["cash_flow"] == 200
    agent = json.loads(PortfolioSummaryTool().execute(journal_versions=versions, reporting_currency="USD"))
    for report, gain in [(native, .1), (native["translation"], -.0375), (combined, .1), (agent, .1)]:
        assert report["twr"] is report["max_drawdown"] is None
        assert report["zero_capital_sessions"] == 0
        loss, restart = report["return_periods"]
        assert loss == dict(start=LAST, end=LAST, sessions=1, funded=True, twr=-1, max_drawdown=-1)
        assert restart["start"] == refund and restart["twr"] == pytest.approx(gain)
        assert restart["max_drawdown"] == pytest.approx(min(0, gain))
    assert journal_attribution("left", start=LAST, end=LAST)["twr"] == -1
    assert journal_attribution("left", start=refund)["twr"] == pytest.approx(.1)


def test_daily_effects_match_detail_even_when_a_market_is_closed():
    params = dict(versions=["a", "b"], currency="USD", fx_csv=FX)
    report = combined_attribution(**params)
    for row in report["curve"][1:]:
        result = combined_attribution(**params, detail_date=row["date"])
        assert result["curve"] == report["curve"]
        detail = result["daily_detail"]
        for field in ("opening", "cash_flow", "asset_flow", "price", "dividends", "fees", "fx_effect", "net"):
            assert row[field] == pytest.approx(detail[field])
        assert row["nav"] == pytest.approx(detail["closing"])
        assert row["opening"] + row["flow"] + row["net"] == pytest.approx(row["nav"])
    reply = json.loads(PortfolioSummaryTool().execute(journal_versions=["a", "b"], reporting_currency="USD",
                                                      include_curve=True, fx_csv=FX))
    assert reply["curve"][1]["rates"] == {"HKD": "0.10"}
    assert reply["curve"][1]["net"] == pytest.approx(-21.2)
    assert reply["curve"][1]["closed"] == ["us"]
    assert sum(r["net"] for r in reply["curve"][1:]) == pytest.approx(report["net"])


@pytest.mark.parametrize(("market", "balances", "reason"), [
    ("hk", [HK[0], (LAST, 800, 0, 0, 0)], "journal_missing_close: hk 2025-07-04"),
    ("us", [US[0], (HOLIDAY, 100, 0, 0, 0), US[-1]], "journal_unexpected_close: us 2025-07-04"),
])
def test_single_journal_verifies_calendar_even_when_frozen_benchmark_agrees(market, balances, reason):
    from src.portfolio.attribution import journal_attribution

    _save("broken", market, balances)
    with pytest.raises(ValueError, match=reason):
        journal_attribution("broken", start=LAST)
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        response = client.get("/api/portfolio/attribution", params={"version": "broken"})
        assert response.status_code == 422
        assert response.json()["detail"] == reason
    result = json.loads(PortfolioSummaryTool().execute(journal_version="broken"))
    assert result["status"] == "error" and reason in str(result)


def test_common_anchor_cannot_hide_prior_gap_in_opening_balance():
    _save("gap", "hk", [("2025-07-02", 800, 0, 0, 0), (HOLIDAY, 800, 0, 0, 0), (LAST, 800, 0, 0, 0)])
    with pytest.raises(ValueError, match="journal_missing_close: hk 2025-07-03"):
        combined_attribution(["gap", "b"], "HKD", anchor=HOLIDAY)


def test_holiday_marks_sale_and_cash_fx_across_independent_journals():
    # Two accounts own the same listing, then both sell at 55 and pay 1.
    for version in ("left", "right"):
        _save(version, "us", [(FIRST, 100, 0, 0, 0), (LAST, 104, 0, 0, 0)])
        records = [
            dict(when=FIRST, symbol="AAPL.US", side="buy", qty=1, price="50", fee=0),
            dict(when=LAST, symbol="AAPL.US", side="sell", qty=1, price="55", fee=1),
        ]
        daily = {
            FIRST: dict(cash=50, nav=100, flow=0, positions={"AAPL.US": dict(qty=1, value=50)}),
            LAST: dict(cash=104, nav=104, flow=0, positions={}),
        }
        prices = {"SPY.US": {"dates": list(daily)},
                  "AAPL.US": dict(dates=list(daily), columns=["close"], rows=[[50], [55]])}
        with store() as db, db:
            db.execute("UPDATE studies SET records=?, daily=? WHERE version=?",
                       (json.dumps(records), json.dumps(daily), version))
            db.execute("UPDATE histories SET payload=? WHERE version=?",
                       (zlib.compress(json.dumps({"prices": prices}).encode()), version))
    args = dict(versions=["left", "right", "b"], currency="HKD",
                fx_csv=f"HKD,USD\n{FIRST},8\n{HOLIDAY},9\n{LAST},8")
    result = combined_attribution(**args, detail_date=HOLIDAY)
    holiday = result["daily_detail"]
    sale = combined_attribution(**args, detail_date=LAST)["daily_detail"]
    assert holiday["positions"] == [
        dict(symbol="AAPL.US", market="us", price=0, fees=0, dividends=0, fx_effect=100, net=100),
        dict(symbol="02800.HK", market="hk", price=0, fees=0, dividends=8, fx_effect=0, net=8),
    ]
    assert holiday["cash_fx"] == 100 and holiday["cash_flow"] == 80
    assert sale["positions"] == [
        dict(symbol="AAPL.US", market="us", price=90, fees=18, dividends=0, fx_effect=0, net=72),
    ]
    assert sale["cash_fx"] == -208
    assert result["positions"][0]["net"] == 172 and result["cash_fx"] == -108
    for row in (result, holiday, sale):
        assert sum(p["net"] for p in row["positions"]) + row["cash_fx"] == row["net"]
    tool = json.loads(PortfolioSummaryTool().execute(
        journal_versions=args["versions"], reporting_currency="HKD", fx_csv=args["fx_csv"], detail_date=HOLIDAY,
    ))
    assert tool["positions"] == result["positions"] and tool["daily_detail"] == holiday


@pytest.mark.parametrize("received_mark", [50, 51])
def test_same_listing_transferred_between_accounts_has_one_price_gain(received_mark):
    symbol = "AAPL.US"
    for version, sent in (("sender", True), ("receiver", False)):
        _save(version, "us", US)
        opening = {symbol: dict(qty=1, value=50)} if sent else {}
        closing = {} if sent else {symbol: dict(qty=1, value=55)}
        mark = 50 if sent else received_mark
        move = -1 if sent else 1
        daily = {
            FIRST: dict(cash=100, nav=150 if sent else 100, flow=0, positions=opening),
            LAST: dict(cash=100, nav=100 if sent else 155, flow=move * mark, positions=closing,
                       transfers={symbol: dict(qty=move, mark=mark)}),
        }
        inputs = dict(cash=100, initial=opening, flows={}, transfers={LAST: {symbol: move}})
        prices = {"SPY.US": {"dates": list(daily)},
                  symbol: dict(dates=list(daily), columns=["close"], rows=[[mark], [55]])}
        with store() as db, db:
            db.execute("UPDATE studies SET records='[]', inputs=?, daily=? WHERE version=?",
                       (json.dumps(inputs), json.dumps(daily), version))
            db.execute("UPDATE histories SET payload=? WHERE version=?",
                       (zlib.compress(json.dumps({"prices": prices}).encode()), version))
    if received_mark != 50:
        for versions in (["sender", "receiver"], ["receiver", "sender"]):
            with pytest.raises(ValueError, match=f"journal_conflicting_mark: us AAPL.US {FIRST}"):
                combined_attribution(versions, "USD")
        from argparse import Namespace
        from cli.commands.portfolio import _run_portfolio, common

        message = f"journal_conflicting_mark: us AAPL.US {FIRST}"
        result = json.loads(PortfolioSummaryTool().execute(journal_versions=versions, reporting_currency="USD"))
        assert result == {"status": "error", "message": message}
        app = FastAPI()
        register_portfolio_routes(app)
        app.dependency_overrides[require_auth] = lambda: None
        with TestClient(app) as client:
            response = client.post("/api/portfolio/attribution/combine", json=dict(versions=versions, currency="USD"))
            assert response.status_code == 422 and response.json()["detail"] == message
        args = Namespace(portfolio_command="combine", versions=versions, currency="USD",
                         anchor=None, through=None, detail_date=None)
        assert _run_portfolio(args) == common.EXIT_RUN_FAILED
        return
    report = combined_attribution(["sender", "receiver"], "HKD", detail_date=LAST,
                                  fx_csv=f"HKD,USD\n{FIRST},8\n{LAST},9")
    assert [a["asset_flow"] for a in report["accounts"]] == [-400, 400]
    assert report["asset_flow"] == 0 and report["price"] == 40
    assert report["positions"] == report["daily_detail"]["positions"] == [
        dict(market="us", symbol=symbol, price=40, dividends=0, fees=0, fx_effect=55, net=95),
    ]
    assert report["cash_fx"] == 200 and report["net"] == 295
    assert report["twr"] == pytest.approx(295 / 2000)



def test_changed_intermediate_correction_cannot_hide_duplicate_account():
    from src.personal.store import _journal_digest

    _save("fork", "us", US, parent="a")
    _save("child", "us", US, parent="fork")
    with store() as db, db:
        row = db.execute("SELECT * FROM studies WHERE version='fork'").fetchone()
        db.execute("INSERT INTO study_checksums VALUES('fork',?,'unused')", (_journal_digest(row),))
        db.execute("UPDATE studies SET inputs='{}' WHERE version='fork'")
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        combined_attribution(["a", "child"], "USD")
    assert combined_attribution(["a", "b"], "USD", fx_csv=FX)["closing"] == 225


@pytest.mark.parametrize("cash, price", [(0.1, 0.2), (0.3, 0.6)])
def test_full_transfer_does_not_convert_float_residue_into_total_loss(cash, price, tmp_path, capsys):
    from src.portfolio.attribution import journal_attribution

    restart = "2025-07-08"
    dates = [FIRST, LAST, restart]
    _save("empty", "us", [(day, 0, 0, 0, 0) for day in dates])
    _save("moving", "us", [(day, 0, 0, 0, 0) for day in dates])
    symbol = "AAPL.US"
    initial = {symbol: dict(qty=1, avg_cost=str(price))}
    inputs = dict(cash=str(cash), initial=initial, flows={LAST: -cash, restart: 100},
                  transfers={LAST: {symbol: -1}})
    daily = {
        FIRST: dict(cash=str(cash), nav=cash + price, flow=0, positions={symbol: dict(qty=1, value=price)}),
        LAST: dict(cash="0", nav=0, flow=-round(cash + price, 2), positions={},
                   transfers={symbol: dict(qty=-1, mark=str(price))}),
        restart: dict(cash="100", nav=100, flow=100, positions={}),
    }
    prices = {"SPY.US": {"dates": dates}, symbol: dict(dates=dates, columns=["close"], rows=[[price]] * 3)}
    with store() as db, db:
        db.execute("UPDATE studies SET inputs=?, daily=? WHERE version='moving'", (json.dumps(inputs), json.dumps(daily)))
        db.execute("UPDATE histories SET payload=? WHERE version='moving'",
                   (zlib.compress(json.dumps({"prices": prices}).encode()),))
    fx = f"{FIRST},8\n{LAST},9\n{restart},9"
    native = journal_attribution("moving", fx_csv="USD,HKD\n" + fx)
    combined = combined_attribution(["moving", "empty"], "HKD", fx_csv="HKD,USD\n" + fx)
    for report in (native, native["translation"], combined):
        assert report["net"] == 0
        assert report["zero_capital_sessions"] == 1
        assert report["return_periods"][0] == dict(start=LAST, end=LAST, funded=False, sessions=1)
        assert report["return_periods"][1]["twr"] == 0

    from argparse import Namespace
    from cli.commands.portfolio import _run_portfolio, common

    versions = ["empty", "moving"]
    rates = "HKD,USD\n" + fx
    exchange = tmp_path / "rates.csv"
    exchange.write_text(rates)
    args = Namespace(portfolio_command="combine", versions=versions, currency="HKD",
                     anchor=None, through=None, detail_date=None, fx_csv=exchange)
    capsys.readouterr()
    assert _run_portfolio(args) == common.EXIT_SUCCESS
    cli = json.loads(capsys.readouterr().out)
    agent = json.loads(PortfolioSummaryTool().execute(journal_versions=versions, reporting_currency="HKD", fx_csv=rates))
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        api = client.post("/api/portfolio/attribution/combine",
                          json=dict(versions=versions, currency="HKD", fx_csv=rates)).json()
    for view in (cli, agent, api):
        assert view["return_periods"] == combined["return_periods"]
    with store(readonly=True) as db:
        assert json.loads(db.execute("SELECT daily FROM studies WHERE version='moving'").fetchone()[0]) == daily


def test_subcent_invested_capital_is_not_a_withdrawal():
    _save("tiny", "us", [(FIRST, 0.001, 0, 0, 0), (LAST, 0.002, 0, 0.001, 0)])
    _save("flat", "us", [(FIRST, 0, 0, 0, 0), (LAST, 0, 0, 0, 0)])
    result = combined_attribution(["tiny", "flat"], "USD")
    assert result["twr"] == 1 and result["curve"][-1]["nav"] == 0.002


def test_fx_and_same_day_income_cannot_fund_an_opening_withdrawal():
    from src.portfolio.attribution import journal_attribution

    _save("overdrawn", "hk", [(FIRST, 800, 0, 0, 0), (HOLIDAY, 1, -801, 2, 0), (LAST, 1, 0, 0, 0)])
    with pytest.raises(ValueError, match="opening_cash"):
        journal_attribution("overdrawn", start=LAST)
    with pytest.raises(ValueError, match="opening_cash"):
        combined_attribution(["a", "overdrawn"], "USD", fx_csv=FX)


def test_withdrawal_at_open_and_fx_on_remaining_cash():
    _save("draw", "hk", [(FIRST, 800, 0, 0, 0), (HOLIDAY, 400, -400, 0, 0), (LAST, 400, 0, 0, 0)])
    _save("flat", "us", [(FIRST, 100, 0, 0, 0), (LAST, 100, 0, 0, 0)])
    report = combined_attribution(["flat", "draw"], "USD", fx_csv=FX, detail_date=HOLIDAY)
    assert report["opening"] == 200 and report["closing"] == 150
    assert report["cash_flow"] == -50 and report["net"] == 0
    assert report["daily_detail"]["cash_fx"] == -10
    assert report["curve"][1]["nav"] == 140
    assert report["curve"][1]["twr"] == pytest.approx(140 / 150 - 1)
    assert report["twr"] == pytest.approx(0)


@pytest.mark.parametrize("fee,closing", [(102, -1), ("101.001", "-0.001")])
def test_other_account_cannot_fund_an_overdrawn_close(fee, closing):
    from src.portfolio.attribution import journal_attribution

    _save("overdrawn", "us", [(FIRST, 100, 0, 0, 0), (LAST, closing, 0, 1, fee)])
    with pytest.raises(ValueError, match=f"unreconciled_cash: {LAST}"):
        combined_attribution(["overdrawn", "b"], "USD", fx_csv=FX)
    with pytest.raises(ValueError, match=f"unreconciled_cash: {LAST}"):
        journal_attribution("overdrawn")


def test_zero_cash_close_is_valid_across_accounts():
    _save("empty", "us", [(FIRST, 100, 0, 0, 0), (LAST, 0, 0, 1, 101)])
    report = combined_attribution(["empty", "b"], "USD", fx_csv=FX)
    assert report["closing"] == 111 and report["accounts"][0]["closing"] == 0
    assert report["net"] == -99


def test_positive_equity_cannot_hide_an_unfunded_purchase(tmp_path, capsys):
    from argparse import Namespace
    from cli.commands.portfolio import _run_portfolio, common

    _save("purchase", "us", [(FIRST, 100, 0, 0, 0), (LAST, 109, 0, 0, 0)])
    with store() as db, db:
        daily = json.loads(db.execute("SELECT daily FROM studies WHERE version='purchase'").fetchone()[0])
        daily[LAST].update(cash="-1", positions={"AAPL.US": dict(qty=1, value=110)})
        records = [dict(when=LAST, symbol="AAPL.US", side="buy", qty=1, price="100", fee="1")]
        prices = {"SPY.US": {"dates": list(daily)}, "AAPL.US": {"dates": [LAST], "columns": ["close"], "rows": [[110]]}}
        db.execute("UPDATE studies SET daily=?,records=? WHERE version='purchase'", (json.dumps(daily), json.dumps(records)))
        db.execute("UPDATE histories SET payload=? WHERE version='purchase'", (zlib.compress(json.dumps({"prices": prices}).encode()),))
    versions = ["b", "purchase"]
    tool = json.loads(PortfolioSummaryTool().execute(journal_versions=versions, reporting_currency="USD", fx_csv=FX))
    assert tool["status"] == "error" and f"unreconciled_cash: {LAST}" in tool["message"]
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/portfolio/attribution/combine", json=dict(versions=versions, currency="USD", fx_csv=FX))
        assert response.status_code == 422 and response.json()["detail"] == tool["message"]
    rates = tmp_path / "rates.csv"
    rates.write_text(FX)
    args = Namespace(portfolio_command="combine", versions=versions, currency="USD", fx_csv=str(rates),
                     anchor=None, through=None, detail_date=None)
    assert _run_portfolio(args) == common.EXIT_RUN_FAILED
    assert f"unreconciled_cash: {LAST}" in capsys.readouterr().out


def test_long_fx_template_pages_preserve_every_close_and_bind_inputs():
    from datetime import date, timedelta

    from src.paper.calendar import session
    from src.product.result_artifacts import deliver_tool_result

    days = [date(2023, 1, 3) + timedelta(days=i) for i in range(1150)]
    dates = [day.isoformat() for day in days if session("us", day)]
    versions = ["long-one", "long-two"]
    for version in versions:
        _save(version, "us", [(day, 100, 0, 0, 0) for day in dates])
    tool = PortfolioSummaryTool()
    args = dict(journal_versions=versions, reporting_currency="HKD")
    expected = combined_attribution(versions, "HKD")["template"]
    assert len(expected) > 6000
    lines = ["HKD,USD"]
    while True:
        raw = deliver_tool_result(tool.execute(**args), None, None, tool_name=tool.name)
        page = json.loads(raw)
        assert page["status"] == "rates_required"
        header, *rows = page["template"].splitlines()
        assert header == lines[0] and rows
        lines.extend(rows)
        if "next_page_cursor" not in page:
            break
        args["page_cursor"] = page["next_page_cursor"]
        assert len(lines) <= len(dates)
    assert "\n".join(lines) == expected
    assert "page_cursor" in args
    assert json.loads(tool.execute(**args, anchor=dates[1]))["status"] == "error"
    assert json.loads(tool.execute(**dict(args, reporting_currency="EUR")))["status"] == "error"
    filled = "\n".join([lines[0], *(line + "7.75" for line in lines[1:])])
    assert json.loads(tool.execute(**args, fx_csv=filled))["status"] == "error"
    args.pop("page_cursor")
    report = json.loads(tool.execute(**args, fx_csv=filled))
    assert report["status"] == "ok" and report["closing"] == 1550 and report["net"] == 0


@pytest.mark.parametrize("other", [1, 2])
def test_shared_split_requires_consistent_opening_units(other):
    import sqlite3
    from src.personal.combined import _first_conflict

    symbol = "AAPL.US"
    versions = ["split-a", "split-b"]
    for version, ratio in zip(versions, [2, other], strict=True):
        _save(version, "us", US)
        opening = {symbol: dict(qty=1, value=50)}
        daily = {
            FIRST: dict(cash=100, nav=150, flow=0, positions=opening),
            LAST: dict(cash=100, nav=100 + 25 * ratio, flow=0,
                       positions={symbol: dict(qty=ratio, value=25 * ratio)}),
        }
        terms = dict(ratio="2.0" if version == versions[0] else ratio, cash=0)
        actions = {LAST: {symbol: terms}} if ratio != 1 else {}
        inputs = dict(cash=100, initial=opening, flows={}, actions=actions)
        prices = {"SPY.US": {"dates": list(daily)},
                  symbol: dict(dates=list(daily), columns=["close"], rows=[[50], [25]])}
        with store() as db, db:
            db.execute("UPDATE studies SET records='[]', inputs=?, daily=? WHERE version=?",
                       (json.dumps(inputs), json.dumps(daily), version))
            db.execute("UPDATE histories SET payload=? WHERE version=?",
                       (zlib.compress(json.dumps({"prices": prices}).encode()), version))
    for order in (versions, versions[::-1]):
        if other == 1:
            with pytest.raises(ValueError, match=f"journal_conflicting_split: us AAPL.US {LAST}"):
                combined_attribution(order, "USD")
        else:
            assert combined_attribution(order, "USD")["price"] == 0
        with store() as sources, sqlite3.connect(":memory:") as paper:
            journals = list(enumerate(order))
            shadow = {0: {}, 1: {}}
            conflict = _first_conflict(sources, paper, journals, FIRST, LAST, shadow_splits=shadow)
            assert conflict == ((LAST, "us", symbol, "split") if other == 1 else None)


def test_shadow_only_overnight_positions_checked_after_shared_anchor():
    import sqlite3
    from src.personal.combined import _first_conflict

    _save("flat-a", "us", US)
    _save("flat-b", "us", US)
    journals = [(1, "flat-a"), (2, "flat-b")]
    shadow = {1: {FIRST: {"AAPL.US": 2}, LAST: {"AAPL.US": 1}},
              2: {FIRST: {"AAPL.US": 1}, LAST: {"AAPL.US": 2}}}
    with store() as sources, sqlite3.connect(":memory:") as paper:
        assert _first_conflict(sources, paper, journals, FIRST, LAST, shadow_splits=shadow) == (
            LAST, "us", "AAPL.US", "split",
        )
        del shadow[1][LAST]  # No overnight exposure in the first strategy.
        assert _first_conflict(sources, paper, journals, FIRST, LAST, shadow_splits=shadow) is None


@pytest.mark.parametrize("remaining", [0.01, 0.02])
def test_withdrawal_does_not_change_return_on_independent_cash(remaining):
    """A translated withdrawal cannot consume precision in another account."""
    _save("out", "us", [(FIRST, 10**14, 0, 0, 0), (LAST, 0, -(10**14), 0, 0)])
    _save("kept", "us", [(FIRST, 0.01, 0, 0, 0), (LAST, remaining, 0, remaining - 0.01, 0)])
    rates = f"HKD,USD\n{FIRST},7.123456789123\n{LAST},7.123456789123"
    for versions in (["out", "kept"], ["kept", "out"]):
        report = combined_attribution(versions, "HKD", fx_csv=rates, detail_date=LAST)
        assert report["twr"] == (0 if remaining == 0.01 else 1)
        assert report["max_drawdown"] == 0
        assert report["curve"][-1]["twr"] == report["twr"]


@pytest.mark.parametrize("surface", ["native", "translated", "combined", "api", "agent", "cli"])
def test_late_dividend_after_withdrawal_is_income_without_a_return_base(surface, tmp_path, capsys):
    from argparse import Namespace
    from cli.commands.portfolio import _run_portfolio, common
    from src.portfolio.attribution import journal_attribution

    _save("late", "hk", [(FIRST, 800, 0, 0, 0), (HOLIDAY, 8, -800, 10, 2), (LAST, 8, 0, 0, 0)])
    _save("empty", "us", [(FIRST, 0, 0, 0, 0), (LAST, 0, 0, 0, 0)])
    rates = FX.replace("USD,HKD", "HKD,USD")
    if surface == "combined":
        report = combined_attribution(["empty", "late"], "USD", fx_csv=FX, detail_date=HOLIDAY)
        assert report["daily_detail"]["net"] == 0.8
    elif surface == "api":
        app = FastAPI()
        register_portfolio_routes(app)
        app.dependency_overrides[require_auth] = lambda: None
        with TestClient(app) as client:
            response = client.post("/api/portfolio/attribution/fx",
                                   json=dict(version="late", start=HOLIDAY, end=LAST, fx_csv=rates))
            assert response.status_code == 200, response.text
            report = response.json()
    elif surface == "agent":
        reply = json.loads(PortfolioSummaryTool().execute(journal_version="late", start=HOLIDAY, fx_csv=rates))
        report = reply["attribution"]["translation"]
    elif surface == "cli":
        path = tmp_path / "rates.csv"
        path.write_text(rates)
        args = Namespace(portfolio_command="attribution", version="late", start=HOLIDAY, end=LAST, fx_csv=path)
        capsys.readouterr()
        assert _run_portfolio(args) == common.EXIT_SUCCESS
        report = json.loads(capsys.readouterr().out)["translation"]
    else:
        native = journal_attribution("late", HOLIDAY, fx_csv=rates)
        report = native if surface == "native" else native["translation"]
    assert report["twr"] is report["max_drawdown"] is None
    assert report["zero_capital_sessions"] == 1
    gap, funded = report["return_periods"]
    assert gap == dict(start=HOLIDAY, end=HOLIDAY, funded=False, sessions=1)
    assert funded["start"] == LAST and funded["twr"] == (0 if surface == "native" else 0.25)
    assert report["cash_flow"] == (-800 if surface == "native" else -100)
    assert report["net"] == report["closing"] == (8 if surface == "native" else 1)
    if surface != "native":
        assert (report["dividends"], report["fees"], report["fx_effect"]) == (1.25, 0.25, 0)


def test_zero_capital_never_licenses_an_unfunded_trade():
    from src.portfolio.attribution import journal_attribution

    _save("roundtrip", "us", [(FIRST, 100, 0, 0, 0), (LAST, 3, -100, 0, 0)])
    records = [dict(when=LAST, symbol="SPY.US", side=side, qty=1, price=price, fee=0)
               for side, price in [("buy", 10), ("sell", 13)]]
    with store() as db, db:
        db.execute("UPDATE studies SET records=? WHERE version='roundtrip'", (json.dumps(records),))
    with pytest.raises(ValueError, match="nonpositive_capital"):
        journal_attribution("roundtrip")


def test_late_dividend_reconciles_statement_and_other_capital_keeps_earning():
    from src.portfolio.attribution import journal_attribution

    _save("late", "hk", [(FIRST, 800, 0, 0, 0), (HOLIDAY, 8, -800, 10, 2), (LAST, 8, 0, 0, 0)])
    statement = f"""start,{HOLIDAY}
end,{LAST}
currency,HKD
opening,800
cash_flow,-800
asset_flow,0
dividends,10
fees,2
closing,8
closing_cash,8
positions,0
daily,{HOLIDAY},8,8,-800,0,10,2
daily,{LAST},8,8,0,0,0,0
credits,{HOLIDAY},1,02800.HK,10,2
credits,{LAST},0
"""
    native = journal_attribution("late", HOLIDAY, statement_csv=statement)
    assert native["statement"]["matched"]
    other = statement.replace("02800.HK", "00700.HK")
    mismatch = journal_attribution("late", HOLIDAY, statement_csv=other)["statement"]
    assert not mismatch["matched"] and mismatch["daily"]["first_difference"] == HOLIDAY
    for versions in (["late", "a"], ["a", "late"]):
        report = combined_attribution(versions, "USD", fx_csv=FX)
        assert report["net"] == 5 and report["cash_flow"] == -90
        assert report["curve"][1]["twr"] == 0.008
        assert report["twr"] == pytest.approx(100.8 / 100 * 115 / 110.8 - 1)
        assert "return_periods" not in report


@pytest.mark.parametrize("profit", [0, 3])
@pytest.mark.parametrize("scope", ["full", "slice", "combined"])
def test_unfunded_trade_cannot_seed_a_later_period(scope, profit):
    from src.portfolio.attribution import journal_attribution

    _save("roundtrip", "hk", [(FIRST, 100, 0, 0, 0), (HOLIDAY, profit, -100, 0, 0),
                               (LAST, profit + 20, 20, 0, 0)])
    records = [dict(when=HOLIDAY, symbol="02800.HK", side=side, qty=1, price=price, fee=0)
               for side, price in [("buy", 10), ("sell", 10 + profit)]]
    with store() as db, db:
        db.execute("UPDATE studies SET records=? WHERE version='roundtrip'", (json.dumps(records),))
    with pytest.raises(ValueError, match=f"journal_nonpositive_capital: {HOLIDAY}"):
        if scope == "combined":
            combined_attribution(["b", "roundtrip"], "HKD", anchor=HOLIDAY)
        else:
            journal_attribution("roundtrip", LAST if scope == "slice" else None)


def test_prior_late_dividend_can_fund_a_later_period():
    from src.portfolio.attribution import journal_attribution

    _save("late", "hk", [(FIRST, 800, 0, 0, 0), (HOLIDAY, 8, -800, 10, 2), (LAST, 9, 0, 1, 0)])
    report = journal_attribution("late", LAST)
    assert report["opening"] == 8 and report["net"] == 1
    assert report["twr"] == 0.125


def test_legacy_correction_cannot_hide_its_origin_behind_a_second_parent():
    _save("fork", "us", US, parent="a")
    _save("child", "us", US, parent="fork")
    with store() as db, db:
        db.execute("""UPDATE studies SET inputs='{"reconciled_from":"a","reconciled_from":null}'
                      WHERE version='fork'""")
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        combined_attribution(["a", "child"], "USD")
    assert combined_attribution(["a", "b"], "USD", fx_csv=FX)["closing"] == 225


@pytest.mark.parametrize("column,before,after", [
    ("inputs", '"flows": {', '"flows": {"2025-07-04": 999,'),
    ("records", '"fee": 0', '"fee": 999, "fee": 0'),
    ("daily", '"nav": 888', '"nav": 999, "nav": 888'),
    ("report", '{}', '{"accepted": true, "accepted": false}'),
])
def test_ambiguous_legacy_journal_never_supplies_a_balance_or_fx_template(column, before, after):
    from src.personal.service import strategies
    from src.portfolio.attribution import journal_attribution

    with store() as db, db:
        raw = db.execute("SELECT * FROM studies WHERE version='b'").fetchone()[column]
        assert before in raw
        db.execute(f"UPDATE studies SET {column}=? WHERE version='b'", (raw.replace(before, after, 1),))
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        journal_attribution("b")
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        combined_attribution(["a", "b"], "USD")
    result = {r["version"]: r for r in strategies(preview=True)}
    assert result["b"]["error"] == "journal_evidence_unavailable" and "opening" not in result["b"]
    assert result["a"]["opening"]["nav"] == 114


@pytest.mark.parametrize("key", ["source_id", "version", "through", "market", "run_id", "opening"])
def test_legacy_model_cannot_replace_account_identity_or_balance(key):
    from src.personal.service import strategies

    with store() as db, db:
        db.execute("UPDATE studies SET report=? WHERE version='b'", (json.dumps({key: "a"}),))
    broken, healthy = strategies(preview=False)
    assert broken.get("error") == "journal_evidence_unavailable"
    assert broken["source_id"] == broken["version"] == "b" and "opening" not in broken
    assert healthy["source_id"] == "a" and "error" not in healthy


def test_account_breakdown_reconciles_without_changing_combined_totals():
    body = dict(versions=["a", "b"], currency="USD", fx_csv=FX, detail_date=HOLIDAY)
    base = combined_attribution(**body)
    app = FastAPI()
    register_portfolio_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/portfolio/attribution/combine", json={**body, "account_breakdown": True})
    assert response.status_code == 200
    result = response.json()
    assert result["accounts"][0]["positions"][0]["net"] == 4
    assert result["accounts"][1]["positions"][0]["net"] == 1
    assert result["daily_detail"]["accounts"][0]["positions"] == []
    assert result["daily_detail"]["accounts"][1]["cash_fx"] == -22.2
    for period in (result, result["daily_detail"]):
        for account in period["accounts"]:
            assert sum(p["net"] for p in account.pop("positions")) + account.pop("cash_fx") == pytest.approx(account["net"])
    assert result == base


def test_same_instrument_stays_distinct_in_each_version():
    _save("c", "us", [(FIRST, 100, 0, 0, 0), (LAST, 102, 0, 2, 0)])
    report = combined_attribution(["a", "c"], "USD", account_breakdown=True)
    assert report["positions"][0]["net"] == 6
    assert [(a["version"], a["positions"][0]["net"]) for a in report["accounts"]] == [("a", 4), ("c", 2)]
