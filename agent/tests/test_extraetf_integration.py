"""File evidence remains dated, complete, distinct from broker account identity."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.fx import FxQuote
from src.portfolio.imports import PortfolioImportStore
from src.portfolio.rebalance import propose_rebalance
from src.portfolio.service import PortfolioService
from src.portfolio.store import PortfolioStore

HEADER = "ISIN;Name;Typ;Anzahl;Kaufpreis;Aktueller Kurs;Aktueller Wert;Währung;Wechselkurs;Region;Land;Sektor;Portfolioname;Portfolio ID"
CSV = HEADER + "\n" + "IE00B4L5Y983;Example ETF;ETF;10;8;10;100;EUR;1;Welt;;;Private account;one\n" + "IE00B4L5Y983;Example ETF;ETF;20;8;10;200;EUR;1;Welt;;;Other private account;two\n"
NOW = datetime.now(timezone.utc)


def create(store, **overrides):
    values = dict(csv_text=CSV, label="Private import", source_mtime=(NOW - timedelta(hours=1)).isoformat(),
                  expected_positions=2, max_age_days=7)
    values.update(overrides)
    return store.create(**values)


def service(tmp_path, *, rates=None):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    imported = create(settings.import_store)
    settings.save({"display_currency": "EUR", "sources": [{"connection_id": imported["id"], "source_kind": "extraetf", "label": "Private import"}]})
    def no_broker(*args, **kwargs):
        pytest.fail("file import must never call a broker")
    instance = PortfolioService(
        PortfolioStore(tmp_path / "snapshots.sqlite3"), settings_store=settings,
        get_account=no_broker, get_positions=no_broker, get_quote=no_broker,
        fx_fetcher=lambda: FxQuote(rates or {"USD": Decimal(1), "CNY": Decimal(7), "HKD": Decimal(8), "EUR": Decimal("0.9")},
                                  NOW.isoformat(), NOW.date().isoformat()),
    )
    return instance, imported


def test_import_refresh_context_and_proposal_share_real_store(tmp_path):
    instance, imported = service(tmp_path)
    snapshot = instance.refresh()
    assert snapshot["complete"]
    assert snapshot["totals"]["display"] == pytest.approx(300)
    assert snapshot["totals"]["usd"] == pytest.approx(333.33333333)
    assert len(snapshot["positions"]) == 2
    assert {row["portfolio_id"] for row in snapshot["positions"]} == {"one", "two"}
    assert all(row["updated_at"] is None for row in snapshot["positions"])
    assert snapshot["accounts"][0]["auth"] is None
    row = instance.accounts(anonymize=True)["accounts"][0]
    assert row["nav"] is row["cash"] is row["risk"] is row["exposure"] is None
    assert row["valuation_basis"] == "holdings_only"
    assert row["invested"] == row["history"][-1]["invested"] == snapshot["totals"]["usd"]
    assert row["history"][-1]["nav"] is None
    assert instance.latest()["snapshot_id"] == snapshot["snapshot_id"]
    assert float(instance.history()[0]["total_eur"]) == pytest.approx(300)
    context = instance.analysis_context(snapshot["snapshot_id"])
    assert context["risk_xray_args"] == {"symbols": [], "weights": {}}
    assert len(context["holdings"]) == 1
    key = context["holdings"][0]["canonical_id"]
    assert key == "ISIN:IE00B4L5Y983"
    serialized = json.dumps(context)
    for private in ("Private import", "Private account", "Other private account", "portfolio_id", str(tmp_path)):
        assert private not in serialized
    assert context["account_allocation"][0]["file_evidence"]["source_mtime"] == imported["source_mtime"]
    result = instance.rebalance(snapshot["snapshot_id"], {key: 0.6, "CASH": 0.4})
    assert result["mode"] == "proposal_only"
    assert result["currency"] == "EUR"
    assert {row["canonical_id"]: row["change_value"] for row in result["rows"]} == pytest.approx({key: -120, "CASH": 120})
    assert "portfolio_id" in instance.export_csv()
    assert instance.sources()[0]["source_kind"] == "extraetf"


@pytest.mark.parametrize("override,match", [
    ({"expected_positions": 3}, "expected 3"),
    ({"source_mtime": "2000-01-01T00:00:00Z"}, "stale"),
    ({"source_mtime": (NOW + timedelta(days=1)).isoformat()}, "future"),
    ({"source_mtime": "2026-10-01T00:00:00"}, "timezone"),
    ({"csv_text": CSV.replace(";10;100;", ";;100;")}, "positive exported price"),
    ({"csv_text": CSV.replace(";two", ";one")}, "twice"),
    ({"expected_positions": True}, "integer"),
    ({"max_age_days": False}, "integer"),
    ({"csv_text": CSV.replace("EUR", "XYZ")}, "currency"),
])
def test_bad_import_never_persists_a_partial_source(tmp_path, override, match):
    store = PortfolioImportStore(tmp_path / "imports.sqlite3")
    with pytest.raises(ValueError, match=match):
        create(store, **override)
    assert store.list() == []


def test_expired_import_is_an_error_and_never_uses_old_positions(tmp_path):
    instance, imported = service(tmp_path)
    healthy = instance.refresh()
    with instance.settings_store.import_store._connect() as db:
        payload = instance.settings_store.import_store.get(imported["id"])
        payload["expires_at"] = "2000-01-01T00:00:00Z"
        db.execute("UPDATE imports SET payload = ? WHERE id = ?", (json.dumps(payload), imported["id"]))
    assert instance.latest() is None
    failed = instance.refresh()
    assert failed["complete"] is False
    assert failed["positions"] == []
    assert failed["totals"]["usd"] == 0
    assert failed["accounts"][0]["status"] == "error"
    assert failed["accounts"][0]["last_success_at"] == healthy["created_at"]


def test_missing_eur_rate_fails_the_import_source_without_usd_fallback(tmp_path):
    instance, _ = service(tmp_path, rates={"USD": Decimal(1), "CNY": Decimal(7), "HKD": Decimal(8)})
    instance.save_settings({**instance.settings(), "display_currency": "USD"})
    result = instance.refresh()
    assert result["complete"] is False
    assert "EUR" in result["accounts"][0]["error"]
    assert result["positions"] == []


@pytest.mark.parametrize("targets", [{"UNKNOWN": 1}, {"CASH": 0.9}, {"CASH": True}, {"CASH": float("nan")}, {"CASH": 1.1}])
def test_rebalance_rejects_guessed_or_invalid_targets(tmp_path, targets):
    instance, _ = service(tmp_path)
    snapshot = instance.refresh()
    with pytest.raises(ValueError):
        instance.rebalance(snapshot["snapshot_id"], targets)


def test_rebalance_requires_complete_unexpired_evidence(tmp_path):
    instance, _ = service(tmp_path)
    snapshot = instance.refresh()
    snapshot["accounts"][0]["import_metadata"]["expires_at"] = "2000-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="stale"):
        propose_rebalance(snapshot, {"CASH": 1})
    snapshot["complete"] = False
    with pytest.raises(ValueError, match="complete"):
        propose_rebalance(snapshot, {"CASH": 1})


def test_fx_http_shape_date_and_eur_then_coherent_cache(tmp_path, monkeypatch):
    import io
    import src.portfolio.service as module
    monkeypatch.setattr(module, "_now", lambda: "2026-01-06T17:00:00Z")
    payload = {"amount": 1, "base": "USD", "date": "2026-01-06", "rates": {"CNY": 7, "HKD": 8, "EUR": 0.9}}
    seen = []
    def fetch(request, **kwargs):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(module.urllib.request, "urlopen", fetch)
    instance, _ = service(tmp_path)
    instance._fx_fetcher = instance._fetch_fx
    snapshot = instance.refresh()
    assert seen == ["https://api.frankfurter.dev/v1/latest?base=USD"]
    assert snapshot["fx"]["as_of"] == "2026-01-06"
    payload["rates"]["EUR"] = -1
    cached = instance.refresh()
    assert cached["fx"]["stale"]
    assert cached["fx"]["rates"] == snapshot["fx"]["rates"]
    assert cached["fx"]["fetched_at"] == snapshot["fx"]["fetched_at"]


def test_http_import_settings_refresh_and_rebalance_use_same_store(tmp_path, monkeypatch):
    from src.api import portfolio_routes
    from src.api.security import require_auth, require_settings_write_auth
    instance, _ = service(tmp_path)
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: instance)
    app = FastAPI()
    app.dependency_overrides[require_auth] = lambda: None
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    client = TestClient(app)
    result = client.post("/api/portfolio/imports/extraetf", json={
        "csv_text": CSV, "label": "Web import", "source_mtime": (NOW - timedelta(hours=1)).isoformat(),
        "expected_positions": 2, "max_age_days": 7,
    })
    assert result.status_code == 200, result.text
    imported = result.json()["import"]
    assert "positions" not in imported
    settings = {"display_currency": "EUR", "sources": [{"connection_id": imported["id"], "source_kind": "extraetf", "label": "Web import"}]}
    assert client.put("/api/portfolio/settings", json=settings).status_code == 200
    snapshot = client.post("/api/portfolio/refresh").json()["snapshot"]
    proposal = client.post("/api/portfolio/rebalance", json={"snapshot_id": snapshot["snapshot_id"], "target_weights": {"CASH": 1}})
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["proposal"]["rows"][0]["change_value"] == pytest.approx(300)


def test_two_imports_cannot_double_count_the_same_underlying_portfolios(tmp_path):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    first, second = create(settings.import_store), create(settings.import_store)
    sources = [{"connection_id": item["id"], "source_kind": "extraetf", "label": item["label"]} for item in (first, second)]
    with pytest.raises(ValueError, match="overlapping Portfolio IDs"):
        settings.save({"sources": sources})
    sources[0]["enabled"] = False
    assert len(settings.save({"sources": sources}).sources) == 2


def test_dated_fx_converts_each_point_independently(tmp_path, monkeypatch):
    import io
    import src.portfolio.service as module

    rates = {"CNY": 7, "HKD": 8, "EUR": 1, "SGD": 1.3, "JPY": 150, "GBP": 0.8}
    monkeypatch.setattr(module, "_now", lambda: "2026-01-06T17:00:00Z")
    payload = {"amount": 1, "base": "USD", "date": "2026-01-06", "rates": rates}
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(payload).encode()))
    instance, _ = service(tmp_path)
    instance._fx_fetcher = instance._fetch_fx
    instance.save_settings({**instance.settings(), "display_currency": "SGD"})
    first = instance.refresh()
    assert first["totals"]["display"] == 390
    rates["SGD"] = 1.4
    del rates["JPY"]
    second = instance.refresh()
    assert second["totals"]["display"] == 420
    history = instance.history()
    assert [Decimal(p["converted_totals"]["SGD"]) for p in history] == [390, 420]
    assert Decimal(history[0]["converted_totals"]["JPY"]) == 45000
    assert "JPY" not in history[1]["converted_totals"]
    assert instance.analysis_context(snapshot_id=first["snapshot_id"])["fx"]["rates"]["SGD"] == 1.3
    instance.save_settings({**instance.settings(), "display_currency": "JPY"})
    with pytest.raises(RuntimeError, match="JPY"):
        instance.refresh()


def test_import_pence_never_becomes_whole_pounds(tmp_path):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    store = settings.import_store
    with pytest.raises(ValueError, match="pence"):
        create(store, csv_text=CSV.replace(";EUR;", ";GBp;"))
    imported = create(store, csv_text=CSV.replace(";EUR;", ";GBP;"))
    payload = store.get(imported["id"])
    assert payload.pop("currency_units_checked")
    with store._connect() as db:
        db.execute("UPDATE imports SET payload=? WHERE id=?", (json.dumps(payload), imported["id"]))
    settings.save({"sources": [{"connection_id": imported["id"], "source_kind": "extraetf", "label": "GBP"}]})
    with pytest.raises(ValueError, match="Reimport"):
        store.collect(settings.load().sources[0])


def test_currency_change_reuses_frozen_observation_and_preserves_original(tmp_path, monkeypatch):
    from src.tools import portfolio_tool
    instance, _ = service(tmp_path)
    original = instance.refresh()
    sid = original["snapshot_id"]
    instance._fx_fetcher = lambda: pytest.fail("must reuse saved rates")
    instance.save_settings({**instance.settings(), "display_currency": "HKD"})
    shown = instance.latest()
    assert shown["snapshot_id"] == sid
    assert shown["display_currency"] == "HKD"
    assert shown["totals"]["display"] == shown["accounts"][0]["total_display"] == pytest.approx(300 * 8 / .9)
    assert instance.analysis_context()["display_currency"] == "HKD"
    assert instance.snapshot_by_id(sid)["display_currency"] == "EUR"
    proposal = instance.rebalance(sid, {"CASH": 1})
    assert proposal["currency"] == "HKD" and proposal["rows"][0]["change_value"] == pytest.approx(300 * 8 / .9)
    monkeypatch.setattr(portfolio_tool, "PortfolioService", lambda: instance)
    tool = portfolio_tool.PortfolioSummaryTool()
    assert json.loads(tool.execute(snapshot_id=sid))["context"]["display_currency"] == "EUR"
    result = json.loads(tool.execute(snapshot_id=sid, target_weights={"CASH": 1}))
    assert result["proposal"] == proposal
    assert result["context"]["display_currency"] == proposal["currency"] == "HKD"
    assert result["context"]["captured_currency"] == "EUR"
    assert result["context"]["totals"]["display"] == proposal["display_total"]
    assert len(instance.history()) == 1
    instance.save_settings({**instance.settings(), "display_currency": "JPY"})
    with pytest.raises(ValueError, match="JPY"):
        instance.rebalance(sid, {"CASH": 1})


def test_allocation_rejects_offsetting_shorts_and_unreconciled_assets(tmp_path):
    instance, _ = service(tmp_path)
    snapshot = instance.refresh()
    # Keep the combined value identical, but include one negative lot.
    first, second = snapshot["positions"]
    first["quantity"] = -1
    first["market_value_usd"] = -10
    second["market_value_usd"] = snapshot["totals"]["usd"] + 10
    with pytest.raises(ValueError, match="long-only"):
        propose_rebalance(snapshot, {"CASH": 1})
    snapshot = instance.refresh()
    snapshot["accounts"][0]["total_usd"] = snapshot["totals"]["usd"] = 1
    with pytest.raises(ValueError, match="net assets"):
        propose_rebalance(snapshot, {"CASH": 1})


@pytest.mark.parametrize("change", ["expired", "different_file", "during_research"])
def test_weight_research_rechecks_import_used_in_denominator(tmp_path, monkeypatch, change):
    from src.scheduling import inbox, inbox_worker, inquiry
    from src.trading import service as trading

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    imported = create(settings.import_store)
    settings.connection_store.ensure("broker", "ibkr-live-local-readonly", "Private")
    settings.save({"sources": [
        {"connection_id": "broker", "label": "Private"},
        {"connection_id": imported["id"], "source_kind": "extraetf", "label": "Private import"},
    ]})
    quantities = iter([1, 2])
    monkeypatch.setattr(trading, "get_account", lambda *a, **kw: {
        "account": "U123", "summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}],
    })
    monkeypatch.setattr(trading, "get_positions", lambda *a, **kw: {
        "account": "U123", "positions": [
            {"symbol": "AAPL", "sec_type": "STK", "exchange": "SMART", "currency": "USD", "position": next(quantities)}
        ],
    })
    monkeypatch.setattr(trading, "get_quote", lambda *a, **kw: {"quote": {"last": 100}})
    monkeypatch.setattr(PortfolioService, "_fetch_fx", staticmethod(lambda: FxQuote(
        {"USD": Decimal(1), "CNY": Decimal(7), "HKD": Decimal(8), "EUR": Decimal(1)},
        NOW.isoformat(), NOW.date().isoformat(),
    )))
    instance = PortfolioService(settings_store=settings)
    inbox.subscribe(inbox.Rule(source="local", topic="portfolio_weight_pp", symbol="AAPL.US",
                               kind="agent", objective="Review filings", threshold=5))
    assert instance.refresh()["complete"]
    end = instance.refresh()
    with inbox._db() as db:
        event = inbox.Event.model_validate_json(db.execute("SELECT body FROM signals").fetchone()[0])
    assert event.value == pytest.approx(100 * 100 / 1300)
    assert instance.weight_observation_matches(event, None)
    with inbox._db() as db:
        key = db.execute("SELECT id FROM tickets").fetchone()[0]
    inbox.change(key, "approve")
    with inbox._db() as db:
        ticket = db.execute("SELECT * FROM tickets WHERE id=?", (key,)).fetchone()
    inbox._check_weight_ticket(key, event.model_dump())
    assert instance.latest()["snapshot_id"] == end["snapshot_id"]
    # Advance only the freshness clock. Both files and snapshots stay byte-identical.
    class AtExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(imported["expires_at"]).astimezone(tz)

    def finish_at_expiry(*args, **kwargs):
        inbox.steer(key, inbox.Direction(message="Review the changed weights again"))
        monkeypatch.setattr("src.portfolio.imports.datetime", AtExpiry)
        return {"summary": "Unpublished findings"}

    monkeypatch.setattr(inquiry, "investigate", lambda *a, **kw: pytest.fail("unexpected model call"))
    if change == "during_research":
        with inbox._db(True) as db:
            db.execute("UPDATE tickets SET state='running' WHERE id=?", (key,))
        monkeypatch.setattr(inquiry, "investigate", finish_at_expiry)
    elif change == "expired":
        monkeypatch.setattr("src.portfolio.imports.datetime", AtExpiry)
    else:
        with settings.import_store._connect() as db:
            payload = settings.import_store.get(imported["id"])
            payload["sha256"] = "0" * 64
            db.execute("UPDATE imports SET payload=? WHERE id=?", (json.dumps(payload), imported["id"]))
    inbox_worker._complete(ticket)
    assert instance.latest() is None
    assert instance.snapshot_by_id(end["snapshot_id"]) is not None
    assert not instance.weight_observation_matches(event, None)
    with inbox._db() as db:
        item, = db.execute("SELECT * FROM tickets").fetchall()
    assert (item["state"], item["reason"]) == ("cancelled", "weight_revoked")
    assert json.loads(item["result"]) is None
    assert (item["run_id"] is not None) == (change == "during_research")



def test_import_cannot_join_paper_balance(tmp_path):
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    item = create(settings.import_store)
    settings.connection_store.ensure("demo", "alpaca-paper-sdk", "Demo")
    sources = [{"connection_id": item["id"], "source_kind": "extraetf"}, {"connection_id": "demo"}]
    with pytest.raises(ValueError, match="separately"):
        settings.save({"sources": sources})
    sources[0]["enabled"] = False
    assert len(settings.save({"sources": sources}).sources) == 2


@pytest.mark.parametrize("fault", ["quantity", "rate", "count", "cash", "subtotal"])
def test_import_history_recomputes_holdings(tmp_path, fault):
    from copy import deepcopy

    instance, imported = service(tmp_path)
    original = instance.refresh()
    bad = deepcopy(original)
    bad["snapshot_id"] = "damaged"
    account = bad["accounts"][0]
    if fault == "quantity":
        bad["positions"][0]["quantity"] += 1
    elif fault == "rate":
        bad["fx"]["rates"]["EUR"] = 1
    elif fault == "count":
        account["import_metadata"]["expected_positions"] += 1
    elif fault == "cash":
        account["cash_usd"] = 10
    else:
        account["priced_value_usd"] += 1
    instance.store.save_snapshot(bad)
    assert instance.latest() is None
    restored = dict(original, snapshot_id="restored")
    instance.store.save_snapshot(restored)
    history = instance.store.account_history(restored, 3)[imported["id"]]
    assert [p["invested"] for p in history] == [original["totals"]["usd"], None, original["totals"]["usd"]]
    assert [p["id"] for p in instance.history()] == [original["snapshot_id"], "restored"]
    assert instance.store.preceding(restored) is None
