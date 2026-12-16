"""Portfolio FX contract: currency identity is separate from rate availability."""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.portfolio.compatibility import PortfolioContractError
from src.portfolio.config import parse_settings
from src.portfolio.fx import build_rates, from_usd, to_usd
from src.portfolio.normalization import account_total_usd, value_position

RATES = build_rates(Decimal("7"), Decimal("8"))


def test_build_rates_anchors_on_usd() -> None:
    assert RATES == {
        "USD": Decimal("1"),
        "CNY": Decimal("7"),
        "HKD": Decimal("8"),
    }


@pytest.mark.parametrize(
    "bad",
    [Decimal("0"), Decimal("-1"), Decimal("NaN"), Decimal("Infinity")],
)
def test_build_rates_rejects_non_positive_or_non_finite_rates(bad: Decimal) -> None:
    with pytest.raises(PortfolioContractError, match="USD/CNY"):
        build_rates(bad, Decimal("8"))


def test_to_usd_converts_and_names_a_missing_rate() -> None:
    assert to_usd(Decimal("800"), "HKD", RATES) == Decimal("100")
    with pytest.raises(PortfolioContractError, match="KRW"):
        to_usd(Decimal("130000"), "KRW", RATES)


def test_from_usd_round_trip() -> None:
    assert from_usd(Decimal("100"), "CNY", RATES) == Decimal("700")


def _krw_row() -> dict:
    return {
        "symbol": "005930.KS",
        "currency": "KRW",
        "price_currency": "KRW",
        "quantity": 10,
        "cost_price": 50000,
        "market_price": 60000,
    }


def test_value_position_without_rate_fails_closed() -> None:
    with pytest.raises(PortfolioContractError, match="KRW"):
        value_position(_krw_row(), rates=RATES)


def test_value_position_converts_when_rate_exists() -> None:
    row = value_position(_krw_row(), rates={**RATES, "KRW": Decimal("1000")})
    assert row["market_value_usd"] == pytest.approx(600.0)
    assert row["unrealized_pnl_usd"] == pytest.approx(100.0)
    assert row["market_value_cny"] == pytest.approx(4200.0)


def test_account_total_converts_a_valid_iso_currency_when_rated() -> None:
    account = {"account": {"currency": "EUR", "total_equity": "920"}}
    total = account_total_usd("sample", account, {**RATES, "EUR": Decimal("0.92")})
    assert total == Decimal("1000")


def test_parse_settings_rejects_valid_iso_display_currency_without_production_rate() -> (
    None
):
    with pytest.raises(ValueError, match="AED.*no production FX rate"):
        parse_settings({"display_currency": "AED", "sources": []})


def test_parse_settings_accepts_rateable_display_currency() -> None:
    settings = parse_settings({"display_currency": "hkd", "sources": []})
    assert settings.display_currency == "HKD"
    assert parse_settings({"display_currency": "KRW", "sources": []}).display_currency == "KRW"


def test_parse_settings_rejects_non_iso_display_currency() -> None:
    with pytest.raises(ValueError, match="ISO-4217"):
        parse_settings({"display_currency": "USDT", "sources": []})


@pytest.mark.parametrize("reported,cost,expected", [
    (None, None, None), ("", None, None), ("invalid", None, None), ("NaN", None, None),
    ("Infinity", None, None), (False, None, None), ("0", None, 0), (0, 60, 0),
    ("-16", None, -2), (None, 60, 10), ("", 60, 10), ("invalid", 60, None),
])
def test_optional_pnl_distinguishes_missing_invalid_and_zero(reported, cost, expected):
    from src.portfolio.normalization import normalize_position

    position = normalize_position("ibkr", {
        "symbol": "700", "currency": "HKD", "position": 2, "market_price": 100,
        "avg_cost": cost, "unrealized_pnl": reported,
    })
    valued = value_position(position, rates=RATES)
    assert valued["market_value_usd"] == 25
    assert valued["unrealized_pnl_usd"] == expected
    assert valued["cost_price"] == cost


def _reference_clock(monkeypatch, day):
    from itertools import count

    # Before the cutoff, yesterday and an early update can both be current.
    ticks = count()
    monkeypatch.setattr("src.portfolio.service._now", lambda: f"{day}T15:00:{next(ticks):02d}Z")


def test_reference_table_supports_display_history_and_keeps_missing_rates_absent(tmp_path, monkeypatch):
    _reference_clock(monkeypatch, "2026-01-02")
    import json
    from io import BytesIO
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
    from src.portfolio.service import PortfolioService
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    added = "BRL CZK DKK HUF IDR ILS INR ISK MXN NOK PHP PLN RON SEK THB TRY ZAR".split()
    for code in added:
        assert parse_settings({"display_currency": code, "sources": []}).display_currency == code
    rates = {code: 2 for code in DISPLAY_RATE_CURRENCIES if code != "USD"}
    rates.update(INR=80, BRL=5, AED=4)

    def fetch(request, **kwargs):
        assert request.full_url == "https://api.frankfurter.dev/v1/latest?base=USD"
        return BytesIO(json.dumps(dict(base="USD", amount=1, date="2026-01-02", rates=rates)).encode())

    monkeypatch.setattr("urllib.request.urlopen", fetch)
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("test", "longbridge-live-sdk-readonly", "Test")
    sources = [{"connection_id": "test"}]
    settings.save({"display_currency": "INR", "sources": sources})
    service = PortfolioService(
        settings_store=settings,
        get_account=lambda *_: {"balances": [{"currency": "USD", "net_assets": 100, "total_cash": 100}]},
        get_positions=lambda *_: {"positions": []},
    )
    first = service.refresh()
    assert first["totals"]["display"] == 8000 and "AED" not in first["fx"]["rates"]
    assert first["fx"]["as_of"] == "2026-01-02"
    settings.save({"display_currency": "BRL", "sources": sources})
    assert service.latest()["totals"]["display"] == 500
    context = json.loads(PortfolioSummaryTool().execute(snapshot_id=first["snapshot_id"]))["context"]
    assert context["display_currency"] == "INR" and context["totals"]["display"] == 8000
    rates.pop("INR")
    rates["BRL"] = 6
    second = service.refresh()
    assert second["totals"]["display"] == 600
    old, new = service.history()
    assert Decimal(old["converted_totals"]["INR"]) == 8000
    assert "INR" not in new["converted_totals"]
    assert Decimal(old["converted_totals"]["BRL"]) == 500
    assert Decimal(new["converted_totals"]["BRL"]) == 600
    settings.save({"display_currency": "INR", "sources": sources})
    with pytest.raises(RuntimeError, match="INR is unavailable"):
        service.refresh()


def _cash_portfolio(tmp_path, monkeypatch):
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("test", "longbridge-live-sdk-readonly", "Test")
    settings.save({"sources": [{"connection_id": "test"}]})
    return PortfolioService(
        settings_store=settings,
        get_account=lambda *_: {"balances": [{"currency": "HKD", "net_assets": 800, "total_cash": 800}]},
        get_positions=lambda *_: {"positions": []},
    )


def test_fx_date_rollback_keeps_newer_table_and_cannot_drive_analysis(tmp_path, monkeypatch):
    _reference_clock(monkeypatch, "2026-01-06")
    import json
    from io import BytesIO

    service = _cash_portfolio(tmp_path, monkeypatch)
    payload = dict(base="USD", amount=1, date="2026-01-06", rates=dict(CNY=7, HKD=8, EUR=0.9))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(json.dumps(payload).encode()))
    first = service.refresh()
    saved = service.store.load_fx_quote()
    assert first["totals"]["usd"] == 100
    payload.update(date="2026-01-05", rates=dict(CNY=6, HKD=5, EUR=0.8))
    stale = service.refresh()
    assert stale["fx"] == {**first["fx"], "stale": True}
    assert service.store.load_fx_quote() == saved
    assert stale["totals"]["usd"] == 100
    assert service.history()[-1]["total_usd"] is None
    assert service.changes() == {"status": "unavailable", "reason": "stale_fx"}
    with pytest.raises(ValueError, match="FX refresh"):
        service.rebalance(stale["snapshot_id"], {"CASH": 1})
    payload.update(date="2026-01-06")
    corrected = service.refresh()
    assert corrected["fx"]["stale"] is False and corrected["totals"]["usd"] == 160
    assert service.rebalance(corrected["snapshot_id"], {"CASH": 1})["mode"] == "proposal_only"
    assert service.changes()["reason"] == "stale_fx"
    assert service.changes(baseline_id=first["snapshot_id"])["change_usd"] == 60


def test_legacy_cache_never_combines_different_observations(tmp_path, monkeypatch):
    service = _cash_portfolio(tmp_path, monkeypatch)
    service._fx_fetcher = lambda: (_ for _ in ()).throw(OSError())
    service.store.save_fx("USD", "CNY", "7", "2026-01-05T16:00:00Z")
    service.store.save_fx("USD", "HKD", "8", "2026-01-06T00:01:00+08:00")
    with pytest.raises(RuntimeError, match="FX"):
        service.refresh()
    assert service.store.latest() is None
    service.store.save_fx("USD", "HKD", "8", "2026-01-06T00:00:00+08:00")
    recovered = service.refresh()
    assert recovered["fx"]["stale"] is True and recovered["totals"]["usd"] == 100


@pytest.mark.parametrize("flag", [None, 0, ""])
def test_unconfirmed_fx_cannot_drive_proposal_or_changes(tmp_path, monkeypatch, flag):
    from src.portfolio.changes import explain_changes
    from src.portfolio.rebalance import propose_rebalance

    service = _cash_portfolio(tmp_path, monkeypatch)
    service._fx_fetcher = lambda: (Decimal(7), Decimal(8), "2026-01-06T00:00:00Z")
    first, second = service.refresh(), service.refresh()
    second["fx"]["stale"] = flag
    with pytest.raises(ValueError, match="FX refresh"):
        propose_rebalance(second, {"CASH": 1})
    assert explain_changes(first, second)["reason"] == "stale_fx"


def test_invalid_cache_does_not_block_repair_or_validate_boolean_base(tmp_path, monkeypatch):
    _reference_clock(monkeypatch, "2026-01-06")
    import json
    from io import BytesIO

    service = _cash_portfolio(tmp_path, monkeypatch)
    payload = dict(base="USD", amount=1, date="2026-01-06", rates=dict(CNY=7, HKD=8, EUR=0.9))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(json.dumps(payload).encode()))
    service.store.save_fx_quote(dict(rates={"USD": "0"}, fetched_at="invalid"))
    assert service.refresh()["fx"]["stale"] is False
    payload["amount"] = True
    assert service.refresh()["fx"]["stale"] is True


def test_old_snapshot_without_fx_confirmation_stays_read_only_across_surfaces(tmp_path, monkeypatch, capsys):
    import json
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from cli.commands import parser, portfolio
    from src.api import portfolio_routes
    from src.tools.portfolio_tool import PortfolioSummaryTool

    service = _cash_portfolio(tmp_path, monkeypatch)
    service._fx_fetcher = lambda: (Decimal(7), Decimal(8), "2026-01-06T00:00:00Z")
    legacy = service.refresh()
    sid = legacy["snapshot_id"] = uuid4().hex
    del legacy["fx"]["stale"]
    service.store.save_snapshot(legacy)
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    app = FastAPI()
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    portfolio_routes.register_portfolio_routes(app)
    client = TestClient(app)
    assert client.get("/api/portfolio").json()["snapshot"]["fx"]["stale"] is True
    payload = dict(snapshot_id=sid, target_weights={"CASH": 1})
    response = client.post("/api/portfolio/rebalance", json=payload)
    assert response.status_code == 400 and "FX refresh" in response.json()["detail"]
    monkeypatch.setattr("src.tools.portfolio_tool.PortfolioService", lambda: service)
    answer = json.loads(PortfolioSummaryTool().execute(**payload))
    assert answer["status"] == "error" and "FX refresh" in answer["message"]
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(payload["target_weights"]))
    monkeypatch.setattr(portfolio, "_portfolio_service", lambda: service)
    args = parser.build_parser().parse_args(["portfolio", "rebalance", "--snapshot-id", sid, "--targets", str(targets)])
    assert portfolio._dispatch_portfolio(args) == 1
    assert "stale" not in service.store.get(sid)["fx"]
    capsys.readouterr()
    args = parser.build_parser().parse_args(["portfolio", "accounts", "--snapshot-id", sid])
    assert portfolio._dispatch_portfolio(args) == 0
    cli = json.loads(capsys.readouterr().out)
    api = client.get("/api/portfolio/accounts", params={"snapshot_id": sid}).json()
    agent = json.loads(PortfolioSummaryTool().execute(account_overview=True, snapshot_id=sid))
    for output in (cli, api, agent):
        row = output["accounts"][0]
        assert row["status"] == "error" and row["failure_kind"] == "stale_fx"
        assert all(row[key] is None for key in ("nav", "cash", "invested", "exposure", "cash_breakdown", "risk"))
        assert row["history"][-1]["nav"] is None


@pytest.mark.parametrize(("fetched", "day", "accepted"), [
    ("2026-01-05T15:59:59Z", "2026-01-02", True),
    ("2026-01-05T16:00:00Z", "2026-01-02", False),
    ("2026-01-05T16:00:00Z", "2026-01-05", True),
    ("2026-01-04T16:00:00Z", "2026-01-03", False),
    ("2026-01-01T17:00:00Z", "2025-12-31", True),
    ("2026-04-06T17:00:00Z", "2026-04-02", True),
    ("2026-04-07T14:59:59Z", "2026-04-02", True),
    ("2026-04-07T15:00:00Z", "2026-04-02", False),
    ("2026-04-07T15:00:00Z", "2026-04-08", False),
    ("2026-05-03T15:00:00Z", "2026-04-30", True),
    ("2026-12-27T15:00:00Z", "2026-12-24", True),
    ("2026-12-15T16:30:00Z", "2025-01-02", False),
])
def test_first_reference_follows_publication_calendar(tmp_path, monkeypatch, fetched, day, accepted):
    import json
    from io import BytesIO

    service = _cash_portfolio(tmp_path, monkeypatch)
    payload = dict(base="USD", amount=1, date=day, rates=dict(CNY=7, HKD=8, EUR=0.9))
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(json.dumps(payload).encode()))
    monkeypatch.setattr("src.portfolio.service._now", lambda: fetched)
    if accepted:
        assert service.refresh()["fx"]["stale"] is False
    else:
        with pytest.raises(RuntimeError, match="FX"):
            service.refresh()
        assert service.store.load_fx_quote() is None and service.store.latest() is None


def test_reference_archive_checked_at_capture_without_modifying_original(tmp_path, monkeypatch):
    import json
    from uuid import uuid4
    from src.portfolio.fx import REFERENCE_SOURCE

    service = _cash_portfolio(tmp_path, monkeypatch)
    service._fx_fetcher = lambda: (Decimal(7), Decimal(8), "2026-01-06T17:00:00Z")
    template = service.refresh()
    for day, expected in [("2026-01-06", False), ("2026-01-02", True)]:
        sid = uuid4().hex
        sample = dict(template, snapshot_id=sid, fx=dict(template["fx"], source=REFERENCE_SOURCE, as_of=day))
        service.store.save_snapshot(sample)
        assert service.snapshot_by_id(sid)["fx"]["stale"] is expected
        assert service.history()[-1]["fx_stale"] is expected
        point = service.store.account_history(sample, 1)["test"][0]
        assert (point["nav"] is None) is expected
        row = service.accounts(sid)["accounts"][0]
        assert row["nav"] == point["nav"]
        assert row.get("failure_kind") == ("stale_fx" if expected else None)
        with service.store._connect() as db:
            row = db.execute("SELECT payload FROM portfolio_snapshots WHERE id=?", (sid,)).fetchone()
        assert json.loads(row[0])["fx"]["stale"] is False
    with pytest.raises(ValueError, match="FX refresh"):
        service.rebalance(sid, {"CASH": 1})


def test_duplicate_fx_feed_or_cache_cannot_reprice_holdings(tmp_path, monkeypatch):
    from io import BytesIO

    _reference_clock(monkeypatch, "2026-01-06")
    service = _cash_portfolio(tmp_path, monkeypatch)
    good = b'{"base":"USD","amount":1,"date":"2026-01-06","rates":{"CNY":7,"HKD":8,"EUR":0.9}}'
    ambiguous = good.replace(b'"HKD":8', b'"HKD":8,"HKD":5')
    response = good
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(response))
    original = service.refresh()
    response = ambiguous
    fallback = service.refresh()
    assert fallback["fx"] == {**original["fx"], "stale": True}
    assert fallback["totals"]["usd"] == 100
    with service.store._connect() as db:
        db.execute("""UPDATE portfolio_fx_quotes SET payload='{"rates":{},'||substr(payload,2)""")
    with pytest.raises(RuntimeError, match="FX"):
        service.refresh()
    assert service.store.latest()["snapshot_id"] == fallback["snapshot_id"]
    response = good
    assert service.refresh()["fx"]["stale"] is False
    assert service.store.load_fx_quote()["rates"]["HKD"] == "8"
