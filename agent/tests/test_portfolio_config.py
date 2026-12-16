from __future__ import annotations

import json
import os

import pytest

from src.portfolio.config import (
    PortfolioSettingsStore,
    eligible_profiles,
    parse_settings,
    source_catalog,
)
from src.trading.connections import ConnectionStore
from src.trading.profiles import profile_by_id
from src.trading.types import TradingProfile


def test_portfolio_settings_round_trip_without_credentials(tmp_path):
    store = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings = store.save(
        {
            "display_currency": "CNY",
            "sources": [
                {
                    "id": "main-stocks",
                    "profile_id": "alpaca-live-sdk-readonly",
                    "label": "Main stocks",
                    "enabled": True,
                    "order": 0,
                    "include_cash": True,
                }
            ],
        }
    )

    assert store.load() == settings
    if os.name == "posix":
        assert (tmp_path / "portfolio.json").stat().st_mode & 0o777 == 0o600
    payload = json.loads((tmp_path / "portfolio.json").read_text(encoding="utf-8"))
    assert "api_key" not in json.dumps(payload)
    assert "profile_id" not in json.dumps(payload)
    assert source_catalog(settings, store.connection_store)[0].keys() >= {
        "connection_id",
        "readonly",
        "selected",
    }


def test_portfolio_settings_reject_trade_profiles():
    connections = ConnectionStore()
    with pytest.raises(ValueError, match="eligible for read-only"):
        parse_settings(
            {
                "display_currency": "USD",
                "sources": [
                    {
                        "id": "unsafe",
                        "profile_id": "binance-live-trade",
                        "label": "Unsafe",
                    }
                ],
            },
            connections,
        )


def test_new_install_starts_with_no_selected_sources(tmp_path):
    store = PortfolioSettingsStore(tmp_path / "portfolio.json")
    assert store.load().sources == ()


def test_a_discovery_only_profile_cannot_back_a_portfolio_source(
    monkeypatch, tmp_path
):
    """Tool discovery is not a holdings read, so such a profile is not eligible.

    A remote profile can be read-only yet expose discovery and no holdings
    reads. Accepting it would create a source that fails on every refresh.
    """
    profile = TradingProfile(
        id="discovery-only-test",
        connector="test",
        label="Discovery only",
        environment="live",
        transport="remote_mcp",
        capabilities=("mcp.read.discovery",),
        readonly=True,
        config={"server": "test"},
    )
    original_profile_by_id = profile_by_id

    def lookup(profile_id):
        return profile if profile_id == profile.id else original_profile_by_id(profile_id)

    monkeypatch.setattr("src.portfolio.config.profile_by_id", lookup)
    monkeypatch.setattr("src.trading.connections.profile_by_id", lookup)
    assert profile.readonly is True
    assert profile.capabilities == ("mcp.read.discovery",)
    assert profile not in eligible_profiles()
    assert all(
        {"account.read", "positions.read"}.issubset(item.capabilities)
        and item.readonly
        for item in eligible_profiles()
    )

    with pytest.raises(ValueError, match="not eligible for read-only"):
        parse_settings(
            {
                "display_currency": "USD",
                "sources": [
                    {
                        "id": "discovery-only",
                        "profile_id": profile.id,
                        "label": "Discovery only",
                    }
                ],
            },
            ConnectionStore(tmp_path / "connections.json"),
        )


def test_local_order_simulators_do_not_certify_paper_balances():
    from src.trading.profiles import BUILTIN_PROFILES

    simulated = {p.connector for p in BUILTIN_PROFILES if p.local_orders}
    assert simulated == {"dhan", "longbridge", "shoonya", "upbit", "zerodha"}
    for profile in BUILTIN_PROFILES:
        ambiguous = profile.environment == "paper" and profile.connector in simulated
        assert profile.to_dict()["paper_reads_unverified"] is ambiguous
        if ambiguous:
            assert profile not in eligible_profiles()
    assert profile_by_id("alpaca-paper-sdk") in eligible_profiles()
    assert profile_by_id("longbridge-live-sdk-readonly") in eligible_profiles()


@pytest.mark.parametrize("broker", ["dhan", "longbridge", "shoonya", "upbit", "zerodha"])
def test_ambiguous_paper_source_is_retained_disabled_on_load(tmp_path, broker):
    store = PortfolioSettingsStore(tmp_path / "portfolio.json")
    registry = store.connection_store
    registry.ensure("old", f"{broker}-paper-sdk", "Saved account")
    registry.ensure("other", "alpaca-paper-sdk", "Sandbox")
    payload = {"sources": [{"connection_id": "old"}, {"connection_id": "other"}]}
    store.path.write_text(json.dumps(payload))
    settings = store.load()
    assert [s.enabled for s in settings.sources] == [False, True]
    assert json.loads(store.path.read_text()) == payload
    archived = next(r for r in source_catalog(settings, registry) if r["connection_id"] == "old")
    assert archived["paper_reads_unverified"] and not archived["portfolio_eligible"]
    assert store.save(settings) == settings
    with pytest.raises(ValueError, match="real balances"):
        store.save(payload)
    assert store.load() == settings
    remaining = store.save({"sources": payload["sources"][1:]})
    assert [r["connection_id"] for r in source_catalog(remaining, registry)] == ["other"]


@pytest.mark.parametrize("broker", ["dhan", "shoonya", "zerodha", "openalgo", "mstock"])
def test_margin_books_keep_read_access_without_portfolio_equity(tmp_path, monkeypatch, broker):
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.portfolio_routes import register_portfolio_routes
    from src.portfolio.compatibility import current_account_valuation
    from src.portfolio.normalization import account_total_usd
    from src.trading.connections import is_readonly_connection_profile

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    kind = "rest" if broker in {"openalgo", "mstock"} else "sdk"
    profile = profile_by_id(f"{broker}-live-{kind}-readonly")
    assert is_readonly_connection_profile(profile) and profile not in eligible_profiles()
    assert "positions.read" in profile.capabilities
    store = PortfolioSettingsStore()
    store.connection_store.ensure("old", profile.id, "Old")
    payload = {"display_currency": "INR", "sources": [{"connection_id": "old", "label": "Old"}]}
    store.path.write_text(json.dumps(payload))
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app, client=("127.0.0.1", 50000))
    path = "/api/portfolio/settings"
    data = client.get(path).json()
    assert data["settings"]["sources"][0]["enabled"] is False
    assert data["catalog"][0]["margin_limits_only"] and not data["catalog"][0]["portfolio_eligible"]
    assert json.loads(store.path.read_text()) == payload
    rejected = client.put(path, json=payload)
    assert rejected.status_code == 400 and "margin limits" in rejected.json()["detail"]
    assert client.put(path, json=data["settings"]).is_success
    assert client.put(path, json={"display_currency": "INR", "sources": []}).json()["catalog"] == []
    assert store.connection_store.get("old").profile_id == profile.id
    assert not current_account_valuation({"broker": broker, "status": "ok"})
    with pytest.raises(ValueError, match="Margin limits"):
        account_total_usd(broker, {"account": {"currency": "INR", "cash": 500}},
                          {"INR": Decimal(80)}, fallback=Decimal(100))
