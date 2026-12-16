"""Connector configuration precedence must survive shared builder changes."""

import importlib
from dataclasses import asdict

import pytest


@pytest.mark.parametrize(
    ("path", "type_name", "field"),
    [
        ("alpaca.sdk", "AlpacaConfig", "api_key"),
        ("binance.sdk", "BinanceConfig", "api_key"),
        ("dhan.sdk", "DhanConfig", "client_id"),
        ("etoro.client", "EtoroConfig", "api_key"),
        ("futu.sdk", "FutuConfig", "host"),
        ("kis.sdk", "KISConfig", "app_key"),
        ("mt5._client", "MT5Config", "password"),
        ("okx.sdk", "OKXConfig", "api_key"),
        ("shoonya.sdk", "ShoonyaConfig", "user_id"),
        ("tiger.sdk", "TigerConfig", "tiger_id"),
        ("toss.sdk", "TossConfig", "client_id"),
        ("trading212.sdk", "Trading212Config", "api_key"),
        ("upbit.sdk", "UpbitConfig", "access_key"),
        ("zerodha.sdk", "ZerodhaConfig", "api_key"),
    ],
)
def test_saved_settings_profile_and_allowed_call_override_precedence(
    monkeypatch, path, type_name, field
):
    module = importlib.import_module(f"src.trading.connectors.{path}")
    saved = getattr(module, type_name).from_mapping({field: "saved-value"})
    original = asdict(saved)
    monkeypatch.setattr(module, "load_config", lambda: saved)

    assert getattr(module.build_config(), field) == "saved-value"
    assert getattr(module.build_config({field: "profile-value"}), field) == "profile-value"
    config = module.build_config({field: "profile-value"}, {field: "call-value"})
    assert getattr(config, field) == "call-value"
    assert type(config) is type(saved)
    for empty in (None, ""):
        config = module.build_config({field: "profile-value"}, {field: empty})
        assert getattr(config, field) == "profile-value"
    assert getattr(module.build_config({field: None}), field) == "saved-value"
    assert asdict(module.build_config(overrides={"unrecognized": "ignored"})) == original
    assert asdict(saved) == original
