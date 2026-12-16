"""Local order intent preservation, no broker requests."""

import pytest

from src.trading.evidence import capability_evidence
from src.trading.order_terms import order_terms_error


@pytest.mark.parametrize("price", [None, -1, 0, True, float("nan"), float("inf")])
def test_price_bound(price):
    assert "limit_price" in order_terms_error("etoro", "live", "limit", price, "ioc")


def test_explicit_terms_do_not_leak_between_profiles():
    assert order_terms_error("tiger", "paper", "limit", 5, "gtc")
    assert not order_terms_error("tiger", "live", "limit", 5, "gtc")
    assert order_terms_error("binance", "live", "market", 5, "day")
    assert order_terms_error("futu", "live", "limit", 5, "gtc")
    assert order_terms_error("mt5", "paper", "limit", 5, "ioc")
    profiles = capability_evidence()
    mapped = {p["profile_id"]: op["limit_time_in_force"] for p in profiles
              for op in p["operations"] if "limit_time_in_force" in op}
    assert mapped["binance-live-trade"] == ["gtc", "ioc", "fok"]
    assert mapped["etoro-live-trade"] == ["ioc"]
    assert all(p["profile_id"] not in mapped for p in profiles if p["readonly"])


@pytest.mark.parametrize("field", ["limit_price", "quantity", "notional"])
def test_tool_rejects_boolean_sizes_and_prices(monkeypatch, field):
    import json
    from src.tools import trading_connector_tool as tool

    monkeypatch.setattr(tool, "place_order", lambda *a, **kw: pytest.fail("unexpected submit"))
    data = dict(symbol="AAPL", connection="alpaca-paper-trade", side="buy", order_type="limit",
                quantity=1, limit_price=10)
    data[field] = True
    result = json.loads(tool.TradingPlaceOrderTool().execute(**data))
    assert result["status"] == "error" and field in result["error"]


@pytest.mark.parametrize("broker,client,symbol", [
    ("alpaca", "_trading_client", "AAPL"),
    ("tiger", "_trade_client", "AAPL"),
    ("futu", "_trade_ctx", "US.AAPL"),
    ("okx", "_trade_client", "BTC-USDT"),
    ("binance", "_exchange", "BTC-USDT"),
    ("etoro", None, "AAPL"),
])
@pytest.mark.parametrize("action", ["place", "cancel"])
def test_live_readonly_adapter_refuses_before_sdk(monkeypatch, broker, client, symbol, action):
    from dataclasses import replace
    from src.trading import service
    from src.trading.connectors.etoro import trading

    def forbidden(*args, **kwargs):
        pytest.fail("read-only configuration reached the broker client")

    module = service._sdk_module(broker)
    if client:
        monkeypatch.setattr(module, client, forbidden)
    else:
        monkeypatch.setattr(trading, "make_client", forbidden)
        monkeypatch.setattr(trading, "resolve_instrument_id", forbidden)
    profile = service.profile_by_id(f"{broker}-live-sdk-readonly")
    cfg = service._sdk_config(profile, module, {})
    assert cfg.profile == "live-readonly"
    for config in (cfg, replace(cfg, readonly=False)):
        if action == "cancel":
            result = module.cancel_order(config, "123", symbol=symbol)
        else:
            result = module.place_order(config, symbol=symbol, side="buy", quantity=1)
        assert result["status"] == "error" and result.get("error_code") == "readonly_profile"


@pytest.mark.parametrize("operation,kwargs", [
    ("close_position", {"position_id": 1, "instrument_id": 2}),
    ("edit_position_stops", {"position_id": 1, "stop_loss": 100}),
    ("cancel_close_order", {"order_id": "123"}),
    ("copy_start_or_adjust", {"parent_cid": 1, "amount": 20, "reference_id": "ref"}),
    ("copy_close", {"mirror_id": 1}),
])
def test_etoro_extended_writes_require_a_trading_profile(monkeypatch, operation, kwargs):
    from src.trading.connectors.etoro import copy_trading, sdk, trading

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected eToro request")

    for module in (trading, copy_trading):
        monkeypatch.setattr(module, "make_client", forbidden)
    cfg = sdk.EtoroConfig(profile="live-readonly", readonly=False)
    result = getattr(sdk, operation)(cfg, **kwargs)
    assert result.get("error_code") == "readonly_profile"
    if operation in {"edit_position_stops", "cancel_close_order"}:
        result = getattr(sdk, operation)(sdk.EtoroConfig(profile="live"), **kwargs)
        assert result.get("error_code") == "paper_only"
