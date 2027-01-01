"""Futu's market-prefixed codes must reach the risk x-ray and merge across brokers."""

from __future__ import annotations

import pytest

from src.portfolio.normalization import listing_symbol, normalize_position
from src.portfolio.service import PortfolioService


def _futu(code: str, market: str, currency: str) -> dict:
    position = normalize_position(
        "futu",
        {"code": code, "qty": 10, "market_val": 1000, "average_cost": 90,
         "market": market, "currency": currency},
    )
    position.update(priced=True, market_value_usd=1000, broker="futu")
    return position


def test_futu_prefixed_codes_are_risk_xray_symbols() -> None:
    args = PortfolioService._risk_xray_args(
        [_futu("HK.00700", "HK", "HKD"), _futu("US.AAPL", "US", "USD")]
    )
    assert sorted(args["symbols"]) == ["00700.HK", "AAPL.US"]


def test_futu_and_suffix_form_holdings_merge() -> None:
    longbridge = {"symbol": "700.HK", "currency": "HKD", "market": "HK", "broker": "longbridge",
                  "asset_type": "stock", "market_value_usd": 500}
    ibkr = {"symbol": "AAPL", "currency": "USD", "market": "US", "broker": "ibkr",
            "asset_type": "stock", "market_value_usd": 300}
    rows = PortfolioService._combine_holdings(
        [_futu("HK.00700", "HK", "HKD"), longbridge, _futu("US.AAPL", "US", "USD"), ibkr]
    )
    by_id = {row["canonical_id"]: row for row in rows}
    assert set(by_id) == {"HK:700", "US:AAPL"}
    assert by_id["HK:700"]["duplicate_across_brokers"] is True
    assert by_id["HK:700"]["brokers"] == ["futu", "longbridge"]
    assert by_id["US:AAPL"]["brokers"] == ["futu", "ibkr"]



def test_suffix_form_symbols_still_route_to_the_risk_xray() -> None:
    position = {"symbol": "700.HK", "currency": "HKD", "market": "HK", "priced": True,
                "market_value_usd": 1000, "asset_type": "stock"}
    assert PortfolioService._risk_xray_symbol(position) == "700.HK"


@pytest.mark.parametrize("code,expected", [
    (" US.BRK.B ", "BRK.B.US"), ("sh.600519", "600519.SH"),
    ("SZ.000001", "000001.SZ"), ("BJ.920002", "920002.BJ"),
])
def test_prefix_conversion_preserves_share_classes_and_venues(code, expected):
    assert PortfolioService._risk_xray_symbol({"symbol": code}) == expected


def test_futu_whitespace_does_not_split_the_same_holding():
    rows = PortfolioService._combine_holdings([
        _futu(" US.AAPL ", "US", "USD"), _futu("AAPL.US", "US", "USD"),
    ])
    assert len(rows) == 1
    assert rows[0]["market_value_usd"] == 2000.0


def test_dual_listings_stay_separate_and_hk_aliases_share_one_weight():
    positions = [
        _futu("TD", "NYSE", "USD"), _futu("TD", "TSX", "CAD"),
        _futu("TD.TO", "SMART", "CAD"), _futu("HK.00700", "HK", "HKD"),
        _futu("700.HK", "SEHK", "HKD"),
    ]
    rows = PortfolioService._combine_holdings(positions)
    assert {r["canonical_id"]: r["market_value_usd"] for r in rows} == {
        "US:TD": 1000, "TO:TD": 2000, "HK:700": 2000,
    }
    assert PortfolioService._risk_xray_args(positions)["weights"] == {
        "TD.US": 0.2, "TD.TO": 0.4, "00700.HK": 0.4,
    }


@pytest.mark.parametrize("symbol,market,currency", [
    ("TD.TO", "NYSE", "CAD"), ("TD.TO", "TSX", "USD"),
    ("TD", "SGX", "USD"), ("TD", "SMART", "CAD"),
])
def test_unknown_or_conflicting_listing_does_not_enter_us_basket(symbol, market, currency):
    row = _futu(symbol, market, currency)
    assert PortfolioService._risk_xray_symbol(row) is None
    assert PortfolioService._combine_holdings([row])[0]["canonical_id"].startswith("UNRESOLVED:")


def test_stockholm_listing_suffix_and_currency_conflict() -> None:
    bare = normalize_position(
        "sample",
        {"symbol": "VOLV-B", "market": "ST", "currency": "SEK", "quantity": 10},
    )
    suffixed = normalize_position(
        "sample",
        {"symbol": "VOLV-B.ST", "market": "ST", "currency": "SEK", "quantity": 10},
    )
    suffixed_smart = normalize_position(
        "sample",
        {"symbol": "VOLV-B.ST", "market": "SMART", "currency": "SEK", "quantity": 10},
    )
    conflicting_bare = normalize_position(
        "sample",
        {"symbol": "VOLV-B", "market": "ST", "currency": "EUR", "quantity": 10},
    )
    conflicting_suffixed = normalize_position(
        "sample",
        {"symbol": "VOLV-B.ST", "market": "ST", "currency": "USD", "quantity": 10},
    )

    assert listing_symbol(bare) == "VOLV-B.ST"
    assert suffixed["symbol"] == "VOLV-B.ST"
    assert listing_symbol(suffixed) == "VOLV-B.ST"
    assert listing_symbol(suffixed_smart) == "VOLV-B.ST"
    assert listing_symbol(conflicting_bare) is None
    assert listing_symbol(conflicting_suffixed) is None


def test_legacy_merged_snapshot_is_preserved_but_cannot_drive_allocation(tmp_path, monkeypatch):
    from decimal import Decimal

    from src.portfolio.fx import FxQuote

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    service = PortfolioService(
        get_account=lambda p: {"account": "U123", "summary": [
            {"tag": "NetLiquidation", "currency": "USD", "value": 200},
        ]},
        get_positions=lambda p: {"account": "U123", "positions": [
            {"sec_type": "STK", "exchange": market, "currency": currency,
             "symbol": "TD", "position": 1, "market_price": price}
            for market, currency, price in [("NYSE", "USD", 100), ("TSX", "CAD", 130)]
        ]},
        fx_fetcher=lambda: FxQuote(
            {"USD": Decimal(1), "CAD": Decimal("1.3"), "CNY": Decimal(7), "HKD": Decimal(8)},
            "2026-12-01T00:00:00+00:00",
        ),
    )
    service.settings_store.connection_store.ensure("stocks", "ibkr-live-local-readonly", "Stocks")
    service.settings_store.save({"sources": [{"connection_id": "stocks", "label": "Stocks"}]})
    snap = service.refresh()
    assert snap["complete"]
    targets = {"US:TD": 0.6, "TO:TD": 0.4}
    proposal = service.rebalance(snap["snapshot_id"], targets)
    assert {r["canonical_id"]: r["change_value"] for r in proposal["rows"]} == {
        "US:TD": 20, "TO:TD": -20, "CASH": 0,
    }
    legacy = {**snap, "snapshot_id": "legacy", "combined_holdings": [
        {**snap["combined_holdings"][0], "market_value_usd": 200},
    ]}
    service.store.save_snapshot(legacy)
    assert service.snapshot_by_id("legacy")["combined_holdings"] == legacy["combined_holdings"]
    assert service.latest()["snapshot_id"] == "legacy"
    assert service.latest()["combined_holdings"] == snap["combined_holdings"]
    assert service.analysis_context("legacy")["risk_xray_args"]["weights"] == {
        "TD.US": 0.5, "TD.TO": 0.5,
    }
    with pytest.raises(ValueError, match="Refresh"):
        service.rebalance("legacy", {"US:TD": 1})
