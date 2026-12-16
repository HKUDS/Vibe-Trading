"""Read-only reconciliation with real SQLite storage and pinned observations."""

from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import portfolio_routes
from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.service import PortfolioService
from src.portfolio.store import PortfolioStore
from src.tools.portfolio_tool import PortfolioSummaryTool


@pytest.fixture
def observed(tmp_path, request):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("private-id", "longbridge-live-sdk-readonly", "Private name")
    settings.save({"sources": [{"connection_id": "private-id", "label": "Private name"}]})
    listings = iter(["700.HK", getattr(request, "param", "700.HK")])
    quotes = iter([80, 90])
    rates = iter(["8", "7.5"])
    quantities = iter([10, 12])
    nav = iter([800, 1100])
    service = PortfolioService(
        PortfolioStore(tmp_path / "history.db"),
        settings_store=settings,
        get_account=lambda profile_id: {"balances": [{"net_assets": next(nav), "currency": "HKD"}]},
        get_positions=lambda profile_id: {
            "positions": [{"symbol": next(listings), "quantity": next(quantities), "market": "HK", "currency": "HKD"}]
        },
        get_quote=lambda *args, **kwargs: {"quote": {"last": next(quotes)}},
        fx_fetcher=lambda: (Decimal("7"), Decimal(next(rates)), "2026-12-01T00:00:00+00:00"),
    )
    return service, service.refresh(), service.refresh()


@pytest.mark.parametrize("observed", ["700.HK", "HK.00700"], indirect=True)
def test_value_bridge(observed, monkeypatch):
    service, start, end = observed
    report = service.changes()
    assert report["status"] == "ok", report
    assert report["price_usd"] == 12.5
    assert report["fx_usd"] == pytest.approx(7.5)
    assert report["inventory_usd"] == 24
    assert report["positions"][0]["quantity_change"] == 2
    assert report["residual_usd"] == pytest.approx(20 / 7.5)
    assert report["change_usd"] == pytest.approx(
        sum(report[k] for k in ("price_usd", "fx_usd", "inventory_usd", "cash_usd", "residual_usd"))
    )
    assert service.changes(start["snapshot_id"])["status"] == "unavailable"
    assert service.changes(start["snapshot_id"], end["snapshot_id"])["status"] == "unavailable"
    assert service.changes(baseline_id="missing")["status"] == "unavailable"
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    response = TestClient(app).get(
        "/api/portfolio/changes", params={"snapshot_id": end["snapshot_id"], "baseline_id": start["snapshot_id"]}
    )
    assert response.json() == report
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    answer = PortfolioSummaryTool().execute(compare_from="previous")
    assert "quantity_direction" in answer and "quantity_change" not in answer
    assert "opening_usd" not in answer and "closing_usd" not in answer
    assert "private-id" not in answer and "Private name" not in answer


@pytest.mark.parametrize("case", ["missing_price", "stale", "partial", "scope", "cash", "origin", "missing_fx"])
def test_inadequate_evidence(observed, case):
    from src.portfolio.changes import explain_changes

    _, first, last = observed
    if case == "missing_price":
        last["positions"][0]["priced"] = False
    elif case == "stale":
        last["fx"]["stale"] = True
    elif case == "partial":
        first["complete"] = False
    elif case == "scope":
        last["accounts"][0]["source_id"] = "different"
    elif case == "origin":
        first["accounts"][0]["read_origin"] = "connector"
    elif case == "cash":
        first["accounts"][0]["include_cash"] = False
    else:
        del last["fx"]["rates"]["HKD"]
    report = explain_changes(first, last)
    assert report["status"] == "unavailable"
    if case in ("missing_fx", "stale"):
        assert report["reason"] == ("missing_fx" if case == "missing_fx" else "stale_fx")


def test_local_weight_event_is_opt_in_private_and_idempotent(monkeypatch, tmp_path):
    from src.scheduling import inbox

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("example", "ibkr-live-local-readonly", "Private")
    settings.save({"sources": [{"connection_id": "example", "label": "Private"}]})
    qty = iter([1, 2, 3, 4, 5])
    from src.trading import service as trading

    monkeypatch.setattr(trading, "get_account", lambda profile, **kw: {
        "account": "U123", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}],
    })
    monkeypatch.setattr(trading, "get_positions", lambda profile, **kw: {
        "account": "U123", "positions": [
            {"symbol": "AAPL", "sec_type": "STK", "exchange": "SMART", "currency": "USD", "position": next(qty)}
        ],
    })
    monkeypatch.setattr(trading, "get_quote", lambda *args, **kw: {"quote": {"last": 100}})
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00")
    ))
    service = PortfolioService(settings_store=settings)
    service.refresh()
    service.refresh()
    assert not (tmp_path / "scheduled_research" / "inbox.db").exists()
    rule = inbox.Rule(
        source="local",
        topic="portfolio_weight_pp",
        symbol="AAPL.US",
        kind="agent",
        objective="Investigate public filings",
        threshold=5,
    )
    inbox.subscribe(rule)
    snapshot = service.refresh()
    service._publish_weight_changes(snapshot)
    with inbox._db() as db:
        assert db.execute("select count(*) from tickets").fetchone()[0] == 1
        assert db.execute("select state from tickets").fetchone()[0] == "review"
        body = db.execute("select body from signals").fetchone()[0]
        assert "Private" not in body and "quantity" not in body
        event = inbox.Event.model_validate_json(body)
        assert event.value == 10 and event.symbol == "AAPL.US"
        with pytest.raises(ValueError, match="reserved_source"):
            inbox.ingest(event)
    service.refresh()
    with inbox._db() as db:
        assert db.execute("select count(*) from tickets where reason='cooldown'").fetchone()[0] == 1


def test_separate_balances_use_latest_close_only(tmp_path, monkeypatch, observed):
    from datetime import datetime, timezone
    from src.paper.ledger import Ledger
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    now = datetime.now(timezone.utc)
    with Ledger.open(path) as ledger:
        ids = [
            ledger.create(name, "HKD", 1000, now, request_id=name, automatic=False)
            for name in ("Visible", "Pending", "Lookback", "Hidden")
        ]
        with ledger.transaction() as db:
            db.execute("UPDATE accounts SET hidden=1 WHERE id=?", (ids[-1],))
            db.execute(
                "INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source) VALUES(?, 'private','v','2026-12-01','2026-12-01','v')",
                (ids[0],),
            )
            for i, aid in enumerate(ids):
                db.execute(
                    "INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional) VALUES(?, '2026-12-01','1000','200','800','{}',?,?)",
                    (aid, int(i == 2), int(i == 1)),
                )
            db.execute(
                "INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional) "
                "VALUES(?, '2026-11-30','920','120','800','{}',0,0)", (ids[0],),
            )
            db.execute(
                "INSERT INTO shadow_flows(account_id,day,amount,applied) VALUES(?, '2026-12-01','80',1)",
                (ids[0],),
            )
    before = path.read_bytes()
    service, _, latest = observed
    result = service.accounts(latest["snapshot_id"])
    assert len(result["accounts"]) == 4 and "total" not in result
    live = result["accounts"][0]
    assert live["environment"] == "live" and live["currency"] == "USD"
    shadow = next(r for r in result["accounts"] if r["environment"] == "shadow")
    assert shadow["history"] == [
        {"at": "2026-11-30", "nav": 920}, {"at": "2026-12-01", "nav": 1000, "flow": 80}
    ]
    assert all(r["history"] == [{"at": "2026-12-01", "nav": None}]
               for r in result["accounts"] if r["environment"] == "paper")
    assert shadow["exposure"] == 0.8 and shadow["currency"] == "HKD"
    assert all(r["nav"] is None for r in result["accounts"] if r["environment"] == "paper")
    assert len(account_overview(None)["accounts"]) == 3
    answer = PortfolioSummaryTool().execute(account_overview=True)
    assert "Visible" not in answer and "paper_id" not in answer and "shadow" in answer
    assert before == path.read_bytes()
    with pytest.raises(ValueError):
        service.accounts("revoked")


def test_exposure_nets_lots_per_source_and_keeps_short_risk(observed):
    from copy import deepcopy
    from src.portfolio.accounts import account_overview

    _, start, end = observed
    risk = account_overview(start)["accounts"][0]["risk"]
    assert risk["gross"] == 1 and risk["currency_net"] == {"HKD": 1}
    assert account_overview(end)["accounts"][0]["risk"] is None  # Unexplained remainder
    snapshot = deepcopy(start)
    base = snapshot["positions"][0]
    snapshot["positions"] = [
        {**base, "quantity": 8, "market_value_usd": 80},
        {**base, "quantity": 4, "market_value_usd": 40},
        {**base, "quantity": -1, "market_price": 20, "market_value_usd": -20,
         "symbol": "AAPL.US", "price_currency": "USD", "market": "US"},
        {**base, "market_value_usd": 999, "source_id": "other"},
    ]
    snapshot["accounts"][0]["position_count"] = 3
    risk = account_overview(snapshot)["accounts"][0]["risk"]
    assert risk["gross"] == 1.4 and risk["long"] == 1.2 and risk["short"] == 0.2
    assert risk["hhi"] == pytest.approx((120**2 + 20**2) / 140**2)
    assert risk["largest_weight"] == 1.2 and risk["largest"] == base["symbol"]
    assert risk["currency_net"] == {"USD": -0.2, "HKD": 1.2}
    snapshot["fx"]["stale"] = True
    assert account_overview(snapshot)["accounts"][0]["risk"] is None
    snapshot["fx"]["stale"] = False
    snapshot["positions"][1]["market_value_usd"] = 39
    assert account_overview(snapshot)["accounts"][0]["risk"] is None


@pytest.mark.parametrize(("listing", "canonical", "currency", "market"), [
    ("700.HK", "0700.HK", "HKD", "HK"),
    ("600000.SH", "600000.SH", "CNY", "SH"),
    ("000001.SZ", "000001.SZ", "CNY", "SZ"),
])
def test_weight_agent_binds_local_market(tmp_path, monkeypatch, listing, canonical, currency, market):
    import json
    from src.scheduling import inbox, inbox_worker, inquiry

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("demo", "longbridge-live-sdk-readonly", "Private")
    settings.save({"sources": [{"connection_id": "demo", "label": "Private"}]})
    counts = iter([1, 2])
    monkeypatch.setattr(PortfolioService, "_read_longbridge_isolated", lambda self, connection_id: {
        "grant_digest": connection_id.binding_key,
        "account": {"balances": [{"net_assets": 1000, "currency": currency}]},
        "positions": {"positions": [
            {"symbol": listing, "quantity": next(counts), "market": market, "currency": currency}
        ]},
        "quotes": {"quotes": [{"symbol": listing, "last": 100}]},
    })
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00")
    ))
    service = PortfolioService(settings_store=settings)
    spec = dict(source="local", topic="portfolio_weight_pp", symbol="00700.HK" if market == "HK" else listing,
                threshold=3, kind="agent", objective="Explain the change")
    for overrides in (dict(source="external"), dict(kind="backtest"), dict(topic="return_pct"), dict(symbol="80011.HK")):
        with pytest.raises(ValueError):
            inbox.Rule(**(spec | overrides))
    default_rule = inbox.subscribe(inbox.Rule(**spec))
    opted = inbox.subscribe(inbox.Rule(**spec, include_weight_effects=True))
    assert default_rule != opted
    service.refresh()
    assert service.refresh()["accounts"][0]["read_origin"] == "connector"
    with inbox._db() as db:
        assert "weight_effects" not in db.execute("SELECT body FROM signals").fetchone()[0]
        base = db.execute("SELECT payload FROM tickets WHERE rule=?", (default_rule,)).fetchone()[0]
        assert "weight_effects" not in base
        row = db.execute("SELECT * FROM tickets WHERE rule=?", (opted,)).fetchone()
        assert row and row["state"] == "review" and row["symbol"] == canonical
        with pytest.raises(ValueError):
            inbox.Request.model_validate_json(row["payload"])

    def inspect(request, folder, policy, event, **kwargs):
        assert request.symbol == canonical == event["symbol"]
        assert event["value"] == pytest.approx(10)
        assert event["weight_effects"] == pytest.approx(dict(price=0, fx=0, inventory=10, denominator=0))
        assert "Private" not in str(event)
        config = json.loads((folder / "config.json").read_text())
        assert config["codes"] == [canonical] and config["source"] == "auto"
        assert "slippage_us" not in config
        return {"checked": True}

    monkeypatch.setattr(inquiry, "investigate", inspect)
    inbox.change(row["id"], "approve")
    with inbox._db() as db:
        approved = db.execute("SELECT * FROM tickets WHERE id=?", (row["id"],)).fetchone()
        assert approved["state"] == "queued"
    assert inbox_worker._run(approved)["checked"]


def test_weight_driver_reconciliation_and_denominator_only(observed):
    from copy import deepcopy
    from src.portfolio.changes import weight_effects

    _, first, last = observed
    ticker = first["positions"][0]["symbol"]
    end = Decimal(str(last["totals"]["usd"]))
    delta = Decimal("14400") / end - 100
    parts = weight_effects(first, last, ticker, Decimal(100), delta)
    assert parts == pytest.approx({
        "price": 1250 / float(end), "fx": 750 / float(end), "inventory": 2400 / float(end),
        "denominator": 100 * (100 / float(end) - 1)
    })
    assert sum(parts.values()) == pytest.approx(float(delta))
    assert weight_effects(first, last, ticker, Decimal(100), delta + 1) is None
    unchanged = deepcopy(first)
    unchanged["totals"]["usd"] = 200
    assert weight_effects(first, unchanged, ticker, Decimal(100), Decimal(-50)) == {
        "price": 0, "fx": 0, "inventory": 0, "denominator": -50,
    }


def test_two_accounts_keep_offsetting_residuals_and_cash_only_rows(tmp_path, monkeypatch):
    from src.portfolio.changes import explain_changes

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("hk", "longbridge-live-sdk-readonly", "Hong Kong")
    settings.connection_store.ensure("us", "ibkr-live-local-readonly", "New York")
    settings.save({"sources": [{"connection_id": key, "label": key} for key in ("hk", "us")]})
    hk = iter([800, 880])
    cash = iter([200, 190])

    def account(profile_id):
        if profile_id.startswith("longbridge"):
            return {"balances": [{"net_assets": next(hk), "currency": "HKD"}]}
        return {"account": "U123", "summary": [{"tag": "NetLiquidation", "value": next(cash), "currency": "USD"},
                            {"tag": "TotalCashValue", "value": 180, "currency": "USD"}]}

    service = PortfolioService(
        settings_store=settings,
        get_account=account,
        get_positions=lambda profile_id: {"account": "U123", "positions": [] if profile_id.startswith("ibkr") else [
            {"symbol": "700.HK", "quantity": 10, "market": "HK", "currency": "HKD"}]},
        get_quote=lambda *args, **kwargs: {"quote": {"last": 80}},
        fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00"),
    )
    first = service.refresh()
    last = service.refresh()
    report = service.changes(last["snapshot_id"], first["snapshot_id"])
    assert report["status"] == "ok", report
    assert report["residual_usd"] == report["change_usd"] == 0
    assert not report["positions"]
    first["accounts"].reverse()
    assert explain_changes(first, last) == report
    rows = {a["source_id"]: row for a, row in zip(last["accounts"], report["accounts"], strict=True)}
    assert rows["hk"]["residual_usd"] == 10
    assert rows["us"]["residual_usd"] == -10
    assert rows["us"]["opening_usd"] == 200 and rows["us"]["closing_usd"] == 190
    last["accounts"][0]["total_usd"] += 1
    assert explain_changes(first, last)["status"] == "unavailable"


def test_account_series_pin_bindings_gaps_and_private_labels(observed, monkeypatch, tmp_path):
    from copy import deepcopy
    import json

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    service, start, end = observed

    def add(identifier, **updates):
        sample = deepcopy(end)
        sample["snapshot_id"] = identifier
        sample["accounts"][0].update(updates)
        if identifier == "stale":
            sample["fx"]["stale"] = True
        service.store.save_snapshot(sample)

    add("other", binding_key="different", total_usd=999)
    add("basis", include_cash=False, total_usd=555)
    add("different-environment", environment="paper", total_usd=222)
    add("failed", status="error", total_usd=100)
    add("stale")
    add("last", total_usd=200)
    add("future", total_usd=300)

    def values(sid):
        return [p["nav"] for p in service.accounts(sid)["accounts"][0]["history"]]

    assert values(start["snapshot_id"]) == [100]
    assert values("last") == [100, pytest.approx(1100 / 7.5), None, None, 200]
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    response = TestClient(app).get("/api/portfolio/accounts", params={"snapshot_id": "last"})
    assert response.json() == service.accounts("last")
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    answer = PortfolioSummaryTool().execute(account_overview=True, snapshot_id="last")
    assert "Private name" not in answer and "private-id" not in answer and "binding_key" not in answer
    assert [p["nav"] for p in json.loads(answer)["accounts"][0]["history"]] == values("last")


def test_reported_cash_separates_fx_from_balance_movement(tmp_path, monkeypatch):
    import json
    from copy import deepcopy
    from src.portfolio.changes import explain_changes

    settings = PortfolioSettingsStore(tmp_path / "cash.json")
    settings.connection_store.ensure("private-id", "longbridge-live-sdk-readonly", "Private name")
    settings.save({"sources": [{"connection_id": "private-id", "label": "Private name"}]})
    hkd = iter([800, 825])
    rates = iter(["8", "7.5"])

    def account(profile_id):
        value = next(hkd)
        return {"balances": [
            {"currency": "HKD", "total_cash": value, "net_assets": value},
            {"currency": "USD", "total_cash": 30, "net_assets": 30},
        ]}

    service = PortfolioService(
        PortfolioStore(tmp_path / "history.db"), settings_store=settings,
        get_account=account, get_positions=lambda profile_id: {"positions": []},
        fx_fetcher=lambda: (Decimal("7"), Decimal(next(rates)), "2026-12-01T00:00:00+00:00"),
    )
    first, last = service.refresh(), service.refresh()
    from src.portfolio.accounts import account_overview

    earlier = service.accounts(first["snapshot_id"])["accounts"][0]
    assert [point["cash_by_currency"] for point in earlier["history"]] == [{"USD": 30, "HKD": 800}]
    history = service.accounts()["accounts"][0]["history"]
    assert [point["cash"] for point in history] == [130, 140]
    assert history[-1]["cash_by_currency"] == {"USD": 30, "HKD": 825}
    assert earlier["cash_breakdown"]["basis"] == "reported"
    assert earlier["cash_breakdown"]["legs"] == [
        dict(currency="HKD", amount=800, value=100, rate=0.125),
        dict(currency="USD", amount=30, value=30, rate=1),
    ]
    assert service.accounts()["accounts"][0]["cash_breakdown"]["legs"][0]["value"] == 110
    for change in ({"reported_cash": {"HKD": "800"}}, {"include_cash": False}, {"status": "error"}):
        sample = deepcopy(first)
        sample["accounts"][0].update(change)
        assert account_overview(sample)["accounts"][0]["cash_breakdown"] is None
    stale = deepcopy(first)
    stale["fx"]["stale"] = True
    assert account_overview(stale)["accounts"][0]["cash_breakdown"] is None
    report = service.changes()
    assert report["status"] == "ok", report
    assert report["cash_usd"] == report["change_usd"] == 10
    local = service.changes(currency="HKD")
    assert local["cash"] == local["change"] == 10
    assert local["accounts"][0]["cash_effects"] == pytest.approx({"fx": -15, "balance": 25})
    assert report["fx_usd"] == report["residual_usd"] == 0
    split = report["accounts"][0]["cash_effects"]
    assert split == pytest.approx({"fx_usd": 20 / 3, "balance_usd": 10 / 3})
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    overview = PortfolioSummaryTool().execute(account_overview=True, snapshot_id=first["snapshot_id"])
    assert "private-id" not in overview and "Private name" not in overview
    assert json.loads(overview)["accounts"][0]["cash_breakdown"] == earlier["cash_breakdown"]
    answer = PortfolioSummaryTool().execute(compare_from="previous")
    assert json.loads(answer)["changes"]["accounts"][0]["cash_effects"] == split
    assert "reported_cash" not in answer
    for scenario in ("legacy", "rate", "amount", "missing_leg", "bad_rate"):
        sample = deepcopy(first)
        row = sample["accounts"][0]
        if scenario == "legacy":
            del row["reported_cash"]
        elif scenario == "rate":
            del sample["fx"]["rates"]["HKD"]
        elif scenario == "amount":
            row["reported_cash"]["HKD"] = "801"
        elif scenario == "bad_rate":
            sample["fx"]["rates"]["HKD"] = "NaN"
        else:
            del row["reported_cash"]["USD"]
        result = explain_changes(sample, last)
        assert result["cash_usd"] == 10 and result["accounts"][0]["cash_effects"] is None


def test_reported_cash_requires_explicit_currency_and_unambiguous_amounts():
    from src.portfolio.normalization import reported_cash

    assert reported_cash("alpaca", {"account": {"currency": "USD", "cash": 0}}) == {"USD": "0"}
    assert reported_cash("alpaca", {"account": {"cash": 10}}) is None
    assert reported_cash("tiger", {"assets": [{"currency": "HKD", "cash_balance": -5}]}) == {"HKD": "-5"}
    rows = [{"tag": "TotalCashValue", "currency": "HKD", "value": "100.30"}]
    assert reported_cash("ibkr", {"summary": rows}) == {"HKD": "100.30"}
    assert reported_cash("ibkr", {"summary": rows * 2}) is None
    assert reported_cash("ibkr", {"summary": rows + [dict(rows[0], currency="USD")]}) is None


def test_exact_cash_and_position_reconciliation_without_reciprocal_roundoff():
    from src.portfolio.changes import _effects

    parts = _effects(*map(Decimal, ("125", "403", "8", "125", "403", "7.5")))
    assert parts["fx_usd"] == Decimal(125 * 403) / Decimal("7.5") - Decimal(125 * 403) / 8


def test_ambiguous_listing_is_not_an_exit_signal(observed, monkeypatch):
    service, start, end = observed
    rule = {"0700.HK": True}
    assert not list(service._weight_observations(end, rule))
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        snapshot["accounts"][0]["read_origin"] = "connector"
    assert len(list(service._weight_observations(end, rule))) == 1
    end["positions"][0]["market"] = "NYSE"
    assert not list(service._weight_observations(end, rule))


def test_agent_pages_all_changes_and_preserves_pinned_scope(tmp_path, monkeypatch):
    import json

    from src.config.limits import TOOL_RESULT_LIMIT
    from src.product.result_artifacts import deliver_tool_result

    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("private-id", "longbridge-live-sdk-readonly", "Private name")
    settings.save({"sources": [{"connection_id": "private-id", "label": "Private name"}]})
    qty = iter([1, 2, 3])
    service = PortfolioService(
        PortfolioStore(tmp_path / "history.db"), settings_store=settings,
        get_account=lambda profile_id: {"balances": [{"net_assets": 100000, "currency": "HKD"}]},
        get_positions=lambda profile_id: {"positions": [
            {"symbol": f"{i}.HK", "quantity": n, "market": "HK", "currency": "HKD"}
            for n in [next(qty)] for i in range(700, 765)
        ]},
        get_quote=lambda *args, **kwargs: {"quote": {"last": 80}},
        fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00"),
    )
    start, end = service.refresh(), service.refresh()
    expected = service.changes()
    assert len(expected["positions"]) == 65
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    tool = PortfolioSummaryTool()
    latest = json.loads(tool.execute(compare_from="previous"))
    params = dict(snapshot_id=end["snapshot_id"], compare_from=start["snapshot_id"])
    holdings, changes = [], []
    for index in range(65):
        raw = deliver_tool_result(tool.execute(**params), None, None, tool_name=tool.name)
        assert len(raw) <= TOOL_RESULT_LIMIT
        assert not any(text in raw for text in ("Private name", "private-id", "quantity_change", "opening_usd"))
        page = json.loads(raw)
        assert page["page"]["row_offset"] == len(changes)
        assert page["changes"]["change_usd"] == expected["change_usd"]
        holdings.extend(page["context"]["holdings"])
        changes.extend(page["changes"]["positions"])
        if index == 0:
            service.refresh()
            stale = tool.execute(compare_from="previous", page_cursor=latest["next_page_cursor"])
            assert json.loads(stale)["status"] == "error"
        if "next_page_cursor" not in page:
            break
        params["page_cursor"] = page["next_page_cursor"]
    assert holdings == service.analysis_context(end["snapshot_id"])["holdings"]
    assert [row["instrument"] for row in changes] == [row["instrument"] for row in expected["positions"]]
    assert all(row["quantity_direction"] == "increase" for row in changes)


def test_analysis_warnings_do_not_republish_private_source_labels(observed, monkeypatch):
    import json

    service, start, _ = observed
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    for reason in ("experimental", "failed"):
        if reason == "failed":
            def offline(_):
                raise ConnectionError("offline")

            monkeypatch.setattr(service, "_get_account", offline)
            monkeypatch.setattr(service, "_fx_fetcher", lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00Z"))
            start = service.refresh()
            assert not start["complete"] and not start["positions"]
        else:
            start["snapshot_id"] = reason
            start["accounts"][0]["portfolio_compatibility"] = {"level": "experimental"}
            notices = service._warnings(start["accounts"], start["positions"], False)
            start["warning_details"] = notices
            start["warnings"] = [notice["message"] for notice in notices]
            service.store.save_snapshot(start)
        sid = start["snapshot_id"]
        assert "Private name" in str(service.snapshot_by_id(sid)["warnings"])
        with TestClient(app) as client:
            response = client.get("/api/portfolio/analysis-context", params={"snapshot_id": sid})
            assert response.status_code == 200
            assert "Private name" not in response.text and "private-id" not in response.text
            warning = "excluded" if reason == "failed" else "verification"
            assert any(warning in msg and "account_1" in msg for msg in response.json()["context"]["warnings"])
        options = {"target_weights": {"CASH": 1}} if reason == "experimental" else {}
        answer = PortfolioSummaryTool().execute(snapshot_id=sid, **options)
        assert "Private name" not in answer and "private-id" not in answer
        assert json.loads(answer)["status"] == "ok"
        if options:
            assert "account_1" in str(json.loads(answer)["proposal"]["limitations"])


@pytest.mark.parametrize(("ticker", "venue"), [
    ("HK.00700", "SEHK"), ("0700.HK", "HKEX"), ("700", "HK"),
])
def test_equivalent_stock_codes_preserve_the_value_bridge_and_agent_effects(observed, monkeypatch, ticker, venue):
    from src.portfolio.changes import explain_changes

    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        snapshot["accounts"][0]["read_origin"] = "connector"
    expected = explain_changes(start, end)
    _, effects = next(service._weight_observations(end, {"0700.HK": True}))
    end["positions"][0].update(symbol=ticker, market=venue)
    actual = explain_changes(start, end)
    assert actual == expected
    event, parts = next(service._weight_observations(end, {"0700.HK": True}))
    assert event.symbol == "0700.HK" and parts == effects
    assert parts["price"] > 0 and parts["fx"] > 0


def test_incomplete_inventory_or_changed_asset_category_is_not_an_exit(observed, monkeypatch):
    from copy import deepcopy
    from src.portfolio.changes import explain_changes

    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        snapshot["accounts"][0]["read_origin"] = "connector"
    rule = {"0700.HK": True}
    missing = deepcopy(end)
    missing["positions"].clear()
    assert explain_changes(start, missing)["status"] == "unavailable"
    assert not list(service._weight_observations(missing, rule))
    missing["accounts"][0]["position_count"] = 0
    missing["accounts"][0]["priced_position_count"] = 0
    missing["accounts"][0]["priced_value_usd"] = 0
    event, _ = next(service._weight_observations(missing, rule))
    assert event.value == -100
    for asset in ("fund", "unknown", "", None):
        changed = deepcopy(end)
        changed["positions"][0].update(asset_type=asset, symbol="HK.00700")
        assert not list(service._weight_observations(changed, rule))


def test_another_accounts_non_equity_does_not_mask_a_stock_move(observed, monkeypatch):
    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        account = snapshot["accounts"][0]
        account["read_origin"] = "connector"
        snapshot["accounts"].append({**account, "source_id": "other"})
        snapshot["positions"].append({**snapshot["positions"][0], "source_id": "other", "asset_type": "fund"})
        snapshot["totals"]["usd"] *= 2
        snapshot["valuation"]["cash_usd"] *= 2
    event, effects = next(service._weight_observations(end, {"0700.HK": True}))
    assert event.value == pytest.approx((1080 / 1100 - 1) * 50)
    assert sum(effects.values()) == pytest.approx(event.value)


def test_partial_cash_requires_reconciled_holdings_and_covered_cash(observed):
    from src.portfolio.changes import explain_changes

    _, start, end = observed
    for snapshot, cash in ((start, 10), (end, 15)):
        account = snapshot["accounts"][0]
        account.update(broker="toss", include_cash=False, cash_usd=None, total_usd=account["priced_value_usd"])
        snapshot["accounts"].append({**account, "broker": "alpaca", "source_id": "cash",
                                      "include_cash": True, "cash_usd": cash, "total_usd": cash,
                                      "position_count": 0, "priced_position_count": 0, "priced_value_usd": 0})
        snapshot["totals"]["usd"] = account["total_usd"] + cash
        snapshot["valuation"].update(cash_usd=None, identified_cash_usd=cash)
    report = explain_changes(start, end)
    assert report["cash_scope"] == "partial" and report["cash_usd"] == 5
    assert report["accounts"][0]["cash_usd"] is None
    assert report["accounts"][1]["cash_usd"] == 5
    assert report["change_usd"] == 49
    for row, key, bad in ((end["valuation"], "identified_cash_usd", 16),
                          (end["accounts"][1], "cash_usd", None),
                          (end["accounts"][0], "cash_usd", 8)):
        original = row[key]
        row[key] = bad
        assert explain_changes(start, end)["status"] == "unavailable"
        row[key] = original
    end["accounts"][0]["total_usd"] += 1
    end["totals"]["usd"] += 1
    assert explain_changes(start, end)["status"] == "unavailable"


def test_history_fx_gaps_share_one_series_on_api_agent_and_cli(observed, monkeypatch):
    from copy import deepcopy
    import json
    from cli.commands import portfolio, parser

    service, start, end = observed
    for key in ("cached", "unknown", "new"):
        sample = deepcopy(end)
        sample["snapshot_id"] = key
        if key == "cached":
            sample["fx"]["stale"] = True
        if key == "unknown":
            del sample["fx"]["stale"]
        service.store.save_snapshot(sample)

    rows = service.history(4)
    assert [r["id"] for r in rows] == [end["snapshot_id"], "cached", "unknown", "new"]
    assert [r["fx_stale"] for r in rows] == [False, True, True, False]
    for row in rows[1:3]:
        assert row["total_usd"] is row["total_cny"] is row["total_hkd"] is row["total_eur"] is None
        assert row["converted_totals"] == {}
    assert all(r["environments"] == ["live"] and r["includes_test_data"] for r in rows)
    assert all(not r["partial_valuation"] for r in rows)
    assert rows[0]["total_hkd"] == rows[-1]["total_hkd"]
    assert service.store.history()[-2]["total_usd"] is not None

    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    assert TestClient(app).get("/api/portfolio/history?limit=4").json()["history"] == rows
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    answer = PortfolioSummaryTool().execute(history_limit=4)
    assert json.loads(answer)["history"] == rows
    assert "Private name" not in answer and "private-id" not in answer and "binding_key" not in answer
    monkeypatch.setattr(portfolio, "_portfolio_service", lambda: service)
    written = []
    monkeypatch.setattr(portfolio.common.console, "print_json", lambda *, data: written.append(data))
    args = parser.build_parser().parse_args(["portfolio", "history", "--limit", "4"])
    assert portfolio._dispatch_portfolio(args) == 0
    assert written == [{"status": "ok", "history": rows}]


def test_portfolio_history_rejects_mixed_scope_and_pins_pages(observed, monkeypatch):
    from copy import deepcopy
    import json

    service, _, end = observed
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    tool = PortfolioSummaryTool()
    for options in ({"history_limit": True}, {"history_limit": 0}, {"history_limit": 2001},
                    {"history_limit": 30, "snapshot_id": "x"}, {"history_limit": 20, "account_overview": True}):
        assert json.loads(tool.execute(**options))["status"] == "error"
    for n in range(24):
        service.store.save_snapshot(dict(deepcopy(end), snapshot_id=f"obs-{n}"))
    first = json.loads(tool.execute(history_limit=25))
    cursor = first["next_page_cursor"]
    last = json.loads(tool.execute(history_limit=25, page_cursor=cursor))
    assert first["history"] + last["history"] == service.history(25)
    assert "next_page_cursor" not in last
    service.store.save_snapshot(dict(end, snapshot_id="changed"))
    assert json.loads(tool.execute(history_limit=25, page_cursor=cursor))["status"] == "error"


@pytest.fixture
def offset_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    sources = []
    for name in ("East", "West"):
        settings.connection_store.ensure(name, "longbridge-live-sdk-readonly", name)
        sources.append({"connection_id": name, "label": name})
    settings.save({"sources": sources})
    lots = iter([
        [{"symbol": "700.HK", "market": "HK", "currency": "HKD", "quantity": 10}],
        [{"symbol": "HK.00700", "market": "HK", "currency": "HKD", "quantity": -4},
         {"symbol": "AAPL.US", "market": "US", "currency": "USD", "quantity": 1}],
    ])
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda profile_id: {"balances": [{"net_assets": 800, "currency": "HKD"}]},
        get_positions=lambda profile_id: {"positions": next(lots)},
        get_quote=lambda *a, **kw: {"quote": {"last": 140 if "AAPL" in str((a, kw)) else 80}},
        fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00"),
    )
    snapshot = service.refresh()
    return service, snapshot


def test_cross_account_risk(offset_accounts, monkeypatch):
    import json

    service, snapshot = offset_accounts
    risk = service.accounts(snapshot["snapshot_id"])["broker_risk"]
    assert risk["account_count"] == 2
    assert (risk["gross"], risk["long"], risk["short"], risk["net"]) == (1.4, 1.2, .2, 1)
    assert risk["currency_net"] == {"USD": .7, "HKD": .3}
    assert risk["hhi"] == .5
    assert risk["positions"][0] == {
        "symbol": "0700.HK", "accounts": 2, "currency": "HKD", "long": .5, "short": .2, "gross": .7, "net": .3,
    }
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    assert TestClient(app).get("/api/portfolio/accounts").json()["broker_risk"] == risk
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    answer = PortfolioSummaryTool().execute(account_overview=True)
    assert json.loads(answer)["broker_risk"] == risk
    assert "East" not in answer and "West" not in answer


@pytest.mark.parametrize("change", [
    {"environment": "paper"}, {"read_origin": "connector"}, {"source_kind": "extraetf"},
    {"cash_usd": 10}, {"status": "error"}, {"broker": "mt5"}, {"unpriced_position_count": 1},
    {"source_id": "west"}, {"priced_position_count": 0},
])
def test_incompatible_sources_leave_independent_risk(offset_accounts, change):
    from src.portfolio.accounts import account_overview

    _, snapshot = offset_accounts
    snapshot["accounts"][0].update(change)
    view = account_overview(snapshot)
    assert view["broker_risk"] == {"status": "unavailable"}
    assert view["accounts"][1]["risk"]["gross"] == 1.8


def test_unresolved_listing_or_stale_fx(offset_accounts):
    from src.portfolio.accounts import account_overview

    _, snapshot = offset_accounts
    snapshot["fx"]["stale"] = True
    assert account_overview(snapshot)["broker_risk"]["status"] == "unavailable"
    snapshot["fx"]["stale"] = False
    snapshot["positions"][0].update(symbol="700.HK", market="US")
    assert account_overview(snapshot)["broker_risk"]["status"] == "unavailable"


@pytest.fixture
def clock_shift(tmp_path, monkeypatch):
    """Capture real snapshots while controlling only broker inputs and the clock."""
    from src.trading import service as trading

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("gateway", "ibkr-live-local-readonly", "Gateway")
    settings.save({"sources": [{"connection_id": "gateway"}]})
    state = {}

    def account(profile, **kw):
        if not state["login"]:
            raise ConnectionError("offline")
        return {"account": state["login"], "summary": [
            {"tag": "NetLiquidation", "value": "1000", "currency": "USD"},
        ]}

    monkeypatch.setattr(trading, "get_account", account)
    monkeypatch.setattr(trading, "get_positions", lambda profile, **kw: {
        "account": state["login"], "positions": [
            {"symbol": "AAPL", "sec_type": "STK", "exchange": "SMART", "currency": "USD", "position": state["qty"]}
        ],
    })
    monkeypatch.setattr(trading, "get_quote", lambda *args, **kw: {"quote": {"last": 100}})
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-09-01T00:00:00+00:00")
    ))
    service = PortfolioService(settings_store=settings)

    def capture(hour, login="U123", qty=1):
        state.update(login=login, qty=qty)
        monkeypatch.setattr("src.portfolio.service._now", lambda: f"2026-09-01T{hour:02}:00:00+00:00")
        return service.refresh()

    return service, capture


def test_clock_rollback_does_not_resurrect_success_or_a_previous_login(clock_shift):
    from src.trading.evidence import capability_evidence

    service, capture = clock_shift
    first = capture(12)
    failed = capture(10, None)
    assert first["complete"] and not failed["complete"]
    assert service.latest()["snapshot_id"] == failed["snapshot_id"]
    assert failed["accounts"][0]["last_success_at"] is None
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert not service.history()
    reads = capability_evidence("ibkr-live-local-readonly")[0]["portfolio_reads"]
    assert reads == [{"connection_id": "gateway", "at": failed["created_at"], "result": "refresh_failed"}]
    switched = capture(11, "U456")
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert service.latest()["snapshot_id"] == switched["snapshot_id"]
    assert [r["id"] for r in service.history()] == [switched["snapshot_id"]]
    assert capture(13, None)["accounts"][0]["last_success_at"] == switched["created_at"]


def test_clock_rollback_cannot_rewrite_research_baselines(clock_shift):
    from src.portfolio.store import archived_weight_status
    from src.scheduling import inbox

    service, capture = clock_shift
    inbox.subscribe(inbox.Rule(source="local", topic="portfolio_weight_pp", symbol="AAPL.US",
                               kind="agent", objective="Review change", threshold=1))
    start = capture(9)
    end = capture(12, qty=2)
    event, _ = next(service._weight_observations(end, {"AAPL.US": False}))
    shifted = capture(10, qty=3)
    assert service.weight_observation_matches(event, None)
    assert archived_weight_status(end["snapshot_id"], event.key.split(":")[-1]) == "matches"
    assert service.changes(end["snapshot_id"])["from_id"] == start["snapshot_id"]
    assert service.changes()["status"] == "unavailable"
    assert service.changes(end["snapshot_id"], shifted["snapshot_id"])["status"] == "unavailable"
    with inbox._db() as db:
        assert db.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
    recovered = capture(13, qty=4)
    assert service.changes()["from_id"] == shifted["snapshot_id"]
    assert [r["id"] for r in service.history()] == [shifted["snapshot_id"], recovered["snapshot_id"]]
    assert [p["at"] for p in service.accounts()["accounts"][0]["history"]] == [
        shifted["created_at"], recovered["created_at"],
    ]


@pytest.mark.parametrize("key,value", [("snapshot_id", "other"), ("created_at", "2026-09-01T08:00:00+00:00")])
def test_mismatched_capture_metadata_cannot_reauthorize_a_login(clock_shift, key, value):
    import json
    from src.trading.evidence import capability_evidence

    service, capture = clock_shift
    first = capture(9)
    latest = capture(10)
    with service.store._connect() as db:
        db.execute("UPDATE portfolio_snapshots SET payload=? WHERE id=?",
                   (json.dumps({**latest, key: value}), latest["snapshot_id"]))
    assert service.latest() is None
    assert service.snapshot_by_id(latest["snapshot_id"]) is None
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert not service.history()
    status, = capability_evidence("ibkr-live-local-readonly")
    assert not status["portfolio_readable"] and not status["portfolio_reads"]
    restored = capture(11)
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert [p["id"] for p in service.history()] == [restored["snapshot_id"]]


def test_ambiguous_gateway_capture_breaks_both_curves(clock_shift):
    import json

    service, capture = clock_shift
    first = capture(8)
    ambiguous = capture(9)
    ambiguous["accounts"] *= 2
    with service.store._connect() as db:
        db.execute("UPDATE portfolio_snapshots SET payload=? WHERE id=?",
                   (json.dumps(ambiguous), ambiguous["snapshot_id"]))
    restored = capture(10)
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert [p["at"] for p in service.accounts()["accounts"][0]["history"]] == [restored["created_at"]]
    assert [p["id"] for p in service.history()] == [restored["snapshot_id"]]


def test_offsetting_accounts(tmp_path, monkeypatch):
    import json

    from src.portfolio.changes import explain_changes

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    sources = []
    for name in ("East", "West"):
        settings.connection_store.ensure(name, "longbridge-live-sdk-readonly", name)
        sources.append({"connection_id": name, "label": name})
    settings.save({"sources": sources})
    nav = iter([400, 80, 800, 800])
    lots = iter([
        [{"symbol": "700.HK", "market": "HK", "currency": "HKD", "quantity": 5}],
        [{"symbol": "HK.00700", "market": "HK", "currency": "HKD", "quantity": 1}],
        [{"symbol": "700.HK", "market": "HK", "currency": "HKD", "quantity": 10}],
        [{"symbol": "HK.00700", "market": "HK", "currency": "HKD", "quantity": -4},
         {"symbol": "AAPL.US", "market": "US", "currency": "USD", "quantity": 1}],
    ])
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda profile_id: {"balances": [{"net_assets": next(nav), "currency": "HKD"}]},
        get_positions=lambda profile_id: {"positions": next(lots)},
        get_quote=lambda *a, **kw: {"quote": {"last": 140 if "AAPL" in str((a, kw)) else 80}},
        fx_fetcher=lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00"),
    )
    first, last = service.refresh(), service.refresh()
    report = service.changes()
    assert report["opposing_instruments"] == 1, report
    assert report["inventory_usd"] == 140
    pair = [p for p in report["positions"] if p.get("opposing_change")]
    assert {p["instrument"] for p in pair} == {"0700.HK"}
    assert [(p["opening_quantity"], p["closing_quantity"]) for p in pair] == [(5, 10), (1, -4)]
    assert sum(p["quantity_change"] for p in pair) == 0
    answer = PortfolioSummaryTool().execute(compare_from="previous")
    assert all(k not in answer for k in ("opening_quantity", "closing_quantity", "quantity_change", "East", "West"))
    changes = json.loads(answer)["changes"]
    assert changes["opposing_instruments"] == 1
    assert {(p["opening_side"], p["closing_side"]) for p in changes["positions"]} == {
        ("flat", "long"), ("long", "long"), ("long", "short")
    }
    for snapshot in (first, last):
        for position in snapshot["positions"]:
            if position["source_id"] == snapshot["accounts"][1]["source_id"]:
                position["asset_type"] = "etf"
    assert explain_changes(first, last)["opposing_instruments"] == 0


@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize("topic", ["portfolio_opposing", "portfolio_units"])
def test_unit_research_is_separate_private_and_revocable(tmp_path, monkeypatch, revoke, topic):
    from src.kernel.contracts import LLMResponse, ToolCallRequest
    from src.providers import chat
    from src.scheduling import inbox, inbox_worker
    from src.tools.financial_rigor_tool import FinancialRigorTool
    from src.tools.scheduled_research_tool import ScheduledResearchTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    for name in ("East", "West"):
        settings.connection_store.ensure(name, "longbridge-live-sdk-readonly", name)
    settings.save({"sources": [{"connection_id": n, "label": n} for n in ("East", "West")]})
    lots = iter([5, 1, 10, -4, 11, -5])
    monkeypatch.setattr(PortfolioService, "_read_longbridge_isolated", lambda self, connection_id: {
        "grant_digest": connection_id.binding_key,
        "account": {"balances": [{"net_assets": 2000, "currency": "HKD"}]},
        "positions": {"positions": [
            {"symbol": "700.HK", "quantity": next(lots), "market": "HK", "currency": "HKD"}
        ]},
        "quotes": {"quotes": [{"symbol": "700.HK", "last": 100}]},
    })
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00")
    ))
    service = PortfolioService(settings_store=settings)
    spec = dict(source="local", topic=topic, symbol="00700.HK",
                threshold=1, kind="agent", objective="Examine divergence")
    for override in (dict(source="external"), dict(kind="research"), dict(threshold=0), dict(include_weight_effects=True)):
        with pytest.raises(ValueError):
            inbox.Rule(**(spec | override))
    inbox.subscribe(inbox.Rule(**(spec | dict(topic="portfolio_weight_pp"))))
    service.refresh()
    service.refresh()
    assert not inbox.snapshot()["items"]
    rule = inbox.subscribe(inbox.Rule(**spec))
    last = service.refresh()
    service._publish_weight_changes(last)
    item, = inbox.snapshot()["items"]
    assert item["rule"] == rule and item["state"] == "review"
    assert "weight_change" not in item and "weight_effects" not in item
    assert item["event"]["value"] == 1 and item["event"]["topic"] == topic
    assert "East" not in str(item) and "West" not in str(item)
    assert "0700.HK" not in ScheduledResearchTool().execute(action="inbox")

    prompts, calls = [], []
    execute = FinancialRigorTool.execute

    def record(self, **kwargs):
        calls.append(kwargs)
        return execute(self, **kwargs)

    class Offline:
        model_name = "scripted"

        def stream_chat(self, messages, **kwargs):
            prompts.append(str(messages))
            if len(prompts) == 1:
                if revoke:
                    settings.save({"sources": []})
                return LLMResponse(tool_calls=[ToolCallRequest(
                    id="illustration", name="financial_rigor", arguments={"command": "calc", "expr": "2-2"}
                )])
            return LLMResponse(content="Only opposing moves are known. Equal changes could cancel out.")

        chat = stream_chat

        def close(self):
            pass

    monkeypatch.setattr(FinancialRigorTool, "execute", record)
    monkeypatch.setattr(chat, "ChatLLM", lambda **kwargs: Offline())
    inbox.change(item["id"], "approve")
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET state='running' WHERE state='queued'")
        row = db.execute("SELECT * FROM tickets").fetchone()
    inbox_worker._complete(row)
    assert "The value 1 is a flag" in prompts[0] and "0700.HK" in prompts[0]
    assert all(k not in prompts[0] for k in ("East", "West", "weight_effects", "opening_quantity"))
    if topic == "portfolio_units":
        assert "No direction" in prompts[0] and "decreased in another" not in prompts[0]
    if revoke:
        assert not calls and len(prompts) == 1
        assert inbox.snapshot()["items"][0]["state"] == "cancelled"
        return
    assert len(calls) == 1 and len(prompts) == 2
    evidence, = inbox.investigation_note(item["id"])["evidence"]
    assert "weight_change" not in evidence and "key" not in evidence["trigger"]
    assert inbox.receipt_checks(evidence)["snapshots"] == "matches"
    # True equals 1 in Python but is not the filed numeric observation.
    replaced = {**evidence, "trigger": {**evidence["trigger"], "value": True}}
    assert inbox.receipt_checks(replaced) == {
        "receipt": "matches", "details": "changed", "changed_fields": ["trigger"], "snapshots": "changed",
    }
    from src.projects import shared
    from src.projects.scheduled import file_briefing, review_checks
    from src.scheduled_research.models import ScheduledResearchJob

    store = shared.get_store()
    pid = store.create_project("Portfolio", "Investigate").project_id
    note, _ = store.save_note(project_id=pid, source="user", **inbox.investigation_note(item["id"]))
    job = ScheduledResearchJob(id="review", prompt="Review", schedule="60000", project_id=pid)
    review = file_briefing(job, "first", "Review", 1_765_000_000_000)
    link, = review.review_links
    assert link == dict(kind="investigation", edge_id=note.note_id, project_revision=note.filed_reference,
                        filing_status="matches", available_at_filing=True)
    assert all(value not in str(link) for value in (item["id"], "0700.HK", "East", "West"))
    assert review_checks(store, review)[note.note_id]["status"] == "matches"
    child = inbox.steer(item["id"], inbox.Direction(message="Check again"))
    inbox.change(rule, "pause")
    assert inbox.receipt_checks(evidence)["snapshots"] == "unavailable"
    assert review_checks(store, review)[note.note_id]["status"] == "unavailable"
    assert store.verify_revision(review)
    paused = file_briefing(job, "paused", "No data", 1_765_000_010_000)
    assert paused.review_links[0]["filing_status"] == "unavailable"
    assert review_checks(store, paused)[note.note_id]["status"] == "no_baseline"
    shared.reset()
    with inbox._db() as db:
        assert db.execute("SELECT state FROM tickets WHERE id=?", (child,)).fetchone()[0] == "cancelled"


@pytest.mark.parametrize("incomplete", [False, True, "legacy"])
def test_restored_login_starts_new_curve_even_after_partial_refresh(clock_shift, incomplete):
    service, capture = clock_shift
    first = capture(8)
    switched = capture(9, "U456")
    if incomplete:
        # Another source failed while the gateway reported the changed login.
        import json

        switched["complete"] = False
        if incomplete == "legacy":
            switched["accounts"].append({"source_id": "legacy", "broker": "alpaca", "status": "ok"})
        switched["accounts"].append({"source_id": "offline", "status": "error"})
        with service.store._connect() as db:
            db.execute("UPDATE portfolio_snapshots SET payload=?,complete=0 WHERE id=?",
                       (json.dumps(switched), switched["snapshot_id"]))
    current = capture(10, qty=2)
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    assert service.changes(current["snapshot_id"], first["snapshot_id"])["status"] == "unavailable"
    assert service.changes()["status"] == "unavailable"
    assert not list(service._weight_observations(current, {"AAPL.US": True}))
    assert [p["at"] for p in service.accounts()["accounts"][0]["history"]] == [current["created_at"]]
    assert [p["id"] for p in service.history()] == [current["snapshot_id"]]


def test_login_failure_leaves_dated_gap_on_recovery(clock_shift):
    service, capture = clock_shift
    first = capture(8)
    failure = capture(9, None)
    assert all(p["nav"] is None for p in service.accounts()["accounts"][0]["history"])
    last = capture(10)
    history = service.accounts()["accounts"][0]["history"]
    assert [p["at"] for p in history] == [r["created_at"] for r in (first, failure, last)]
    assert [p["nav"] for p in history] == [1000, None, 1000]


def test_pending_paper_capture_is_a_gap_until_settled(tmp_path, monkeypatch):
    from datetime import UTC, date, datetime
    import json

    from src.paper.ledger import Ledger
    from src.paper.settle import _capture_nav, _write_nav
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Private", "USD", 1000, datetime(2026, 12, 4, tzinfo=UTC), request_id="p", automatic=False)
        account = ledger.account(aid)
        with ledger.transaction():
            for day in (7, 8):
                assert _capture_nav(ledger, account, date(2026, 12, day), datetime(2026, 12, day, 21, tzinfo=UTC))
            assert _write_nav(ledger, account, {}, datetime(2026, 12, 8, 20, tzinfo=UTC))
        before = ledger.connection.total_changes
        row = account_overview(None)["accounts"][0]
        assert row["as_of"] == "2026-12-08" and row["status"] == "pending"
        assert row["nav"] is row["cash"] is row["risk"] is row["cash_breakdown"] is None
        assert [p["nav"] for p in row["history"]] == [1000, None]
        tool = json.loads(PortfolioSummaryTool().execute(account_overview=True))["accounts"][0]
        assert tool["history"] == row["history"] and "paper_id" not in tool
        assert ledger.connection.total_changes == before
        with ledger.transaction():
            assert _write_nav(ledger, account, {}, datetime(2026, 12, 9, 20, tzinfo=UTC))
        confirmed = account_overview(None)["accounts"][0]
        assert confirmed["status"] == "ok"
        assert [p["nav"] for p in confirmed["history"]] == [1000, 1000]


@pytest.mark.parametrize("column, value", [
    ("nav_base", "NaN"), ("nav_base", "1e999"), ("market_value_base", "bad"),
    ("cash_base", "Infinity"), ("cash_base", "99.99"),
    ("fx", '{"dividend_receivable_base":5,"dividend_receivable_base":0}'),
])
def test_unusable_paper_close_preserves_other_accounts(tmp_path, monkeypatch, column, value):
    from datetime import UTC, datetime
    from src.paper.ledger import Ledger

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        for name in ("healthy", "broken"):
            aid = ledger.create(name, "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id=name)
            with ledger.transaction() as db:
                db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                              VALUES(?, '2026-12-07','100','100','0','{}',0,0)""", (aid,))
                if name == "broken":
                    db.execute(f"UPDATE nav SET {column}=? WHERE account_id=?", (value, aid))
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        result = client.get("/api/portfolio/accounts").json()
    assert result["paper_status"] == "ok"
    rows = {row["label"]: row for row in result["accounts"]}
    assert rows["healthy"]["nav"] == 100
    assert rows["broken"]["status"] == "error"
    assert rows["broken"]["history"][0]["nav"] is None
    assert rows["broken"]["nav"] is rows["broken"]["cash"] is None


def test_shadow_pending_transfer_keeps_precision_and_one_point_per_date(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from src.paper.ledger import Ledger
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Shadow", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="shadow")
        with ledger.transaction() as db:
            db.execute("""INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source)
                          VALUES(?, 'private','v','2026-12-01','2026-12-01','v')""", (aid,))
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?, '2026-12-07','100','100','0','{}',0,1)""", (aid,))
            for day in ("2026-12-07", "2026-12-08"):
                db.execute("INSERT INTO nav_pending VALUES(?,?,?,'1234567','[]')", (aid, day, day + "T22:00:00Z"))
                db.execute("INSERT INTO shadow_flows VALUES(?,?,?,1)", (aid, day, "345.9965167432031"))
        row = account_overview(None)["accounts"][0]
        assert row["history"] == [{"at": day, "nav": None, "flow": 345.9965167432031}
                                  for day in ("2026-12-07", "2026-12-08")]
        assert row["as_of"] == "2026-12-08" and "1234567" not in str(row)


def test_partial_switch_revokes_old_events_and_starts_new_research_window(clock_shift):
    import json
    from src.portfolio.store import archived_weight_status

    service, capture = clock_shift
    rule = {"AAPL.US": True}
    capture(8)
    original = capture(9, qty=2)
    old, effects = next(service._weight_observations(original, rule))
    assert service.weight_observation_matches(old, effects)
    switched = capture(10, "U456")
    switched["complete"] = False
    switched["accounts"].append({"source_id": "offline", "status": "error"})
    with service.store._connect() as db:
        db.execute("UPDATE portfolio_snapshots SET payload=?,complete=0 WHERE id=?",
                   (json.dumps(switched), switched["snapshot_id"]))
    restored = capture(11, qty=3)
    assert not list(service._weight_observations(restored, rule))
    assert not service.weight_observation_matches(old, effects)
    assert archived_weight_status(original["snapshot_id"], old.key.split(":")[-1]) == "matches"
    recent = capture(12, qty=4)
    event, parts = next(service._weight_observations(recent, rule))
    assert service.weight_observation_matches(event, parts)
    assert service.changes()["from_id"] == restored["snapshot_id"]


def test_recovered_login_keeps_research_after_transient_outage(clock_shift):
    service, capture = clock_shift
    capture(8)
    end = capture(9, qty=2)
    event, effects = next(service._weight_observations(end, {"AAPL.US": True}))
    capture(10, None)
    assert not service.weight_observation_matches(event, effects)
    capture(11, qty=3)
    assert service.weight_observation_matches(event, effects)


def test_units_rule_detects_flat_weight_but_ignores_price_only(tmp_path, monkeypatch):
    from src.scheduling import inbox

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("East", "longbridge-live-sdk-readonly", "Private")
    settings.save({"sources": [{"connection_id": "East", "label": "Private"}]})
    quantities = iter([5, 5, 10, 10])
    marks = iter([90, 100, 50, 50])
    monkeypatch.setattr(PortfolioService, "_read_longbridge_isolated", lambda self, connection_id: {
        "grant_digest": connection_id.binding_key,
        "account": {"balances": [{"net_assets": 2000, "currency": "HKD"}]},
        "positions": {"positions": [
            {"symbol": "700.HK", "quantity": next(quantities), "market": "HK", "currency": "HKD"}
        ]},
        "quotes": {"quotes": [{"symbol": "700.HK", "last": next(marks)}]},
    })
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00")
    ))
    service = PortfolioService(settings_store=settings)
    for topic in ("portfolio_units", "portfolio_opposing"):
        inbox.subscribe(inbox.Rule(source="local", topic=topic, symbol="0700.HK",
                                   threshold=1, kind="agent", objective="Check corporate actions"))
    service.refresh()
    service.refresh()
    assert not inbox.snapshot()["items"]
    end = service.refresh()
    assert not list(service._weight_observations(end, {"0700.HK": True}))
    service._publish_weight_changes(end)
    service.refresh()
    item, = inbox.snapshot()["items"]
    assert item["event"]["topic"] == "portfolio_units" and item["state"] == "review"
    assert "quantity" not in str(item) and "East" not in str(item)
    with pytest.raises(ValueError, match="reserved_source"):
        inbox.ingest(inbox.Event(**item["event"]))


def test_unit_subscription_requires_complete_unambiguous_observations(observed, monkeypatch):
    from copy import deepcopy

    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)

    def events(snapshot):
        return list(service._weight_observations(snapshot, {}, units={"0700.HK"}))

    assert not events(end)  # Injected reads cannot trigger local investigations.
    for snapshot in (start, end):
        snapshot["accounts"][0]["read_origin"] = "connector"
    assert len(events(end)) == 1
    assert not events({**end, "complete": False})
    assert not events({**end, "positions": []})
    assert not events({**end, "fx": {**end["fx"], "stale": True}})
    for asset in ("etf", "unknown", "fund"):
        changed = deepcopy(end)
        changed["positions"][0]["asset_type"] = asset
        assert not events(changed)
    exited = deepcopy(end)
    exited["positions"].clear()
    exited["accounts"][0].update(position_count=0, priced_position_count=0, priced_value_usd=0)
    (signal, effects), = events(exited)
    assert signal.topic == "portfolio_units" and signal.value == 1 and effects is None


def test_duplicate_shadow_quantity_cannot_reconcile_by_last_value():
    from datetime import UTC, datetime
    from src.paper.ledger import Ledger, applied_flows

    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        aid = ledger.create("Shadow", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="moves")
        day = "2026-12-07"
        db.execute("INSERT INTO shadow_flows VALUES(?,?, '25',1)", (aid, day))
        db.execute("INSERT INTO shadow_assets VALUES(?,?, '5',?)",
                   (aid, day, '{"AAPL.US":{"qty":1,"qty":2,"mark":"10"}}'))
        assert applied_flows(db, aid) == {day: None}
        db.execute("UPDATE shadow_assets SET moves=?", ('{"AAPL.US":{"qty":2,"mark":"10"}}',))
        assert applied_flows(db, aid) == {day: "25"}


def test_applied_shadow_flow_before_capture_is_a_gap_on_every_read(tmp_path, monkeypatch, capsys):
    import json
    from datetime import UTC, datetime
    from cli.commands.parser import build_parser
    from cli.commands.portfolio import _dispatch_portfolio
    from src.paper.ledger import Ledger

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Forward", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="forward")
        with ledger.transaction() as db:
            db.execute("""INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source)
                          VALUES(?, 'private','v','2026-12-01','2026-12-01','v')""", (aid,))
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?, '2026-12-07','100','100','0','{}',0,0)""", (aid,))
            db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08','-40',1)", (aid,))
            db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-09','9900',0)", (aid,))
    before = path.read_bytes()
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    response = TestClient(app).get("/api/portfolio/accounts")
    assert response.is_success
    agent = json.loads(PortfolioSummaryTool().execute(account_overview=True))
    assert "paper_id" not in agent["accounts"][0]
    capsys.readouterr()
    assert _dispatch_portfolio(build_parser().parse_args(["portfolio", "accounts"])) == 0
    cli = json.loads(capsys.readouterr().out)
    for payload in (response.json(), cli, agent):
        row, = payload["accounts"]
        assert row["status"] == "pending" and row["as_of"] == "2026-12-08"
        assert row["history"] == [{"at": "2026-12-07", "nav": 100}, {"at": "2026-12-08", "nav": None, "flow": -40}]
        assert row["nav"] is row["cash"] is row["risk"] is row["exposure"] is None
    assert path.read_bytes() == before


def test_frozen_receivable_survives_foreign_position_exit(tmp_path, monkeypatch, capsys):
    import json
    from datetime import UTC, datetime
    from cli.commands.parser import build_parser
    from cli.commands.portfolio import _dispatch_portfolio
    from src.paper import fx
    from src.paper.ledger import Ledger
    from src.paper.service import read
    from src.paper.settle import _capture_nav, _write_nav

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    mark = datetime(2026, 1, 7, 12, tzinfo=UTC)
    with Ledger.open(path) as ledger:
        aid = ledger.create("Unpaid", "USD", 100, datetime(2026, 1, 1, tzinfo=UTC), request_id="unpaid")
        account = ledger.account(aid)
        with ledger.transaction() as db:
            for symbol, market, currency, amount in [("700.HK", "hk", "HKD", "78"), ("MSFT.US", "us", "USD", "3")]:
                db.execute("INSERT INTO symbols VALUES(?,?,?,NULL,0)", (symbol, market, currency))
                db.execute("INSERT INTO dividend_receivables VALUES(?,?,?,?,?,?,NULL)",
                           (aid, symbol, market, currency, "2026-01-02", amount))
        requests = []
        monkeypatch.setattr(fx, "load_rates", lambda _, currencies, *args: requests.append(currencies))
        fx.refresh(ledger, account, mark, None)
        assert requests == [{"HKD", "USD"}]
        with ledger.transaction() as db:
            db.execute("INSERT INTO fx_rates VALUES('HKD','2026-01-05','7.8')")
            assert _capture_nav(ledger, account, mark.date(), mark)
            _write_nav(ledger, account, {}, datetime(2026, 1, 8, tzinfo=UTC))
            # Current balances and later quotes cannot change the frozen close.
            db.execute("DELETE FROM dividend_receivables WHERE account_id=?", (aid,))
            db.execute("INSERT INTO fx_rates VALUES('HKD','2026-01-06','8')")
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    client = TestClient(app)
    api = client.get("/api/portfolio/accounts").json()
    agent = json.loads(PortfolioSummaryTool().execute(account_overview=True))
    capsys.readouterr()
    assert _dispatch_portfolio(build_parser().parse_args(["portfolio", "accounts"])) == 0
    cli = json.loads(capsys.readouterr().out)
    for payload in (api, cli, agent):
        row, = payload["accounts"]
        assert row["cash"] == 100 and row["invested"] == row["risk"]["gross"] == 0
        assert row["nav"] == 113
        unpaid = row["dividend_receivable"]
        assert unpaid == row["history"][-1]["dividend_receivable"]
        assert unpaid["total"] == 13 and unpaid["rate_date"] == "2026-01-05"
        assert unpaid["legs"][0]["currency"] == "HKD" and unpaid["legs"][0]["amount"] == 78
        assert unpaid["legs"][0]["value"] == pytest.approx(10)
        assert unpaid["legs"][1]["currency"] == "USD" and unpaid["legs"][1]["value"] == 3
    assert read("show", aid)["nav"][-1]["dividend_receivable"] == unpaid
    from src.paper.ledger import closing_balance
    with Ledger.open(path) as ledger:
        close = dict(ledger.connection.execute("SELECT * FROM nav WHERE account_id=?", (aid,)).fetchone())
        for key, value in (("day", "2026-01-06"), ("day", "2025-11-01"), ("day", None),
                           ("rates", {"USD": 1, "HKD": 0}), ("rates", {"HKD": 1 / 7.8}),
                           ("dividend_receivables", {"USD": 23, "HKD": -78})):
            invalid = {**json.loads(close["fx"]), key: value}
            with pytest.raises(ValueError):
                closing_balance({**close, "fx": json.dumps(invalid)}, base="USD")
    with Ledger.open(path) as ledger:
        with ledger.transaction() as db:
            db.execute("""UPDATE nav SET fx=json_set(fx,'$.dividend_receivables.HKD','156') WHERE account_id=?""", (aid,))
    row, = client.get("/api/portfolio/accounts").json()["accounts"]
    assert row["status"] == "error" and row["nav"] is None and "dividend_receivable" not in row
    assert read("show", aid)["nav"][-1]["gap"] == "invalid"


def test_conflicting_position_login_retires_prior_research_even_after_recovery(clock_shift, monkeypatch):
    service, capture = clock_shift
    rule = {"AAPL.US": True}
    capture(8)
    end = capture(9, qty=2)
    event, effects = next(service._weight_observations(end, rule))
    with monkeypatch.context() as patch:
        patch.setattr(service, "_get_positions", lambda *a, **kw: {"account": "U456", "positions": []})
        failed = capture(10)
    assert not failed["complete"] and failed["accounts"][0]["error_code"] == "AccountIdentityConflict"
    assert "U456" not in str(failed)
    offline = capture(11, None)
    assert offline["accounts"][0]["last_success_at"] is None
    recovered = capture(12, qty=3)
    assert not service.weight_observation_matches(event, effects)
    assert not list(service._weight_observations(recovered, rule))
    assert [r["id"] for r in service.history()] == [recovered["snapshot_id"]]
    assert service.snapshot_by_id(end["snapshot_id"]) is None
    recent = capture(13, qty=4)
    assert service.changes()["from_id"] == recovered["snapshot_id"]
    assert list(service._weight_observations(recent, rule))


@pytest.mark.parametrize("login", ["U123", "U456"])
@pytest.mark.parametrize("stage", ["positions", "valuation"])
def test_summary_login_survives_a_later_failure(clock_shift, monkeypatch, login, stage):
    service, capture = clock_shift
    rule = {"AAPL.US": True}
    first = capture(8)
    end = capture(9, qty=2)
    event, effects = next(service._weight_observations(end, rule))

    def offline(*args, **kwargs):
        raise ConnectionError("offline")

    with monkeypatch.context() as patch:
        if stage == "positions":
            patch.setattr(service, "_get_positions", offline)
        else:
            patch.setattr("src.portfolio.service.account_total_usd", offline)
        failed = capture(10, login)
    switched = login != "U123"
    row, = failed["accounts"]
    assert not failed["complete"] and row["total_usd"] is None and not failed["positions"]
    assert login not in str(failed)
    assert row["last_success_at"] == (None if switched else end["created_at"])
    assert not service.weight_observation_matches(event, effects)
    assert all(p["nav"] is None for p in service.accounts()["accounts"][0]["history"])
    outage = capture(11, None)
    assert outage["accounts"][0]["last_success_at"] == (None if switched else end["created_at"])
    recovered = capture(12, qty=3)
    assert service.weight_observation_matches(event, effects) is not switched
    assert bool(service.snapshot_by_id(end["snapshot_id"])) is not switched
    expected = [recovered] if switched else [first, end, recovered]
    assert [r["id"] for r in service.history()] == [s["snapshot_id"] for s in expected]
    assert [r[0] for r in service.report_history()] == [s["snapshot_id"] for s in reversed(expected)]
    assert bool(list(service._weight_observations(recovered, rule))) is not switched


def test_switched_summary_revokes_all_snapshot_read_paths(clock_shift, monkeypatch, tmp_path, capsys):
    import json

    from cli.commands.portfolio import cmd_portfolio_show
    from src.api import report_routes

    service, capture = clock_shift
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    report_routes.register(app, portfolio_routes.require_auth, lambda: tmp_path)
    client = TestClient(app)

    def check(sid, visible):
        code = 200 if visible else 404
        for suffix in ("accounts", "analysis-context", "export.csv"):
            response = client.get(f"/api/portfolio/{suffix}", params={"snapshot_id": sid})
            assert response.status_code == code, response.text
            if suffix == "accounts" and visible:
                assert response.json()["accounts"][0]["nav"] == 1000
            else:
                assert ("AAPL" in response.text) is visible
        for part in ("analysis", "positions"):
            response = client.get(f"/api/reports/portfolio/{sid}/export", params={"version": sid, "part": part})
            assert response.status_code == code, response.text
            assert ("AAPL" in response.text) is visible
        result = json.loads(PortfolioSummaryTool().execute(snapshot_id=sid))
        assert (result.get("error_code") != "snapshot_not_found") is visible
        assert ("AAPL" in str(result)) is visible
        assert (cmd_portfolio_show(snapshot_id=sid) == 0) is visible
        assert ("AAPL" in capsys.readouterr().out) is visible

    first = capture(8)["snapshot_id"]
    check(first, True)

    def offline(*args, **kwargs):
        raise ConnectionError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_get_positions", offline)
        failed = capture(9, "U456")
    assert not failed["complete"]
    check(first, False)
    recovered = capture(10)["snapshot_id"]
    check(first, False)
    check(recovered, True)


def test_change_reporting_unit_across_surfaces(observed, monkeypatch):
    import json

    from cli.commands import portfolio
    from cli.commands.parser import build_parser

    service, _, _ = observed
    report = service.changes(currency="HKD")
    assert report["reporting_currency"] == "HKD"
    assert report["opening_rate_per_usd"] == 8 and report["closing_rate_per_usd"] == 7.5
    assert report["price"] == 100 and report["fx"] == 0 and report["inventory"] == 180
    assert report["change"] == pytest.approx(300)
    assert report["residual"] == pytest.approx(20)
    assert report["positions"][0]["change"] == 280
    assert report["accounts"][0]["opening"] == 800
    assert report["accounts"][0]["closing"] == pytest.approx(1100)
    assert "change_usd" not in str(report)
    assert service.changes(currency="CNY")["fx"] == pytest.approx(52.5)
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    client = TestClient(app)
    assert client.get("/api/portfolio/changes?currency=HKD").json() == report
    assert client.get("/api/portfolio/changes?currency=XXX").status_code == 422
    monkeypatch.setattr(portfolio, "_portfolio_service", lambda: service)
    printed = []
    monkeypatch.setattr(portfolio.common.console, "print_json", lambda data: printed.append(data))
    args = build_parser().parse_args(["portfolio", "changes", "--currency", "hkd"])
    assert portfolio._dispatch_portfolio(args) == 0 and printed == [report]
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    tool = PortfolioSummaryTool()
    answer = json.loads(tool.execute(compare_from="previous", change_currency="HKD"))["changes"]
    assert answer["change"] == report["change"] and answer["reporting_currency"] == "HKD"
    assert not {"opening", "closing"}.intersection(answer["accounts"][0])
    assert "opening_quantity" not in answer["positions"][0]
    assert json.loads(tool.execute(change_currency="HKD"))["status"] == "error"


@pytest.mark.parametrize("bad", [0, -1, "NaN", None])
def test_change_requires_both_currency_rates(observed, bad):
    from src.portfolio.changes import explain_changes

    _, before, after = observed
    after["fx"]["rates"]["INR"] = 85
    if bad is not None:
        before["fx"]["rates"]["INR"] = bad
    assert explain_changes(before, after, currency="INR") == {"status": "unavailable", "reason": "missing_fx"}


def test_classification_conflict_never_invents_opposite_moves(observed, monkeypatch):
    from src.portfolio.changes import explain_changes

    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        account = snapshot["accounts"][0]
        account["read_origin"] = "connector"
        snapshot["accounts"].append({**account, "source_id": "second"})
        snapshot["positions"].append({**snapshot["positions"][0], "source_id": "second", "symbol": "HK.00700"})
        snapshot["totals"]["usd"] *= 2
        snapshot["valuation"]["cash_usd"] *= 2
    # Both accounts added two units. A relabelled lot is not a stock exit.
    end["positions"][1]["asset_type"] = "etf"
    report = explain_changes(start, end)
    assert report["status"] == "ok"
    assert report["change_usd"] == pytest.approx(2 * (1100 / 7.5 - 100))
    assert report["opposing_instruments"] == 0
    assert not any(row.get("opposing_change") for row in report["positions"])
    assert report["classification_conflicts"] == ["0700.HK"]
    assert report["accounts"][1]["unmatched_listings"] == ["0700.HK"]
    assert report["accounts"][1]["inventory_usd"] == 0
    assert report["accounts"][1]["residual_usd"] == pytest.approx(report["accounts"][1]["change_usd"])
    assert [row["account"] for row in report["positions"]] == ["account_1"]
    watched = {"0700.HK": True}
    assert not list(service._weight_observations(end, watched, watched, watched))
    end["positions"][1]["asset_type"] = "stock"
    assert {event.topic for event, _ in service._weight_observations(end, watched, watched, watched)} == {
        "portfolio_weight_pp", "portfolio_units",
    }


@pytest.mark.parametrize("share", [True, False])
def test_classification_conflict_is_local_to_the_listing(observed, monkeypatch, share):
    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        account = snapshot["accounts"][0]
        account["read_origin"] = "connector"
        snapshot["accounts"].append({**account, "source_id": "other"})
        snapshot["positions"].append({**snapshot["positions"][0], "source_id": "other", "symbol": "00005.HK"})
        snapshot["totals"]["usd"] *= 2
        snapshot["valuation"]["cash_usd"] *= 2
    end["positions"][0].update(asset_type="etf", symbol="HK.00700")
    watched = {"0700.HK": share, "0005.HK": share}
    events = list(service._weight_observations(end, watched))
    assert [event.symbol for event, _ in events] == ["0005.HK"]
    assert (events[0][1] is not None) == share


def test_classification_conflict_blocks_only_ambiguous_research_on_refresh(tmp_path, monkeypatch):
    import json

    from src.scheduling import inbox
    from src.trading import service as trading

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("example", "ibkr-live-local-readonly", "Private")
    settings.save({"sources": [{"connection_id": "example", "label": "Private"}]})
    monkeypatch.setattr(trading, "get_account", lambda *args, **kw: {
        "account": "U123", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}],
    })
    observations = iter([("STK", 1), ("ETF", 2), ("ETF", 3)])

    def positions(*args, **kw):
        kind, qty = next(observations)
        return {"account": "U123", "positions": [
            {"symbol": name, "sec_type": asset, "exchange": "SMART", "currency": "USD", "position": qty}
            for name, asset in (("AAPL", kind), ("MSFT", "STK"))
        ]}

    monkeypatch.setattr(trading, "get_positions", positions)
    monkeypatch.setattr(trading, "get_quote", lambda *args, **kw: {"quote": {"last": 100}})
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(
        lambda: (Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00")
    ))
    for symbol in ("AAPL.US", "MSFT.US"):
        for topic in ("portfolio_weight_pp", "portfolio_units"):
            inbox.subscribe(inbox.Rule(source="local", topic=topic, symbol=symbol,
                                       kind="agent", objective="Review filings", threshold=1))
    service = PortfolioService(settings_store=settings)
    assert service.refresh()["complete"] and service.refresh()["complete"]
    with inbox._db() as db:
        events = [inbox.Event.model_validate_json(row[0]) for row in db.execute("SELECT body FROM signals")]
    assert sorted((event.symbol, event.topic) for event in events) == [
        ("MSFT.US", "portfolio_units"), ("MSFT.US", "portfolio_weight_pp"),
    ]
    assert all(service.weight_observation_matches(e, None) for e in events)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    report = TestClient(app).get("/api/portfolio/changes?currency=HKD").json()
    assert report["classification_conflicts"] == report["accounts"][0]["unmatched_listings"] == ["AAPL.US"]
    assert report["change"] == 0 and report["inventory"] == 800 and report["residual"] == -800
    answer = json.loads(PortfolioSummaryTool().execute(compare_from="previous", change_currency="HKD"))["changes"]
    assert answer["classification_conflicts"] == ["AAPL.US"]
    assert [row["instrument"] for row in answer["positions"]] == ["MSFT.US"]
    assert "Private" not in str(answer) and "U123" not in str(answer)
    assert service.refresh()["complete"]
    assert "classification_conflicts" not in service.changes()
    with inbox._db() as db:
        assert db.execute("SELECT count(*) FROM signals WHERE json_extract(body,'$.symbol')='AAPL.US'").fetchone()[0] == 2


def test_reserved_fx_conflict_stops_performance_across_surfaces(tmp_path, monkeypatch, capsys):
    import json
    from datetime import UTC, datetime
    from cli.commands.parser import build_parser
    from cli.commands.portfolio import _dispatch_portfolio
    from src.paper.ledger import Ledger, encode
    from src.paper.service import read

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Private", "USD", 100, datetime(2026, 1, 1, tzinfo=UTC), request_id="fx")
        with ledger.transaction() as db:
            for day, reserved in [(7, 20), (8, 79)]:
                data = dict(cash={"USD": "90", "HKD": "78"}, reserved_fx={"HKD": reserved},
                            rates={"USD": "1", "HKD": Decimal(1) / Decimal("7.8")}, day="2026-01-05")
                db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                              VALUES(?,?,'100','100','0',?,0,0)""", (aid, f"2026-01-{day:02d}", encode(data)))
    before = path.read_bytes()
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        api = client.get("/api/portfolio/accounts").json()
    agent = json.loads(PortfolioSummaryTool().execute(account_overview=True))
    capsys.readouterr()
    assert _dispatch_portfolio(build_parser().parse_args(["portfolio", "accounts"])) == 0
    cli = json.loads(capsys.readouterr().out)
    for payload in (api, cli, agent):
        row, = payload["accounts"]
        opening, invalid = row["history"]
        assert opening["nav"] == opening["cash"] == 100
        assert opening["cash_by_currency"] == {"USD": 90, "HKD": 78}
        assert invalid == {"at": "2026-01-08", "invalid": True, "nav": None}
        assert row["status"] == "error"
        assert row["cash_breakdown"] is row["cash"] is row["nav"] is row["risk"] is None
    report = read("show", aid)["report"]
    assert report["total_return"] is None and report["gap"] == {"date": "2026-01-08", "reason": "invalid"}
    assert path.read_bytes() == before


@pytest.mark.parametrize("method", ["_get_account", "_get_positions"])
@pytest.mark.parametrize("flags", [
    {"partial": True}, {"complete": False}, {"truncated": True}, {"has_more": True},
    {"hasMore": True}, {"next_cursor": "private"}, {"nextCursor": "private"},
    {"next": "private"}, {"error": "private"}, {"errors": ["private"]},
    {"error_code": "private"}, {"success": False},
])
def test_unfinished_read_cannot_verify_a_refresh(clock_shift, monkeypatch, method, flags):
    from src.trading.evidence import capability_evidence

    service, capture = clock_shift
    assert capture(8)["complete"]
    read = getattr(service, method)
    monkeypatch.setattr(service, method, lambda *a, **kw: {**read(*a, **kw), "status": "ok", **flags})
    failed = capture(9)
    assert not failed["complete"] and not failed["positions"]
    reads = capability_evidence("ibkr-live-local-readonly")[0]["portfolio_reads"]
    assert reads[0]["result"] == "refresh_failed"
    assert "private" not in str(failed["accounts"]) + str(reads)


@pytest.mark.parametrize("flags", [
    {"partial": True}, {"status": "error"}, {"error": "private"},
    {"symbol": "MSFT"}, {"currency": "EUR"},
])
def test_invalid_tws_quote_stays_unpriced(clock_shift, monkeypatch, flags):
    from src.trading.evidence import capability_evidence

    service, capture = clock_shift
    monkeypatch.setattr(service, "_get_quote", lambda *a, **kw: {"quote": {"last": 100}, **flags})
    row = capture(8)["positions"][0]
    assert row["market_price"] is None and row["price_error"]
    assert "private" not in row["price_error"]
    read, = capability_evidence("ibkr-live-local-readonly")[0]["portfolio_reads"]
    assert read["result"] == "read"


@pytest.fixture
def margin_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    sources = []
    for broker in ("mt5", "etoro", "longbridge"):
        key = "private-" + broker
        settings.connection_store.ensure(key, broker + "-live-sdk-readonly", key)
        sources.append({"connection_id": key, "label": key})
    settings.save({"sources": sources})
    mt = dict(profile="live-readonly", is_demo=False, account_scope="a" * 64)
    et = dict(profile="live-readonly", environment="live")
    ticket = dict(CID=123, positionID=5, instrumentID=17, symbol="AAA", isBuy=False, units=2)
    aggregate = dict(cid=123, accountCurrency="USD", accountTotals={"accountTotalValue": 100},
                     mirrors=[], instrumentAggregates=[dict(instrumentId=17, netUnits=-2,
                                                           netCurrentExposureAccountCurrency=-60)])
    accounts = {
        "mt5": {**mt, "account": {"currency": "USD", "equity": 100}},
        "etoro": {**et, "account": {"portfolio": {"clientPortfolio": {"positions": [ticket], "mirrors": []}},
                                   "aggregated_portfolio": aggregate}},
        "longbridge": {"balances": [{"net_assets": 100, "currency": "USD"}]},
    }
    positions = {
        "mt5": {**mt, "positions": [
            dict(ticket=n, symbol="AAA", side=side, volume=1, market_value=value)
            for n, (side, value) in enumerate([("buy", 120), ("sell", 90)], 1)
        ]},
        "etoro": {**et, "positions": [{"raw": ticket, "symbol": "AAA"}], "mirrors_empty": True},
        "longbridge": {"positions": [{"symbol": "AAA.US", "market": "US", "currency": "USD", "quantity": 1}]},
    }
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda profile: accounts[profile.split("-")[0]],
        get_positions=lambda profile: positions[profile.split("-")[0]],
        get_quote=lambda *args, **kwargs: {"quote": {"last": 100}},
        fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00"),
    )
    snapshot = service.refresh()
    assert snapshot["complete"], snapshot["accounts"]
    return service, snapshot


def test_contracts_in_combined_risk(margin_accounts, capsys):
    import json
    from types import SimpleNamespace
    from cli.commands.portfolio import _dispatch_portfolio

    service, snapshot = margin_accounts
    risk = service.accounts(snapshot["snapshot_id"])["broker_risk"]
    assert risk["status"] == "ok"
    assert risk["gross"] == pytest.approx(370 / 300)
    assert risk["long"] == pytest.approx(220 / 300)
    assert risk["short"] == .5 and risk["net"] == pytest.approx(70 / 300)
    assert risk["hhi"] == pytest.approx((210**2 + 60**2 + 100**2) / 370**2)
    assert risk["currency_net"] == {"USD": pytest.approx(1/3)}
    assert risk["currency_excludes_contracts"] is True
    mt, stock, et = risk["positions"]
    assert mt["symbol"] == "AAA" and mt["contract_scope"] == "MT5 · account_1"
    assert mt["accounts"] == 1 and mt["gross"] == .7 and mt["net"] == .1
    assert et["symbol"] == "AAA" and et["contract_scope"] == "eToro · 17"
    assert et["gross"] == .2 and et["net"] == -.2
    assert stock["symbol"] == "AAA.US" and "contract_scope" not in stock
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    assert TestClient(app).get("/api/portfolio/accounts").json()["broker_risk"] == risk
    answer = PortfolioSummaryTool().execute(account_overview=True)
    assert json.loads(answer)["broker_risk"] == risk and "private-" not in answer
    capsys.readouterr()
    assert _dispatch_portfolio(SimpleNamespace(portfolio_command="accounts", snapshot_id=snapshot["snapshot_id"])) == 0
    assert json.loads(capsys.readouterr().out)["broker_risk"] == risk


@pytest.mark.parametrize("change", [
    {"contract_exposure_usd": None}, {"contract_exposure_usd": -120}, {"currency": "HKD"},
    {"symbol": ""}, {"asset_type": "stock"}, {"broker": "etoro"}, {"priced": True},
])
def test_inconsistent_margin_ticket_blocks_combined_risk(margin_accounts, change):
    from src.portfolio.accounts import account_overview

    _, snapshot = margin_accounts
    ticket = next(p for p in snapshot["positions"] if p["broker"] == "mt5" and p["quantity"] > 0)
    ticket.update(change)
    assert account_overview(snapshot)["broker_risk"] == {"status": "unavailable"}


@pytest.mark.parametrize("broker", ["etoro", "mt5"])
def test_cross_account_contract_identity(margin_accounts, broker):
    from src.portfolio.accounts import account_overview

    _, snapshot = margin_accounts
    original = next(a for a in snapshot["accounts"] if a["broker"] == broker)
    account = dict(original, source_id="another", observed_account_key="unique")
    snapshot["accounts"].append(account)
    snapshot["totals"]["usd"] += account["total_usd"]
    copies = [dict(row, source_id="another", quantity=-row["quantity"],
                   contract_exposure_usd=-row["contract_exposure_usd"])
              for row in snapshot["positions"] if row["broker"] == broker]
    snapshot["positions"].extend(copies)
    risk = account_overview(snapshot)["broker_risk"]
    assert risk["status"] == "ok"
    if broker == "etoro":
        row, = [p for p in risk["positions"] if p.get("contract_scope") == "eToro · 17"]
        assert row["accounts"] == 2 and row["net"] == 0 and row["gross"] == .3
        copies[0]["symbol"] = "Different"
        assert account_overview(snapshot)["broker_risk"] == {"status": "unavailable"}
    else:
        legs = [p for p in risk["positions"] if p.get("contract_scope", "").startswith("MT5")]
        assert {p["contract_scope"] for p in legs} == {"MT5 · account_1", "MT5 · account_4"}
        assert sorted(p["net"] for p in legs) == [-.075, .075]
        assert all(p["accounts"] == 1 and p["gross"] == .525 for p in legs)


def _refresh_margin_accounts(service):
    """Revalue two margin accounts and a stock using a new set of broker observations."""
    account, positions = service._get_account, service._get_positions

    def balance(profile):
        data = account(profile)
        if profile.startswith("mt5-"):
            data["account"]["equity"] = 107
        elif profile.startswith("etoro-"):
            detail = data["account"]
            detail["portfolio"]["clientPortfolio"]["positions"] = []
            aggregate = detail["aggregated_portfolio"]
            aggregate["accountTotals"]["accountTotalValue"] = 98
            aggregate["instrumentAggregates"] = []
        else:
            data["balances"][0]["net_assets"] = 110
        return data

    def holdings(profile):
        data = positions(profile)
        if profile.startswith("mt5-"):
            data["positions"][1]["market_value"] = 130
        elif profile.startswith("etoro-"):
            data["positions"] = []
        return data

    service._get_account = balance
    service._get_positions = holdings
    service._get_quote = lambda *args, **kwargs: {"quote": {"last": 110}}
    service._fx_fetcher = lambda: (Decimal(8), Decimal(8), "2026-12-02T00:00:00+00:00")
    result = service.refresh()
    assert result["complete"], result["accounts"]
    return result


@pytest.mark.parametrize("currency", ["USD", "CNY"])
def test_margin_change_does_not_turn_exposure_into_profit(margin_accounts, currency, capsys):
    import json
    from types import SimpleNamespace
    from cli.commands.portfolio import _dispatch_portfolio

    service, before = margin_accounts
    after = _refresh_margin_accounts(service)
    start, end = before["snapshot_id"], after["snapshot_id"]
    report = service.changes(end, start, currency=currency)
    assert report["status"] == "ok", report
    assert service.changes(currency=currency) == report
    usd = currency == "USD"
    suffix = "_usd" if usd else ""
    assert report["change"+suffix] == (15 if usd else 420)
    assert report["margin_equity"+suffix] == (5 if usd else 240)
    assert report["price"+suffix] + report["fx"+suffix] == (10 if usd else 180)
    assert report["cash_scope"] == "partial"
    assert report["residual"+suffix] == 0
    assert len(report["positions"]) == 1
    margin = report["accounts"][0]
    assert margin["cash"+suffix] is None and margin["cash_effects"] is None
    assert margin["margin_equity"+suffix] == (7 if usd else 156)
    assert margin["price"+suffix] is None and margin["inventory"+suffix] is None
    mt_row, et_row = sorted(report["contract_changes"], key=lambda r: r["account"])
    assert mt_row["opening_gross" + suffix] == (210 if usd else 1470)
    assert mt_row["closing_gross" + suffix] == (250 if usd else 2000)
    assert mt_row["closing_net" + suffix] == (-10 if usd else -80)
    assert et_row["opening_net" + suffix] == (-60 if usd else -420)
    assert et_row["closing_net" + suffix] == et_row["closing_gross" + suffix] == 0
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    assert TestClient(app).get("/api/portfolio/changes", params={
        "snapshot_id": end, "baseline_id": start, "currency": currency,
    }).json() == report
    answer = PortfolioSummaryTool().execute(snapshot_id=end, compare_from=start, change_currency=currency)
    assert "private-" not in answer
    assert json.loads(answer)["changes"]["contract_changes"] == report["contract_changes"]
    capsys.readouterr()
    assert _dispatch_portfolio(SimpleNamespace(portfolio_command="changes", snapshot_id=end,
                                              baseline_id=start, currency=currency)) == 0
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize("field,value", [
    ("quantity", 0), ("contract_exposure_usd", None), ("contract_exposure_usd", -25),
    ("market_value_usd", 12), ("priced", True), ("broker", "etoro"), ("currency", "HKD"),
])
def test_invalid_margin_marks_never_become_exits(margin_accounts, field, value):
    from src.portfolio.changes import explain_changes

    service, start = margin_accounts
    end = service.refresh()
    mark = next(p for p in end["positions"] if p["broker"] == "mt5" and p["quantity"] > 0)
    mark[field] = value
    assert explain_changes(start, end)["status"] == "unavailable"


def test_contract_only_equity_and_mixed_environment(margin_accounts):
    from src.portfolio.changes import explain_changes

    service, start = margin_accounts
    end = service.refresh()
    for snapshot in (start, end):
        snapshot["accounts"].pop()
        snapshot["positions"] = [p for p in snapshot["positions"] if p["asset_type"] == "contract"]
        snapshot["totals"]["usd"] = 200
        snapshot["valuation"]["priced_usd"] = 0
    report = explain_changes(start, end)
    assert report["status"] == "ok"
    assert report["cash_scope"] == "excluded" and report["cash_usd"] is None
    assert report["margin_equity_usd"] == 0 and not report["positions"]
    assert len(report["contract_changes"]) == 2
    assert report["price_usd"] is None and report["fx_usd"] is None and report["residual_usd"] is None
    for snapshot in (start, end):
        snapshot["accounts"][0]["environment"] = "paper"
    assert explain_changes(start, end)["status"] == "unavailable"


def test_lost_contract_row_does_not_imply_closed_position(margin_accounts):
    from src.portfolio.changes import explain_changes

    service, start = margin_accounts
    end = service.refresh()
    end["positions"] = [p for p in end["positions"] if p["broker"] != "etoro"]
    assert explain_changes(start, end)["status"] == "unavailable"


@pytest.mark.parametrize("field,value", [
    ("position_count", True), ("priced_position_count", False), ("read_origin", "connector"),
    ("observed_account_key", None),
])
def test_margin_identity_and_count_gaps(margin_accounts, field, value):
    from src.portfolio.changes import explain_changes

    service, start = margin_accounts
    end = service.refresh()
    for snapshot in (start, end):
        snapshot["accounts"][1][field] = value
    assert explain_changes(start, end)["status"] == "unavailable"


@pytest.mark.parametrize("change", [
    {"environment": "paper"},
    {"profile_id": "alpaca-paper-sdk", "broker": "alpaca", "environment": "paper"},
])
def test_relabelled_snapshot_hidden_even_with_original_binding(offset_accounts, change):
    service, snapshot = offset_accounts
    for row in snapshot["accounts"]:
        row.update(change)
    service.store.save_snapshot(dict(snapshot, snapshot_id="wrong"))
    assert service.latest() is None
    assert service.snapshot_by_id("wrong") is None
    assert service.analysis_context("wrong") is None
    assert not service.export_csv("wrong")
    assert [point["id"] for point in service.history()] == [snapshot["snapshot_id"]]


def test_agent_account_curve_pages_match_anonymous_balances(observed, monkeypatch):
    import json
    from copy import deepcopy

    from src.product.result_artifacts import deliver_tool_result

    service, _, end = observed
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    tool = PortfolioSummaryTool()
    for n in range(95):
        record = dict(deepcopy(end), snapshot_id=f"balance-{n}", created_at=f"2030-01-01T{n//60:02}:{n%60:02}:00Z")
        record["fx"]["stale"] = n == 30
        service.store.save_snapshot(record)
    row = service.accounts()["accounts"][0]
    assert len(row["history"]) == 90
    assert row["history"][25]["nav"] is None
    assert json.loads(tool.execute(account_overview=True))["accounts"][0]["history"] == row["history"][-5:]
    options = dict(account_overview=True, include_curve=True)
    first = json.loads(tool.execute(**options))
    assert first["accounts"][0]["history_observations"] == 90
    cursor = first["next_page_cursor"]
    points = []
    while True:
        raw = deliver_tool_result(tool.execute(**options), None, None, tool_name=tool.name)
        assert "Private name" not in raw and "private-id" not in raw and "binding_key" not in raw
        page = json.loads(raw)
        points.extend(page["history"])
        if "next_page_cursor" not in page:
            break
        options["page_cursor"] = page["next_page_cursor"]
    assert points == [dict(point, account="account_1", environment=row["environment"], currency="USD")
                      for point in row["history"]]
    service.store.save_snapshot(dict(record, snapshot_id="later", created_at="2031-01-01T00:00:00Z"))
    assert json.loads(tool.execute(**dict(options, page_cursor=cursor)))["status"] == "error"
    assert json.loads(tool.execute(account_overview=True, include_curve=True,
                                   snapshot_id=end["snapshot_id"]))["accounts"][0]["history_observations"] == 2


def test_shadow_in_kind_withdrawal_precision_and_corrupt_bundle(tmp_path, monkeypatch, capsys):
    import json
    from datetime import UTC, datetime
    from cli.commands.parser import build_parser
    from cli.commands.portfolio import _dispatch_portfolio
    from src.paper.ledger import Ledger
    from src.paper.service import read

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    mark = "0.20412345678901234"
    with Ledger.open(path) as ledger:
        aid = ledger.create("Shadow", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="shadow")
        with ledger.transaction() as db:
            db.execute("""INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source)
                          VALUES(?, 'private','v','2026-12-01','2026-12-01','v')""", (aid,))
            db.executemany("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                              VALUES(?,?,?,?,?,'{}',0,0)""", [
                (aid, "2026-12-07", "0.30", "0.10", "0.20"),
                (aid, "2026-12-08", "0", "0", "0"),
            ])
            lot = dict(symbol="AAPL.US", qty=1, market="us", currency="USD", close=mark, value=mark)
            db.execute("INSERT INTO nav_holdings VALUES(?,'2026-12-07',?)", (aid, json.dumps([lot])))
            db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08','-0.3041234567890123',1)", (aid,))
            db.execute("INSERT INTO shadow_assets VALUES(?,'2026-12-08','-0.10',?)",
                       (aid, json.dumps({"AAPL.US": dict(qty=-1, mark=mark)})))
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)

    def histories():
        response = TestClient(app).get("/api/portfolio/accounts")
        assert response.is_success
        agent = json.loads(PortfolioSummaryTool().execute(account_overview=True))
        capsys.readouterr()
        assert _dispatch_portfolio(build_parser().parse_args(["portfolio", "accounts"])) == 0
        cli = json.loads(capsys.readouterr().out)
        return [payload["accounts"][0]["history"] for payload in (response.json(), cli, agent)]

    for history in histories():
        assert history[0]["nav"] == 0.3041234567890123
        assert history[1]["flow"] == -history[0]["nav"] and history[1]["nav"] == 0
    assert read("history", aid)[1]["nav_base"] == "0.30412345678901234"
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        db.execute("UPDATE shadow_assets SET cash='-0.09' WHERE account_id=?", (aid,))
    for history in histories():
        assert history[0]["nav"] == 0.3041234567890123
        assert history[1] == {"at": "2026-12-08", "nav": None, "invalid": True}
    assert read("history", aid)[0]["gap"] == "invalid"


@pytest.mark.parametrize("field,value", [
    ("quantity", 11), ("market_price", 81), ("priced", 1), ("USD", 2), ("HKD", 8.1), ("complete", "yes"),
])
def test_unreconciled_lot_cannot_trigger_research(observed, monkeypatch, field, value):
    from src.portfolio.changes import explain_changes

    service, start, end = observed
    monkeypatch.setattr(service.store, "preceding", lambda _: start)
    for snapshot in (start, end):
        snapshot["accounts"][0]["read_origin"] = "connector"
    watched = {"0700.HK": True}
    assert list(service._weight_observations(end, watched, units=set(watched)))
    if field in ("USD", "HKD"):
        start["fx"]["rates"][field] = value
    elif field == "complete":
        start[field] = value
    else:
        start["positions"][0][field] = value
    assert explain_changes(start, end)["status"] == "unavailable"
    assert not list(service._weight_observations(end, watched, units=set(watched)))


def test_precise_reference_rates_survive_history(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("desk", "longbridge-live-sdk-readonly", "Private")
    settings.save({"display_currency": "HKD", "sources": [{"connection_id": "desk"}]})
    r0, r1 = Decimal("7.812345678912"), Decimal("7.898765432109")
    rates = iter((r0, r1))
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda *_: {"balances": [{"currency": "HKD", "total_cash": 800000, "net_assets": 1000000}]},
        get_positions=lambda *_: {"positions": [
            {"symbol": "700.HK", "quantity": 2500, "market": "HK", "currency": "HKD"}
        ]},
        get_quote=lambda *a, **kw: {"quote": {"last": 80}},
        fx_fetcher=lambda: (Decimal("7"), next(rates), "2026-12-01T00:00:00+00:00"),
    )
    service.refresh()
    end = service.refresh()
    assert service.accounts()["accounts"][0]["cash_breakdown"] is not None
    assert end["fx"]["rates"]["HKD"] == end["fx"]["usd_hkd"] == float(r1)
    report = service.changes()
    assert report["accounts"][0]["cash_effects"]["fx_usd"] == pytest.approx(float(800000/r1 - 800000/r0), abs=1e-10)
    assert report["fx_usd"] == pytest.approx(float(200000/r1 - 200000/r0), abs=1e-10)
    assert service.changes(currency="HKD")["accounts"][0]["cash_effects"]["fx"] == pytest.approx(0)


def test_offsetting_lot_errors_cannot_hide_in_account_total(observed):
    from src.portfolio.changes import explain_changes

    _, start, end = observed
    first = start["positions"][0]
    first.update(quantity=5, market_value_usd=50, market_value_cny=350)
    second = first.copy()
    start["positions"].append(second)
    start["accounts"][0].update(position_count=2, priced_position_count=2)
    assert explain_changes(start, end)["status"] == "ok"
    first["market_value_usd"], second["market_value_usd"] = 49, 51
    assert explain_changes(start, end)["status"] == "unavailable"


@pytest.mark.parametrize("damage", ["units", "mark", "rate", "base", "flag"])
def test_invalid_lot_withholds_risk_and_allocation(observed, damage, monkeypatch):
    service, start, _ = observed
    sid = start["snapshot_id"]
    assert service.accounts(sid)["accounts"][0]["risk"]["gross"] == 1
    assert service.analysis_context(sid)["risk_xray_args"]["weights"]
    assert service.rebalance(sid, {"CASH": 1})["rows"]
    row = start["positions"][0]
    if damage == "units":
        row["quantity"] = 11
    elif damage == "mark":
        row["market_price"] = 90
    elif damage == "rate":
        del start["fx"]["rates"]["HKD"]
    elif damage == "base":
        start["fx"]["rates"]["USD"] = 2
    else:
        row["priced"] = "true"
    start["snapshot_id"] = "damaged"
    service.store.save_snapshot(start)
    account = service.accounts("damaged")["accounts"][0]
    assert account["risk"] is account["exposure"] is account["invested"] is None
    assert account["nav"] == 100
    assert service.analysis_context("damaged") is None
    assert service.analysis_context() is None
    with pytest.raises(ValueError, match="priced|reconcile"):
        service.rebalance("damaged", {"CASH": 1})

    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        assert client.get("/api/portfolio/analysis-context", params={"snapshot_id": "damaged"}).status_code == 404
        response = client.post("/api/portfolio/rebalance", json={"snapshot_id": "damaged", "target_weights": {"CASH": 1}})
        assert response.status_code == 400
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    import json
    assert json.loads(PortfolioSummaryTool().execute(snapshot_id="damaged"))["status"] == "error"


@pytest.mark.parametrize("rate", [None, "bad", 0, 9])
def test_rebalance_rejects_inconsistent_display_conversion(observed, rate):
    service, start, _ = observed
    service.save_settings({**service.settings(), "display_currency": "CNY"})
    start["display_currency"] = "CNY"
    start["totals"]["display"] = 700
    start["fx"]["rates"]["CNY"] = rate
    start["snapshot_id"] = "bad-display"
    service.store.save_snapshot(start)
    assert service.analysis_context("bad-display") is None
    with pytest.raises(ValueError, match="reconcile"):
        service.rebalance("bad-display", {"CASH": 1})


@pytest.mark.parametrize("code,damage", [
    ("HKD", "alias"), ("CNY", "alias"), ("CNY", "total"),
    ("HKD", "missing"), ("EUR", "display"), ("HKD", "display"),
])
def test_history_and_attribution_reject_conflicting_fx_only_for_that_currency(observed, code, damage):
    from copy import deepcopy

    service, start, end = observed
    sample = deepcopy(end)
    sample["snapshot_id"] = "fx-conflict"
    if damage == "alias":
        sample["fx"]["usd_" + code.lower()] = 9
    elif damage == "missing":
        del sample["fx"]["rates"][code]
    elif damage == "total":
        sample["totals"]["cny"] += 1
    else:
        sample["display_currency"] = code
        sample["fx"]["rates"].setdefault(code, 0.9)
        sample["totals"]["display"] = 1
    service.store.save_snapshot(sample)
    point = service.history()[-1]
    assert point["id"] == "fx-conflict"
    assert point["total_" + code.lower()] is None
    assert code not in point["converted_totals"]
    assert point["total_usd"] == str(end["totals"]["usd"])
    assert point["total_hkd" if code == "CNY" else "total_cny"] is not None
    assert service.changes("fx-conflict", start["snapshot_id"], currency=code) == {
        "status": "unavailable", "reason": "missing_fx",
    }
    assert service.store.get("fx-conflict") == sample


def test_conflicting_fx_does_not_reprice_the_latest_view(observed, monkeypatch):
    from cli.commands import portfolio, parser
    import json

    service, start, end = observed
    end["fx"]["usd_hkd"] = 9
    end["snapshot_id"] = "wrong-hkd"
    service.store.save_snapshot(end)
    service.save_settings({**service.settings(), "display_currency": "HKD"})
    assert service.latest()["display_currency"] == end["display_currency"]
    with pytest.raises(ValueError, match="HKD"):
        service.rebalance("wrong-hkd", {"CASH": 1})
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        api = client.get("/api/portfolio/history").json()["history"]
        blocked = client.get("/api/portfolio").json()["snapshot"]["fx"]["unavailable_currencies"]
        assert "HKD" in blocked and "CNY" not in blocked
        response = client.get("/api/portfolio/changes", params={"currency": "HKD", "baseline_id": start["snapshot_id"]})
        assert response.json()["reason"] == "missing_fx"
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    agent = json.loads(PortfolioSummaryTool().execute(history_limit=180))["history"]
    monkeypatch.setattr(portfolio, "_portfolio_service", lambda: service)
    written = []
    monkeypatch.setattr(portfolio.common.console, "print_json", lambda *, data: written.append(data))
    assert portfolio._dispatch_portfolio(parser.build_parser().parse_args(["portfolio", "history"])) == 0
    assert written[0]["history"] == api == agent
    assert api[-1]["total_hkd"] is None and api[-1]["total_usd"] == str(end["totals"]["usd"])
    assert Decimal(api[0]["total_hkd"]) == Decimal(str(start["totals"]["usd"])) * 8


def test_summary_and_cli_hide_only_unverified_translations(observed, monkeypatch):
    import json
    from cli.commands import portfolio

    service, _, end = observed
    end["fx"]["usd_cny"] = 10
    service.store.save_snapshot(dict(end, snapshot_id="bad-cny"))
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    context = json.loads(PortfolioSummaryTool().execute(snapshot_id="bad-cny"))["context"]
    assert context["totals"]["cny"] is None
    assert context["totals"]["usd"] == end["totals"]["usd"]
    assert context["fx"]["unavailable_currencies"] == ["CNY"]
    assert "CNY" not in context["fx"]["rates"]
    assert context["fx"]["rates"]["HKD"] == 7.5
    messages = []
    monkeypatch.setattr(portfolio.common.console, "print", messages.append)
    assert portfolio.cmd_portfolio_show(service, "bad-cny") == 0
    assert "— CNY" in messages[0]
    assert "Cannot verify CNY" in messages[1]
    assert service.snapshot_by_id("bad-cny")["totals"] == end["totals"]


def test_history_rebuilds_usd_total_before_currency_conversion(observed):
    from copy import deepcopy

    service, start, end = observed
    bad = deepcopy(end)
    bad["snapshot_id"] = "inconsistent-total"
    bad["totals"].update(usd=200, cny=1400, display=200 * bad["fx"]["rates"][bad["display_currency"]])
    service.store.save_snapshot(bad)
    assert service.latest() is None
    assert service.snapshot_by_id("inconsistent-total") is None
    for sid in (None, "inconsistent-total"):
        overview = service.accounts(sid)
        assert overview["accounts"][0]["nav"] == end["accounts"][0]["total_usd"]
        assert "totals" not in overview
    restored = dict(end, snapshot_id="recovered")
    service.store.save_snapshot(restored)
    assert [row["id"] for row in service.history()] == [start["snapshot_id"], end["snapshot_id"], "recovered"]
    assert service.store.preceding(restored) is None
    assert service.changes()["status"] == "unavailable"
    points = service.store.account_history(restored, 3)["private-id"]
    assert [row["nav"] for row in points] == [end["accounts"][0]["total_usd"]] * 3
    assert service.store.history()[-2]["total_usd"] == "200"


@pytest.mark.parametrize("amount", ["NaN", "not-money", None, True])
def test_invalid_account_value_preserves_other_accounts(offset_accounts, amount):
    service, snapshot = offset_accounts
    snapshot["snapshot_id"] = "invalid-account"
    snapshot["accounts"][0]["total_usd"] = amount
    service.store.save_snapshot(snapshot)
    assert service.latest() is None
    overview = service.accounts("invalid-account")
    assert overview["broker_risk"] == {"status": "unavailable"}
    bad, valid = overview["accounts"]
    assert bad["nav"] is None and bad["history"][-1]["nav"] is None
    assert valid["nav"] == valid["history"][-1]["nav"] == 100


@pytest.mark.parametrize("damage", ["count", "missing", "priced", "unpriced", "foreign", "broker", "profile",
                                    "subtotal", "duplicate", "timestamp", "duplicate_settings", "duplicate_registry"])
def test_capability_requires_matching_position_read(clock_shift, damage):
    import json
    from src.trading.evidence import capability_evidence

    service, capture = clock_shift
    profile = "ibkr-live-local-readonly"
    snapshot = capture(8)
    row, = snapshot["accounts"]
    lot, = snapshot["positions"]
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "read"
    if damage in ("duplicate_registry", "duplicate_settings"):
        registry = damage == "duplicate_registry"
        storage = service.settings_store.connection_store if registry else service.settings_store
        key = "connections" if registry else "sources"
        storage.path.write_text('{"' + key + '":[],' + storage.path.read_text().lstrip()[1:])
        with pytest.raises(ValueError):
            storage.list() if registry else storage.load()
    else:
        if damage == "count":
            row["position_count"] = True
        elif damage == "missing":
            snapshot["positions"] = []
        elif damage == "priced":
            row["priced_position_count"] = 0
        elif damage == "unpriced":
            row["unpriced_position_count"] = 1
        elif damage == "broker":
            lot["broker"] = "alpaca"
        elif damage == "profile":
            lot["profile_id"] = "ibkr-paper-local"
        elif damage == "foreign":
            lot["source_id"] = "another"
        elif damage == "subtotal":
            lot["market_value_usd"] += 1
        elif damage == "timestamp":
            row["last_success_at"] = "2026-08-01T00:00:00Z"
        raw = json.dumps(snapshot)
        if damage == "duplicate":
            raw = '{"positions":[],' + raw[1:]
        with service.store._connect() as db:
            db.execute("UPDATE portfolio_snapshots SET payload=?", (raw,))
        if damage == "duplicate":
            assert service.latest() is None
    assert capability_evidence(profile)[0]["portfolio_reads"] == []


@pytest.mark.parametrize("field", ["broker", "profile_id"])
def test_cross_account_risk_requires_positions_from_the_selected_profile(offset_accounts, field):
    service, snapshot = offset_accounts
    account = snapshot["accounts"][0]
    lot = next(row for row in snapshot["positions"] if row["source_id"] == account["source_id"])
    lot[field] = "other"
    snapshot["snapshot_id"] = "wrong-owner"
    service.store.save_snapshot(snapshot)
    assert service.latest() is None
    overview = service.accounts()
    assert overview["accounts"][0]["nav"] == 100
    assert overview["accounts"][0]["risk"] is None
    assert overview["accounts"][1]["risk"]["gross"] == 1.8
    assert overview["broker_risk"] == {"status": "unavailable"}


def test_empty_holdings_cannot_replay_old_allocation(observed):
    service, start, _ = observed
    account = start["accounts"][0]
    account.update(position_count=0, priced_position_count=0, cash_usd=100, priced_value_usd=0)
    start["valuation"].update(cash_usd=100, identified_cash_usd=100, priced_usd=0)
    assert start["combined_holdings"]
    service.store.save_snapshot(dict(start, snapshot_id="cash", positions=[]))
    assert service.latest()["combined_holdings"] == []
    for identifier in (None, "cash"):
        context = service.analysis_context(identifier)
        assert context["holdings"] == [] and context["risk_xray_args"]["symbols"] == []


def test_individual_and_combined_exposure_net_same_listing_aliases(offset_accounts):
    from src.portfolio.accounts import account_overview

    service, snapshot = offset_accounts
    account = snapshot["accounts"][0]
    long = next(row for row in snapshot["positions"] if row["source_id"] == account["source_id"])
    long.update(quantity=15, market_value_usd=150, market_value_cny=1050)
    snapshot["positions"].append(dict(long, symbol="HK.00700", market="SEHK", quantity=-5,
                                      market_value_usd=-50, market_value_cny=-350))
    account.update(position_count=2, priced_position_count=2)
    service.store.save_snapshot(dict(snapshot, snapshot_id="multiple-lots"))
    view = service.accounts("multiple-lots")
    risk = view["accounts"][0]["risk"]
    assert (risk["gross"], risk["long"], risk["short"], risk["hhi"]) == (1, 1, 0, 1)
    assert view["broker_risk"]["gross"] == 1.4
    assert view["broker_risk"]["positions"][0]["net"] == .3
    # A different venue is not an alias, even with matching prices.
    snapshot["positions"][-1]["market"] = "NYSE"
    assert account_overview(snapshot)["broker_risk"]["status"] == "unavailable"


@pytest.mark.parametrize("shadow", [False, True])
def test_simulation_risk_uses_only_reconciled_lot_identity(tmp_path, monkeypatch, capsys, shadow):
    import json
    from datetime import UTC, datetime
    from cli.commands.parser import build_parser
    from cli.commands.portfolio import _dispatch_portfolio
    from src.paper.ledger import Ledger

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Private", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="lots")
        with ledger.transaction() as db:
            if shadow:
                db.execute("""INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source)
                              VALUES(?, 'private','v','2026-12-01','2026-12-01','v')""", (aid,))
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?,'2026-12-07','100','40','60','{}',0,0)""", (aid,))
            lot = dict(symbol="AAPL.US", market="us", currency="USD", qty=1, close="20", value="20")
            lots = [lot, dict(lot, qty=2, value="40", price_currency="HKD",
                              instrument_id="private-lot", asset_type="etf")]
            db.execute("INSERT INTO nav_holdings VALUES(?,'2026-12-07',?)", (aid, json.dumps(lots)))
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        api = client.get("/api/portfolio/accounts").json()
    agent = json.loads(PortfolioSummaryTool().execute(account_overview=True))
    capsys.readouterr()
    assert _dispatch_portfolio(build_parser().parse_args(["portfolio", "accounts"])) == 0
    cli = json.loads(capsys.readouterr().out)
    for result in (api, cli, agent):
        row, = result["accounts"]
        assert row["risk"]["largest"] == "AAPL.US"
        assert row["risk"]["currency_net"] == {"USD": 0.6}
        assert row["risk"]["largest_weight"] == row["exposure"] == 0.6
        assert row["risk"]["hhi"] == 1
        assert "private-lot" not in str(result)
