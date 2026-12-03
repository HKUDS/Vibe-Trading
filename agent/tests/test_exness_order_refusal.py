"""Exness order refusal: place and cancel never reach the broker.

The Exness Trader API has no paper environment and no runtime demo/real
discriminator, so the connector is read-only. These tests pin that refusal at
both public layers — ``service.place_order`` / ``service.cancel_order`` and the
connector's own ``sdk`` entry points — against a fake transport that records
every request. A refusal that happened after any broker request (even a GET
snapshot) would fail here.
"""

from __future__ import annotations

import dataclasses
from contextlib import nullcontext
from typing import Any

import pytest

from src.live import registry
from src.live import sdk_order_gate as gate
from src.live.classification import ToolClass
from src.live.mandate.model import AssetClass, ConsentMeta, HardCaps, InstrumentType, Mandate, UniverseConstraint
from src.trading import profiles, service
from src.trading.connectors.exness import _client, _market
from src.trading.connectors.exness import sdk as exness_sdk
from src.trading.connectors.exness._client import ExnessAPIError, ExnessClient
from tests.exness_fakes import ACCOUNT, FakeResponse, FakeTransport, discovery_route, make_config

pytestmark = pytest.mark.unit

_READONLY = "exness-live-api-readonly"
_TRADING = f"/v1/trading/accounts/{ACCOUNT}"
_ORDER_ID = "1001"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(_client, "get_runtime_root", lambda: tmp_path)
    _client.reset_access_point_cache()
    _market.reset_caches()
    _client.save_config(make_config())
    yield
    _client.set_client_factory(None)
    _market.reset_caches()


def _install() -> FakeTransport:
    """Fake broker where id 1001 is an OPEN POSITION and there is no pending order.

    That is exactly the shape where a cancel used to fall through from "no
    pending order" to closing the position. Every write route is present so a
    leaked write would succeed — and be recorded — instead of erroring out.
    """
    transport = FakeTransport({
        **discovery_route(),
        ("GET", f"{_TRADING}/snapshot"): FakeResponse(200, {
            "orders": [],
            "positions": [{"position_id": _ORDER_ID, "instrument": "EURUSD", "direction": "buy", "volume": "0.10"}],
            "account_state": {"balance": "10000", "equity": "10000", "used_margin": "0"}}),
        ("POST", f"{_TRADING}/positions"): FakeResponse(202, {"operation_id": "77"}),
        ("POST", f"{_TRADING}/orders"): FakeResponse(202, {"operation_id": "78"}),
        ("DELETE", f"{_TRADING}/orders/{_ORDER_ID}"): FakeResponse(202, {"operation_id": "79"}),
        ("DELETE", f"{_TRADING}/positions/{_ORDER_ID}"): FakeResponse(202, {"operation_id": "80"}),
    })
    _client.set_client_factory(lambda cfg: ExnessClient(cfg, transport=transport))
    return transport


def _mandate() -> Mandate:
    return Mandate(
        schema_version=1,
        hard_caps=HardCaps(
            account_funding_usd=1_000_000.0,
            max_order_notional_usd=1_000_000.0,
            max_total_exposure_usd=1_000_000.0,
            max_leverage=2.0,
            allowed_instruments=(InstrumentType.FOREX,),
            max_trades_per_day=100,
        ),
        universe=UniverseConstraint(
            asset_classes=(AssetClass.FOREX,),
            min_market_cap_usd=None,
            min_avg_daily_volume_usd=None,
            exclude_symbols=(),
        ),
        consent=ConsentMeta(
            created_at="2026-01-01T00:00:00+00:00",
            consent_token_sha256="deadbeef",
            broker="exness",
            account_ref="acct-1",
            expires_at="2999-01-01T00:00:00+00:00",
        ),
    )


def _patch_gate(monkeypatch: pytest.MonkeyPatch, *, mandate: Mandate | None, halted: bool) -> None:
    monkeypatch.setattr(gate, "load_mandate", lambda broker: mandate)
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: halted)
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: {"audited": True})
    monkeypatch.setattr(gate, "read_daily_count", lambda broker: 0)
    monkeypatch.setattr(gate, "increment_daily_count", lambda broker: 1)
    monkeypatch.setattr(gate, "daily_order_lock", lambda broker: nullcontext())


# --- connector level ------------------------------------------------------------------


@pytest.mark.parametrize("config", [None, "configured"])
def test_sdk_place_order_refuses_before_any_request(monkeypatch: pytest.MonkeyPatch, config: Any) -> None:
    transport = _install()
    monkeypatch.setattr(_client, "load_config", lambda: pytest.fail("refusal must not load config"))
    cfg = make_config() if config else None
    with pytest.raises(ExnessAPIError, match="disabled"):
        exness_sdk.place_order(cfg, symbol="EURUSD", side="buy", quantity=0.1)
    assert transport.calls == []


@pytest.mark.parametrize("config", [None, "configured"])
def test_sdk_cancel_order_refuses_before_any_request(monkeypatch: pytest.MonkeyPatch, config: Any) -> None:
    transport = _install()
    monkeypatch.setattr(_client, "load_config", lambda: pytest.fail("refusal must not load config"))
    cfg = make_config() if config else None
    with pytest.raises(ExnessAPIError, match="disabled"):
        exness_sdk.cancel_order(cfg, _ORDER_ID, symbol="EURUSD")
    assert transport.calls == []


def test_cancel_of_an_id_held_by_an_open_position_never_closes_it() -> None:
    # Regression: cancel used to fall through from "no pending order 1001" to
    # closing open position 1001. A cancel request must never liquidate.
    transport = _install()
    with pytest.raises(ExnessAPIError):
        exness_sdk.cancel_order(make_config(), _ORDER_ID)
    assert transport.targets("DELETE") == []
    assert transport.calls == []


def test_sdk_exposes_no_other_write_entry_point() -> None:
    for name in ("close_position", "modify_order", "quantity_notional_usd"):
        assert not hasattr(exness_sdk, name), name


# --- service level ----------------------------------------------------------------------


@pytest.mark.parametrize("halted", [False, True])
def test_service_place_order_is_refused_before_any_request(monkeypatch: pytest.MonkeyPatch, halted: bool) -> None:
    _patch_gate(monkeypatch, mandate=_mandate(), halted=halted)
    transport = _install()
    result = service.place_order("EURUSD", _READONLY, side="buy", quantity=0.1)
    assert result["status"] == "error"
    assert "orders.place" in result["error"]
    assert transport.calls == []


@pytest.mark.parametrize("halted", [False, True])
def test_service_cancel_order_is_refused_before_any_request(monkeypatch: pytest.MonkeyPatch, halted: bool) -> None:
    # Replaces the old "cancel stays available while halted" success case: with
    # no write-enabled profile, the public cancel entry refuses, halted or not.
    _patch_gate(monkeypatch, mandate=None, halted=halted)
    transport = _install()
    result = service.cancel_order(_ORDER_ID, _READONLY)
    assert result["status"] == "error"
    assert "orders.cancel" in result["error"]
    assert transport.calls == []


def test_removed_trade_profile_id_is_unknown() -> None:
    with pytest.raises(ValueError):
        profiles.profile_by_id("exness-live-api-trade")


@pytest.mark.parametrize("operation", ["place_order", "cancel_order"])
def test_write_enabled_profile_still_stops_at_the_connector(monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    # Defense in depth: even if a write-enabled Exness profile were registered,
    # the live gate reaches the connector, which refuses before any request.
    readonly = profiles.profile_by_id(_READONLY)
    writable = dataclasses.replace(
        readonly, id="exness-hypothetical-trade", readonly=False,
        capabilities=readonly.capabilities + ("orders.place.requires_mandate",),
    )
    monkeypatch.setattr(service, "profile_by_id", lambda _pid=None: writable)
    _patch_gate(monkeypatch, mandate=_mandate(), halted=False)
    # Let the mandate admit the order so the gate actually hands it to the connector.
    monkeypatch.setattr(gate, "_normalize_notional", lambda intent, *_a, **_k: intent)
    monkeypatch.setattr(gate, "check_mandate", lambda *_a, **_k: None)
    reached: list[str] = []
    real = getattr(exness_sdk, operation)

    def _spy(*args: Any, **kwargs: Any) -> Any:
        reached.append(operation)
        return real(*args, **kwargs)

    monkeypatch.setattr(exness_sdk, operation, _spy)
    transport = _install()
    if operation == "place_order":
        result = service.place_order("EURUSD", writable.id, side="buy", quantity=0.01)
    else:
        result = service.cancel_order(_ORDER_ID, writable.id)
    assert reached == [operation], result
    assert result["status"] == "error"
    assert "disabled" in result["error"]
    assert [c for c in transport.calls if c["method"] != "GET"] == []
    assert transport.targets("DELETE") == []


# --- registration -----------------------------------------------------------------------


def test_only_the_readonly_profile_is_registered() -> None:
    exness = {p.id: p for p in profiles.list_profiles() if p.connector == "exness"}
    assert set(exness) == {_READONLY}
    profile = exness[_READONLY]
    assert profile.readonly is True
    assert profile.environment == "live" and profile.transport == "broker_sdk"
    assert not any(cap.startswith("orders.place") for cap in profile.capabilities)


def test_curated_map_pins_order_entries_write_and_unknown_ops_fail_closed() -> None:
    curated = registry._BROKER_CURATED_MAPS["exness"]
    assert curated["place_order"] is ToolClass.WRITE
    assert curated["cancel_order"] is ToolClass.WRITE
    assert curated["getTradingStateSnapshot"] is ToolClass.READ
    assert "someFutureOperation" not in curated


def test_service_resolves_exness_sdk_module_with_profile_only_override() -> None:
    module = service._sdk_module("exness")
    assert module is exness_sdk
    assert service._allowed_override_keys(module) == frozenset({"profile"})
