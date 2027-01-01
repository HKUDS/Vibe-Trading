"""Fractional ETF sector exposure preserves full-account cash and dated evidence."""

import json
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from src.portfolio.review_active import Risk, setup, from_market
from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


def case(**overrides):
    sector = dict(kind="equity_etf", as_of="2026-12-23", available_at="2026-12-24T19:00Z",
                  source="Dated issuer test input", weights={"Technology": .3, "Energy": .7})
    sector.update(overrides)
    data = dict(benchmark="SPY", as_of="2026-12-24", source="Selected benchmark",
                weights={"US:SPY": 1.0}, sectors={"US:AAPL": "Technology"},
                sector_weights={"US:SPY": sector}, sector_cap=1.0, tracking_cap=1.0,
                window=[dict(day=day, returns={"US:AAPL": a, "US:SPY": b}) for day, a, b in
                        (("2026-12-21", -.01, -.005), ("2026-12-22", .02, .01), ("2026-12-23", .01, .005))])
    return Risk.model_validate_json(json.dumps(data))


def evaluate(risk, **kw):
    *_, assess = setup(risk, {"US:AAPL": .2, "US:SPY": .5, "CASH": .3}, "2026-12-24",
                       cutoff="2026-12-24T21:00Z", **kw)
    return assess({"US:AAPL": .2, "US:SPY": .5, "CASH": .3})


def test_etf_uses_fractional_industries_and_external_cash_is_not_a_stock_sector():
    result = evaluate(case(), kinds={"US:AAPL": "stock", "US:SPY": "etf"})
    assert result["active_sector"] == pytest.approx({"Technology": .05, "Energy": -.35})
    assert "CASH" not in result["active_sector"]
    assert result["cash_sector_exposure"] == 0
    assert result["sector_evidence"]["US:SPY"]["as_of"] == "2026-12-23"
    assert result["eligible"]


def test_declared_etf_cash_stays_outside_industry_exposure():
    result = evaluate(case(weights={"Technology": .3, "Energy": .5}, cash=.2))
    assert result["active_sector"] == pytest.approx({"Technology": .05, "Energy": -.25})
    assert result["sector_evidence"]["US:SPY"]["cash"] == .2


def test_etf_cannot_enter_through_a_single_stock_industry_or_mislabeled_evidence():
    risk = case()
    risk.sector_weights.clear()
    risk.sectors["US:SPY"] = "Technology"
    with pytest.raises(ValueError, match="not one stock industry"):
        evaluate(risk, kinds={"US:AAPL": "stock", "US:SPY": "etf"})
    with pytest.raises(ValueError, match="kind disagrees"):
        evaluate(case(kind="equity"), kinds={"US:SPY": "etf"})


@pytest.mark.parametrize("change,reason", [
    (dict(available_at="2026-12-24T22:00Z"), "unavailable"),
    (dict(as_of="2026-12-25", available_at="2026-12-25T19:00Z"), "unavailable"),
    (dict(weights={"Technology": .3, "Energy": .6}), "coverage incomplete"),
    (dict(weights={"Technology": .3, "Energy": .6}, unknown=.1), "coverage incomplete"),
    (dict(kind="derivative"), "cannot be assigned"),
    (dict(kind="cash"), "cannot be assigned"),
])
def test_sector_date_unknown_and_non_equity_data_cannot_turn_into_a_verified_limit(change, reason):
    with pytest.raises(ValueError, match=reason):
        evaluate(case(**change))
    with pytest.raises(ValueError, match="cannot be assigned"):
        evaluate(case(), kinds={"US:SPY": "contract"})


def test_receipt_bridge_preserves_full_common_returns_and_rejects_missing_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    root = tmp_path / "runs" / "risk"
    root.mkdir(parents=True)
    roots = FileRoots.from_config(get_env_config().api)
    days = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"]
    symbols = ("AAPL.US", "SPY.US")
    payload = {s: [dict(trade_date=day+"T00:00:00", close=100+i) for i, day in enumerate(days)] for s in symbols}
    payload["_provenance"] = {s: dict(source="fixture", adjustment="raw", quote_currency="USD",
                                     timestamp_basis="session_date") for s in symbols}

    def save():
        raw = json.dumps(payload).encode()
        ref = sha256(raw).hexdigest()
        p = root / "tool-results" / ref / "result.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        return ref

    data = case().model_dump(mode="json", exclude={"window", "returns_source", "returns_available_at", "returns_as_of"})
    data.update(market_result=save())
    result = from_market(data, {"US:AAPL": .2, "US:SPY": .5, "CASH": .3}, str(root), roots)
    assert len(result["window"]) == 4 and result["window"][0]["returns"]["US:AAPL"] == pytest.approx(.01)
    assert result["returns_as_of"] == "2026-12-23T21:00:00+00:00"
    assert data["market_result"] in result["returns_source"]
    budget = from_market(data, None, str(root), roots)
    assert budget["window"] == result["window"]
    later = datetime.now(UTC).isoformat()
    parsed = Risk.model_validate_json(json.dumps(result))
    *_, assess = setup(parsed, {"US:AAPL": .2, "US:SPY": .5, "CASH": .3}, "2026-12-26", cutoff=later)
    assert assess({"US:AAPL": .2, "US:SPY": .5, "CASH": .3})["return_observations"] == 4
    payload["SPY.US"].pop(1)
    data["market_result"] = save()
    with pytest.raises(ValueError, match="at least four|missing sessions"):
        from_market(data, {"US:AAPL": .2, "US:SPY": .5}, str(root), roots)
