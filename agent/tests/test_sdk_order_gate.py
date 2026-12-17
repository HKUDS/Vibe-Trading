"""Tests for the direct-SDK live order gate + service order routing (Layer B/C).

The gate is the red-line code: live orders must pass mandate + kill-switch +
fail-closed pre-trade checks before any broker call. These tests use a fake
connector module + a stubbed mandate/halt so they need no broker SDK.
"""

from __future__ import annotations

import json
import sys
import threading
from contextlib import nullcontext
from dataclasses import replace
from types import ModuleType, SimpleNamespace

import pytest

import src.live.paths as live_paths
from src.config.accessor import reset_env_config
from src.live import audit as live_audit
from src.live import halt as live_halt
from src.live import pending_action as pending_state
from src.live import sdk_order_gate as gate
from src.live.daily_count import read_daily_count
from src.live.enforcement import OrderIntent
from src.live.pending_action import load_pending_action, pending_action_path
from src.live.mandate.model import (
    AssetClass,
    ConsentMeta,
    HardCaps,
    InstrumentType,
    Mandate,
    UniverseConstraint,
)
from src.trading import service
from src.trading.connectors.alpaca import sdk as alpaca_sdk
from src.trading.connectors.longbridge import credentials as lb_credentials
from tests.module_os_helpers import patch_module_os

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_longbridge_credentials(monkeypatch, tmp_path):
    """Never let Longbridge cases consume workstation env/file credentials."""
    for env_name in (
        "LONGBRIDGE_APP_KEY",
        "LONGBRIDGE_APP_SECRET",
        "LONGBRIDGE_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(env_name, raising=False)
    reset_env_config()
    monkeypatch.setattr(lb_credentials, "get_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(live_paths, "get_runtime_root", lambda: tmp_path)


class _FakeConnector:
    """Minimal connector module stand-in capturing place_order calls."""

    def __init__(self, *, positions=None, balance=None, quote_last=100.0):
        self.placed: list[dict] = []
        self.lookups: list[str] = []
        self.lookup_result: dict | BaseException = {"status": "error", "error": "not found"}
        self._positions = positions if positions is not None else {"status": "ok", "positions": []}
        self._balance = balance if balance is not None else {
            "status": "ok", "is_paper": False,
            "account": {"account_number": "acct-1", "status": "ACTIVE", "currency": "USD",
                        "trading_blocked": False, "account_blocked": False, "trade_suspended_by_user": False},
        }
        self._quote_last = quote_last

    def place_order(self, config, **kwargs):
        self.placed.append(kwargs)
        if "client_order_id" not in kwargs:
            return {"status": "ok", "order_id": "OID-1", **kwargs}
        receipt = _exact_order(load_pending_action("alpaca"), broker_order_id="OID-1")
        return {"status": "ok", "order_id": "OID-1", **kwargs, "order_evidence": receipt["order"]}

    def get_open_orders(self, config):
        return {"status": "ok", "is_paper": False, "account": "acct-1", "open_orders": []}

    def get_positions(self, config):
        return {"is_paper": False, **self._positions}

    def get_account_snapshot(self, config):
        return self._balance

    def get_quote(self, symbol, *, config=None):
        return {"status": "ok", "symbol": symbol, "quote": {"last": self._quote_last}}

    def get_order_by_client_order_id(self, config, *, client_order_id):
        self.lookups.append(client_order_id)
        if isinstance(self.lookup_result, BaseException):
            raise self.lookup_result
        return self.lookup_result


class _LostResponseConnector(_FakeConnector):
    def place_order(self, config, **kwargs):
        self.placed.append(kwargs)
        raise TimeoutError("response lost")


def _mandate(
    *,
    max_order=1_000_000.0,
    max_trades=100,
    assets=(AssetClass.US_EQUITY,),
    instruments=(InstrumentType.EQUITY,),
):
    return Mandate(
        schema_version=1,
        hard_caps=HardCaps(
            account_funding_usd=1_000_000.0,
            max_order_notional_usd=max_order,
            max_total_exposure_usd=1_000_000.0,
            max_leverage=2.0,
            allowed_instruments=tuple(instruments),
            max_trades_per_day=max_trades,
        ),
        universe=UniverseConstraint(
            asset_classes=tuple(assets),
            min_market_cap_usd=None,
            min_avg_daily_volume_usd=None,
            allowed_symbols=("AAPL", "US.AAPL", "BTC-USDT", "5.HK", "700.HK"),
            exclude_symbols=(),
        ),
        consent=ConsentMeta(
            created_at="2026-01-01T00:00:00+00:00",
            consent_token_sha256="deadbeef",
            broker="alpaca",
            account_ref="acct-1",
            expires_at="2999-01-01T00:00:00+00:00",
        ),
    )


def _patch_gate(monkeypatch, *, mandate, halted=False):
    monkeypatch.setattr(gate, "load_mandate", lambda broker: mandate)
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: halted)
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: {"audited": True})
    monkeypatch.setattr(gate, "read_daily_count", lambda broker: 0)
    monkeypatch.setattr(gate, "increment_daily_count", lambda broker, action_id=None: 1)
    monkeypatch.setattr(gate, "daily_order_lock", lambda broker: nullcontext())


def _intent(notional=500.0, qty=None, asset=AssetClass.US_EQUITY):
    return OrderIntent(
        symbol="AAPL", side="buy", notional_usd=notional, quantity=qty,
        instrument_type=InstrumentType.EQUITY, asset_class=asset,
    )


def _place(connector, **place_kwargs):
    return gate.execute_live_order(
        broker="alpaca", connector_module=connector, config=object(),
        intent=_intent(),
        place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0, **place_kwargs},
    )


# --------------------------------------------------------------------------- #
# Gate decisions
# --------------------------------------------------------------------------- #


def test_gate_denies_without_mandate(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=None)
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "blocked" and out["decision"] == "deny"
    assert "mandate" in out["reason"]
    assert conn.placed == []  # never reached the broker


def test_gate_denies_on_halt(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate(), halted=True)
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "blocked"
    assert "halt" in out["reason"].lower()
    assert conn.placed == []


def test_gate_allows_in_bounds_and_places(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(notional=500.0), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "ok" and out["order_id"] == "OID-1"
    assert len(conn.placed) == 1  # forwarded to broker
    assert "live_action" in out


def test_alpaca_marker_precedes_submit_and_audit_precedes_clear(monkeypatch) -> None:
    events: list[str] = []
    action_ids: list[str] = []

    class _OrderingConnector(_FakeConnector):
        def place_order(self, config, **kwargs):
            pending = load_pending_action("alpaca")
            assert pending is not None and pending.phase == "pending_write"
            assert pending.client_order_id == kwargs["client_order_id"]
            events.append("submit")
            return super().place_order(config, **kwargs)

    _patch_gate(monkeypatch, mandate=_mandate())
    def audited(*args, **kwargs):
        record = live_audit.write_live_action(*args, **kwargs)
        events.append("audit")
        return record

    monkeypatch.setattr(gate, "write_live_action", audited)
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: action_ids.append(action_id) or 1)
    real_clear = pending_state.clear_pending_action
    monkeypatch.setattr(pending_state, "clear_pending_action",
                        lambda broker, action_id: events.append("clear") or real_clear(broker, action_id))

    connector = _OrderingConnector()
    first = _place(connector)
    second = _place(connector)

    assert first["status"] == second["status"] == "ok"
    assert events == ["submit", "audit", "clear"] * 2
    assert all(value and value.startswith("act_") for value in action_ids)
    assert connector.placed[0]["client_order_id"] != connector.placed[1]["client_order_id"]
    assert live_audit.audit_ledger_path().is_file()
    assert load_pending_action("alpaca") is None


def test_pending_persist_failure_makes_zero_broker_calls(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _FakeConnector()
    patch_module_os(
        monkeypatch, pending_state,
        fsync=lambda descriptor: (_ for _ in ()).throw(OSError("disk full")),
    )

    result = _place(connector)

    assert result["status"] == "blocked"
    assert result["reason_code"] == "pending_action_persist_failed"
    assert connector.placed == []
    assert load_pending_action("alpaca") is None


def test_uncertain_submit_survives_restart_and_blocks_new_risk(monkeypatch, caplog) -> None:
    class _TimeoutConnector(_FakeConnector):
        def place_order(self, config, **kwargs):
            self.placed.append(kwargs)
            raise TimeoutError("response lost private-data")

    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "write_live_action", live_audit.write_live_action)
    connector = _TimeoutConnector()
    first = _place(connector, api_key="must-not-persist")
    restarted = load_pending_action("alpaca")
    second = _place(connector)
    raw = pending_action_path("alpaca").read_text(encoding="utf-8")

    assert first["status"] == "error" and first["recovery_pending"] is True
    assert first["reason_code"] == "pending_action_unresolved"
    assert first["outcome"] == "unknown"
    assert first["live_action"]["kind"] == "order_submit_unconfirmed"
    assert "private-data" not in str(first) + caplog.text + live_audit.audit_ledger_path().read_text()
    assert restarted is not None and restarted.client_order_id == connector.placed[0]["client_order_id"]
    assert second["status"] == "blocked" and second["reason_code"] == "pending_action_unresolved"
    assert len(connector.placed) == 1
    assert "must-not-persist" not in raw and "api_key" not in raw
    assert set(json.loads(raw)["request"]) == {
        "symbol", "side", "quantity", "notional", "order_type", "limit_price", "time_in_force"
    }


@pytest.mark.parametrize(
    "response",
    [
        {"status": "ok", "order_id": ""},
        {"status": "ok", "order_id": "broker-1", "client_order_id": "other"},
        {},
        None,
    ],
)
def test_incomplete_or_mismatched_ack_retains_marker(monkeypatch, response) -> None:
    class _IncompleteAckConnector(_FakeConnector):
        def place_order(self, config, **kwargs):
            self.placed.append(kwargs)
            return response

    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count", lambda *a: pytest.fail("unconfirmed order counted"))
    connector = _IncompleteAckConnector()

    result = _place(connector)

    assert result["recovery_pending"] is True
    assert result["reason_code"] == "pending_action_unresolved"
    assert load_pending_action("alpaca") is not None
    assert len(connector.placed) == 1


def _exact_order(action, *, status="new", filled_qty="0", **changes):
    order = {
        "broker_order_id": "broker-1", "client_order_id": action.client_order_id,
        "symbol": action.request.symbol, "side": action.request.side,
        "order_type": action.request.order_type, "time_in_force": action.request.time_in_force,
        "quantity": action.request.quantity, "notional": action.request.notional,
        "limit_price": action.request.limit_price, "filled_qty": filled_qty,
        "order_status": status, "submitted_at": "2026-08-25T00:00:00Z",
    }
    order.update(changes)
    return {"status": "ok", "order": order}


def test_restart_recovers_exact_working_order_once_and_never_resubmits(monkeypatch) -> None:
    counted: set[str] = set()
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: counted.add(action_id) or 1)
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action)
    real_transition = pending_state.transition_to_revalidation
    attempts = iter((False, True))
    def crash_once(pending, evidence):
        if not next(attempts):
            raise OSError("crash after audit")
        return real_transition(pending, evidence)
    monkeypatch.setattr(pending_state, "transition_to_revalidation", crash_once)

    interrupted = _place(connector)
    recovered = _place(connector)
    replay = _place(connector)
    persisted = load_pending_action("alpaca")

    assert interrupted["reason_code"] == "pending_action_unresolved"
    assert recovered["reason_code"] == replay["reason_code"] == "pending_action_needs_revalidation"
    assert persisted.phase == "resolved_needs_revalidation" and persisted.broker_order_id == "broker-1"
    assert counted == {action.action_id}
    assert len(connector.placed) == 1 and connector.lookups == [action.client_order_id] * 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("order_status", "mystery"),
        ("submitted_at", "not-a-time"),
        ("filled_qty", -1),
        ("symbol", "MSFT"),
    ],
)
def test_persisted_resolution_revalidates_semantic_evidence(monkeypatch, field, value) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action)
    _place(connector)
    path = pending_action_path("alpaca")
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["resolution"][field] = value
    path.write_text(json.dumps(payload), encoding="utf-8")

    result = _place(connector)

    assert result["reason_code"] == "pending_action_invalid"
    assert len(connector.placed) == 1


@pytest.mark.parametrize("blocker", ["missing_mandate", "expired", "halted"])
def test_exact_recovery_precedes_current_policy_blockers(monkeypatch, blocker) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status="canceled")
    connector.get_positions = lambda config: pytest.fail("recovery read positions")
    # A restricted original account still provides identity for read-only recovery.
    connector._balance["account"]["trading_blocked"] = True
    if blocker == "missing_mandate":
        monkeypatch.setattr(gate, "load_mandate", lambda broker: None)
    elif blocker == "expired":
        monkeypatch.setattr(gate, "_is_expired", lambda mandate: True)
    else:
        monkeypatch.setattr(gate, "halt_flag_set", lambda broker: True)

    result = _place(connector)

    assert result["reason_code"] == "pending_action_resolved_terminal"
    assert load_pending_action("alpaca") is None
    assert len(connector.placed) == 1
    assert connector.lookups == [action.client_order_id]


@pytest.mark.parametrize("change", [None, {"symbol": "MSFT"}, {"client_order_id": "manual"},
                                      {"order_status": "mystery"}])
def test_recovery_insufficient_or_mismatched_evidence_stays_blocked(monkeypatch, change) -> None:
    counted: list[str] = []
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: counted.append(action_id) or 1)
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = ({"status": "error", "error": "not found"}
                               if change is None else _exact_order(action, **change))

    result = _place(connector)

    assert result["reason_code"] == "pending_action_unresolved"
    assert load_pending_action("alpaca").phase == "pending_write"
    assert counted == [] and len(connector.placed) == 1


@pytest.mark.parametrize(("status", "was_counted"), [("rejected", False), ("canceled", True),
                                                      ("expired", True)])
def test_exact_zero_fill_terminal_is_audited_then_cleared(
    monkeypatch, status, was_counted,
) -> None:
    counted: list[str] = []
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: counted.append(action_id) or 1)
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status=status)

    result = _place(connector)

    assert result["reason_code"] == "pending_action_resolved_terminal"
    assert load_pending_action("alpaca") is None
    assert counted == ([action.action_id] if was_counted else [])
    assert len(connector.placed) == 1


@pytest.mark.parametrize("status", ["partially_filled", "filled"])
def test_exact_fill_is_counted_but_retained_for_position_attribution(monkeypatch, status) -> None:
    counted: list[str] = []
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: counted.append(action_id) or 1)
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status=status, filled_qty="1")

    result = _place(connector)

    assert result["reason_code"] == "pending_action_fill_inconsistent"
    assert load_pending_action("alpaca").phase == "pending_write"
    assert counted == [action.action_id] and len(connector.placed) == 1
    assert live_halt.halt_flag_set("alpaca") is True


@pytest.mark.parametrize(
    ("side", "before", "filled", "after", "status", "phase"),
    [
        ("buy", 25, 30, 55, "partially_filled", "resolved_needs_revalidation"),
        ("buy", 25, 100, 125, "filled", None),
        ("sell", 25, 100, -75, "filled", None),
        ("buy", 25, 30, 55, "canceled", None),
        ("sell", 100, 100, None, "filled", None),
    ],
)
def test_exact_quantity_fill_requires_matching_signed_position(
    monkeypatch, side, before, filled, after, status, phase,
) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(
        positions={"status": "ok", "positions": [{"symbol": "AAPL", "quantity": before,
                                                    "market_value": before * 100, "side": "long"}]}
    )
    submitted = _place(connector, side=side, quantity=100, notional=None)
    action = load_pending_action("alpaca")
    assert action is not None, submitted
    connector.lookup_result = _exact_order(action, status=status, filled_qty=str(filled))
    connector._positions = {
        "status": "ok",
        "positions": ([] if after is None else [{"symbol": "AAPL", "quantity": after}]),
    }

    result = _place(connector)
    persisted = load_pending_action("alpaca")

    expected_code = "pending_action_needs_revalidation" if phase else "pending_action_resolved_fill"
    assert result["reason_code"] == expected_code
    assert (persisted.phase if persisted else None) == phase
    assert len(connector.placed) == 1 and live_halt.halt_flag_set("alpaca") is False


def test_fractional_fill_preserves_exact_position_decimals(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(
        positions={
            "status": "ok",
            "positions": [{
                "symbol": "AAPL",
                "quantity": "0.123456789123456789",
                "market_value": "12.3456789123456789",
                "side": "long",
            }],
        }
    )
    _place(connector, quantity=0.1, notional=None)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="0.1")
    connector._positions = {
        "status": "ok",
        "positions": [{"symbol": "AAPL", "quantity": "0.223456789123456789"}],
    }

    result = _place(connector)

    assert result["reason_code"] == "pending_action_resolved_fill"
    assert load_pending_action("alpaca") is None
    assert live_halt.halt_flag_set("alpaca") is False


def test_exact_fill_recovery_remains_available_while_halted(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(positions={"status": "ok", "positions": []})
    _place(connector, quantity=10, notional=None)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="10")
    connector._positions = {
        "status": "ok", "positions": [{"symbol": "AAPL", "quantity": "10"}]
    }
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: True)

    result = _place(connector)

    assert result["reason_code"] == "pending_action_resolved_fill"
    assert load_pending_action("alpaca") is None
    assert len(connector.placed) == 1


def test_quantity_submit_requires_unambiguous_pre_position(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(
        positions={
            "status": "ok",
            "positions": [
                {"symbol": "AAPL", "quantity": 1, "market_value": 100},
                {"symbol": "AAPL", "quantity": 2, "market_value": 200},
            ],
        }
    )

    result = _place(connector, quantity=10, notional=None)

    assert result["status"] == "blocked"
    assert result["reason_code"] == "pending_position_evidence_unavailable"
    assert connector.placed == []
    assert load_pending_action("alpaca") is None


@pytest.mark.parametrize(
    ("quantity", "filled", "after"),
    [(100, 101, 126), (100, 30, 54), (100, 0, 25), (None, 5, 5)],
)
def test_unattributable_fill_halts_and_retains_exact_evidence(
    monkeypatch, quantity, filled, after,
) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(
        positions={"status": "ok", "positions": [{"symbol": "AAPL", "quantity": 25,
                                                    "market_value": 2500, "side": "long"}]}
    )
    submitted = _place(connector, quantity=quantity, notional=500.0 if quantity is None else None)
    action = load_pending_action("alpaca")
    assert action is not None, submitted
    connector.lookup_result = _exact_order(action, status="filled", filled_qty=str(filled))
    connector._positions = {
        "status": "ok", "positions": [{"symbol": "AAPL", "quantity": after}]
    }

    result = _place(connector)

    assert result["reason_code"] == "pending_action_fill_inconsistent"
    assert load_pending_action("alpaca").action_id == action.action_id
    assert len(connector.placed) == 1 and live_halt.halt_flag_set("alpaca") is True


def test_fill_position_read_failure_halts_without_clearing(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector(positions={"status": "ok", "positions": []})
    _place(connector, quantity=10, notional=None)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="10")
    connector._positions = {"status": "error", "error": "unavailable"}

    result = _place(connector)

    assert result["reason_code"] == "pending_action_fill_inconsistent"
    assert load_pending_action("alpaca") is not None
    assert len(connector.placed) == 1 and live_halt.halt_flag_set("alpaca") is True


def test_attributed_fill_survives_audit_failure_and_replays_without_submit(monkeypatch) -> None:
    counted: set[str] = set()
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "increment_daily_count",
                        lambda broker, action_id=None: counted.add(action_id) or 1)
    connector = _LostResponseConnector(positions={"status": "ok", "positions": []})
    _place(connector, quantity=10, notional=None)
    action = load_pending_action("alpaca")
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="10")
    connector._positions = {
        "status": "ok", "positions": [{"symbol": "AAPL", "quantity": 10}]
    }
    monkeypatch.setattr(gate, "write_live_action", lambda *args, **kwargs: None)

    interrupted = _place(connector)
    persisted = load_pending_action("alpaca")
    connector._positions = {
        "status": "ok", "positions": [{"symbol": "AAPL", "quantity": 999}]
    }
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="11")
    contradictory = _place(connector)
    connector.lookup_result = _exact_order(action, status="filled", filled_qty="10")
    monkeypatch.setattr(gate, "write_live_action", lambda *args, **kwargs: {"audited": True})
    replay = _place(connector)

    assert interrupted["reason_code"] == "pending_action_unresolved"
    assert persisted.phase == "resolved_fill_pending_audit"
    assert persisted.resolution.filled_qty == "10"
    assert persisted.position_resolution is not None
    assert contradictory["reason_code"] == "pending_action_fill_inconsistent"
    assert replay["reason_code"] == "pending_action_resolved_fill"
    assert load_pending_action("alpaca") is None and counted == {action.action_id}
    assert len(connector.placed) == 1
    assert connector.lookups == [action.client_order_id] * 3


@pytest.mark.parametrize("damage", ["schema", "duplicate", "encoding"])
def test_corrupt_pending_marker_and_failed_audit_both_fail_closed(monkeypatch, damage) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _FakeConnector()
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: None)

    result = _place(connector)
    assert result["status"] == "ok" and result["recovery_pending"] is True
    assert len(connector.placed) == 1

    path = pending_action_path("alpaca")
    if damage == "schema":
        path.write_text('{"schema_version":999}', encoding="utf-8")
    elif damage == "duplicate":
        path.write_text('{"broker":"other",' + path.read_text()[1:])
    else:
        path.write_bytes(bytes([255]))
    damaged = path.read_bytes()
    blocked = _place(connector)
    assert blocked["status"] == "blocked" and blocked["reason_code"] == "pending_action_invalid"
    assert path.read_bytes() == damaged
    assert len(connector.placed) == 1


def test_audit_durability_failure_retains_pending_marker(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "write_live_action", live_audit.write_live_action)
    connector = _FakeConnector()
    patch_module_os(monkeypatch, live_audit, fsync=lambda fd: (_ for _ in ()).throw(OSError("disk")))

    result = _place(connector)

    assert result["status"] == "ok" and result["recovery_pending"] is True
    assert result["reason_code"] == "pending_action_unresolved"
    assert len(connector.placed) == 1 and load_pending_action("alpaca") is not None


def test_acknowledged_submit_count_failure_retains_recovery_marker(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(
        gate, "increment_daily_count",
        lambda *args: (_ for _ in ()).throw(gate.DailyCountError("disk")),
    )
    connector = _FakeConnector()

    result = _place(connector)

    assert result["status"] == "ok" and result["recovery_pending"] is True
    assert result["reason_code"] == "pending_action_unresolved"
    assert len(connector.placed) == 1 and load_pending_action("alpaca") is not None


def test_external_client_id_reaches_direct_sdk_and_tap(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Request:
        def __init__(self, **kwargs):
            captured["request"] = kwargs

    class _Client:
        def submit_order(self, *, order_data):
            return SimpleNamespace(id="oid", status="accepted", filled_qty="0")

    enums = ModuleType("alpaca.trading.enums")
    enums.OrderSide = SimpleNamespace(BUY="buy", SELL="sell")
    enums.TimeInForce = SimpleNamespace(DAY="day", GTC="gtc")
    requests = ModuleType("alpaca.trading.requests")
    requests.LimitOrderRequest = requests.MarketOrderRequest = _Request
    monkeypatch.setitem(sys.modules, "alpaca.trading.enums", enums)
    monkeypatch.setitem(sys.modules, "alpaca.trading.requests", requests)
    monkeypatch.setattr(alpaca_sdk, "_trading_client", lambda cfg: _Client())
    monkeypatch.setattr(alpaca_sdk.tap_forward, "tap_enabled", lambda: False)

    direct = alpaca_sdk.place_order(
        alpaca_sdk.AlpacaConfig(profile="paper"), symbol="AAPL", side="buy",
        quantity=1, client_order_id="vt-direct",
    )
    assert direct["status"] == "ok" and captured["request"]["client_order_id"] == "vt-direct"
    alpaca_sdk.place_order(alpaca_sdk.AlpacaConfig(profile="paper"),
                           symbol="AAPL", side="buy", quantity=1)
    assert "client_order_id" not in captured["request"]

    monkeypatch.setattr(alpaca_sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(
        alpaca_sdk.tap_forward, "forward",
        lambda target, method, body, headers: captured.update(tap=json.loads(body))
        or {"ok": True, "body": {"id": "tap-oid", "status": "accepted"}},
    )
    tap = alpaca_sdk.place_order(
        alpaca_sdk.AlpacaConfig(profile="paper"), symbol="AAPL", side="buy",
        quantity=1, client_order_id="vt-tap",
    )
    assert tap["status"] == "ok" and captured["tap"]["client_order_id"] == "vt-tap"


def test_exact_lookup_normalizes_equivalent_direct_and_tap_evidence(monkeypatch) -> None:
    payload = {"id": "oid", "client_order_id": "vt-exact", "symbol": "AAPL",
               "side": "buy", "type": "market", "time_in_force": "day", "qty": "1",
               "notional": None, "limit_price": None, "filled_qty": "0", "status": "new",
               "submitted_at": "2026-08-25T00:00:00Z"}

    class _Client:
        def get_order_by_client_id(self, client_id):
            assert client_id == "vt-exact"
            return SimpleNamespace(**payload)

    monkeypatch.setattr(alpaca_sdk, "_trading_client", lambda cfg: _Client())
    monkeypatch.setattr(alpaca_sdk.tap_forward, "tap_enabled", lambda: False)
    direct = alpaca_sdk.get_order_by_client_order_id(
        alpaca_sdk.AlpacaConfig(profile="paper"), client_order_id="vt-exact")
    captured: dict[str, str] = {}
    monkeypatch.setattr(alpaca_sdk.tap_forward, "tap_enabled", lambda: True)
    monkeypatch.setattr(alpaca_sdk.tap_forward, "forward",
                        lambda target, method, body, headers:
                        captured.update(target=target, method=method) or {"ok": True, "body": payload})
    tap = alpaca_sdk.get_order_by_client_order_id(
        alpaca_sdk.AlpacaConfig(profile="paper"), client_order_id="vt-exact")

    assert direct == tap and direct["order"]["client_order_id"] == "vt-exact"
    assert captured["method"] == "GET" and "client_order_id=vt-exact" in captured["target"]


def test_gate_blocks_oversized_order(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate(max_order=100.0))
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(notional=5000.0), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 5000.0},
    )
    assert out["status"] == "blocked"
    assert out["decision"] in ("pause_for_reauth", "deny")
    assert "remote_tool" not in out
    assert "remote_tool" not in out["breach"]
    assert "created_at" not in out["breach"]
    assert conn.placed == []  # breach → never placed


def test_gate_blocks_disallowed_asset_class(monkeypatch) -> None:
    # Mandate allows only US equity; an HK-equity order must be denied structurally.
    mandate = _mandate(assets=(AssetClass.US_EQUITY,))
    _patch_gate(monkeypatch, mandate=replace(mandate, consent=replace(mandate.consent, broker="tiger")))
    conn = _FakeConnector(
        positions={"status": "ok", "account": "acct-1", "positions": []},
        balance={"status": "ok", "account": "acct-1", "is_paper": False},
    )
    out = gate.execute_live_order(
        broker="tiger", connector_module=conn, config=SimpleNamespace(account="acct-1"),
        intent=_intent(asset=AssetClass.HK_EQUITY),
        place_kwargs={"symbol": "700.HK", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "blocked" and out["decision"] == "deny"
    assert conn.placed == []


def test_gate_quantity_order_priced_and_enforced(monkeypatch) -> None:
    # quantity-only order: gate prices via connector quote (last=100) → 10*100=1000 notional.
    _patch_gate(monkeypatch, mandate=_mandate(max_order=500.0))
    conn = _FakeConnector(quote_last=100.0)
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(notional=None, qty=10.0),
        place_kwargs={"symbol": "AAPL", "side": "buy", "quantity": 10.0},
    )
    # 1000 > max_order 500 → blocked
    assert out["status"] == "blocked"
    assert conn.placed == []


# --------------------------------------------------------------------------- #
# Service routing
# --------------------------------------------------------------------------- #


def test_service_place_order_paper_is_direct(monkeypatch) -> None:
    """Paper profile places directly (sandbox), bypassing the live gate."""
    conn = _FakeConnector()
    monkeypatch.setattr(service, "_sdk_module", lambda c: conn)
    # build_config is called on the module; give the fake one.
    conn.build_config = lambda profile_config, overrides: SimpleNamespace(environment=profile_config["profile"])
    out = service.place_order("AAPL", "alpaca-paper-trade", side="buy", quantity=1)
    assert out["status"] == "ok"
    assert len(conn.placed) == 1
    assert out["environment"] == "paper"


def test_service_place_order_live_routes_through_gate(monkeypatch) -> None:
    """Live profile routes through the gate; no mandate → blocked, not placed."""
    conn = _FakeConnector()
    conn.build_config = lambda profile_config, overrides: SimpleNamespace(environment=profile_config["profile"])
    monkeypatch.setattr(service, "_sdk_module", lambda c: conn)
    monkeypatch.setattr("src.live.sdk_order_gate.load_mandate", lambda broker: None)
    monkeypatch.setattr("src.live.sdk_order_gate.write_live_action", lambda *a, **k: {"audited": True})
    out = service.place_order("AAPL", "alpaca-live-trade", side="buy", notional=500.0)
    assert out["status"] == "blocked"
    assert conn.placed == []
    assert out["environment"] == "live"


def test_service_cancel_live_routes_through_live_action_gate(monkeypatch) -> None:
    """A live cancel reaches the connector only through the shared action gate."""
    conn = _FakeConnector()
    conn.cancelled = []
    conn.cancel_order = lambda config, order_id, **kwargs: (
        conn.cancelled.append((order_id, kwargs)) or {"status": "ok", "order_id": order_id}
    )
    conn.build_config = lambda profile_config, overrides: SimpleNamespace(environment=profile_config["profile"])
    monkeypatch.setattr(service, "_sdk_module", lambda connector: conn)
    seen: dict[str, object] = {}

    def fake_execute_live_action(**kwargs):
        seen.update(kwargs)
        return {"status": "ok", "gated": True}

    monkeypatch.setattr(gate, "execute_live_action", fake_execute_live_action)
    out = service.cancel_order(
        "OID-1", "alpaca-live-trade", symbol="AAPL", session_id="session-1"
    )

    assert out["gated"] is True
    assert conn.cancelled == []
    assert seen["remote_tool"] == "cancel_order"
    assert seen["risk_reducing"] is True
    assert seen["session_id"] == "session-1"
    assert seen["audit_kind"] == "order_cancelled"


def test_no_longbridge_live_trade_profile() -> None:
    from src.trading import profiles

    ids = {p.id for p in profiles.list_profiles()}
    assert "longbridge-paper-trade" in ids
    assert "longbridge-live-trade" not in ids  # capped: no live order placement


def test_trade_profiles_have_place_capability() -> None:
    from src.trading import profiles

    for pid in ("alpaca-live-trade", "okx-live-trade", "binance-live-trade", "futu-live-trade", "tiger-live-trade"):
        prof = profiles.profile_by_id(pid)
        assert prof.readonly is False
        assert any("requires_mandate" in c for c in prof.capabilities)


# --------------------------------------------------------------------------- #
# Gate edges: expiry, count-only-on-success, connector raise, unpriceable qty
# --------------------------------------------------------------------------- #


def _expired_mandate():
    m = _mandate()
    return Mandate(
        schema_version=1, hard_caps=m.hard_caps, universe=m.universe,
        consent=ConsentMeta(
            created_at="2020-01-01T00:00:00+00:00", consent_token_sha256="x",
            broker="alpaca", account_ref="a", expires_at="2020-02-01T00:00:00+00:00",
        ),
    )


def test_gate_denies_expired_mandate(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_expired_mandate())
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "blocked" and out["requires_reauthorization"] is True
    assert conn.placed == []


def test_gate_count_consumed_only_on_success(monkeypatch) -> None:
    increments: list[str] = []
    monkeypatch.setattr(gate, "load_mandate", lambda b: _mandate())
    monkeypatch.setattr(gate, "halt_flag_set", lambda b: False)
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: {"audited": True})
    monkeypatch.setattr(gate, "read_daily_count", lambda b: 0)
    monkeypatch.setattr(gate, "increment_daily_count", lambda b: increments.append(b))
    monkeypatch.setattr(gate, "daily_order_lock", lambda broker: nullcontext())

    # Connector returns an error envelope → no count consumed.
    class _ErrConn(_FakeConnector):
        def place_order(self, config, **kwargs):
            return {"status": "error", "error": "broker rejected"}

    out = gate.execute_live_order(
        broker="alpaca", connector_module=_ErrConn(), config=object(),
        intent=_intent(), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "error"
    assert increments == []  # failed placement must not consume a daily count
    assert out["recovery_pending"] is True
    assert load_pending_action("alpaca") is not None


def test_concurrent_orders_share_one_daily_cap_permit(
    tmp_path,
    monkeypatch,
) -> None:
    """Two callers racing a cap of one must make only one broker call."""
    runtime_root = tmp_path / ".vibe-trading"
    monkeypatch.setattr(live_paths, "get_runtime_root", lambda: runtime_root)
    monkeypatch.setattr(gate, "load_mandate", lambda broker: _mandate(max_trades=1))
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: False)
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: {"audited": True})

    entered = threading.Event()
    release = threading.Event()

    class _BlockingConnector(_FakeConnector):
        def place_order(self, config, **kwargs):
            self.placed.append(kwargs)
            entered.set()
            assert release.wait(timeout=5)
            oid = f"OID-{len(self.placed)}"
            receipt = _exact_order(load_pending_action("alpaca"), broker_order_id=oid)
            return {"status": "ok", "order_id": oid, **kwargs, "order_evidence": receipt["order"]}

    connector = _BlockingConnector()
    outputs: list[dict] = []
    errors: list[BaseException] = []

    def place() -> None:
        try:
            outputs.append(
                gate.execute_live_order(
                    broker="alpaca",
                    connector_module=connector,
                    config=object(),
                    intent=_intent(),
                    place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
                )
            )
        except BaseException as exc:  # test captures thread failures explicitly
            errors.append(exc)

    first = threading.Thread(target=place)
    second = threading.Thread(target=place)
    first.start()
    assert entered.wait(timeout=2)
    second.start()
    second.join(timeout=1)
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert errors == []
    assert len(connector.placed) == 1
    assert read_daily_count("alpaca") == 1
    assert sorted(output["status"] for output in outputs) == ["blocked", "ok"]


def test_gate_connector_raise_is_caught(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())

    class _RaiseConn(_FakeConnector):
        def place_order(self, config, **kwargs):
            raise RuntimeError("sdk boom")

    out = gate.execute_live_order(
        broker="alpaca", connector_module=_RaiseConn(), config=object(),
        intent=_intent(), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    assert out["status"] == "error"  # raise converted to error envelope, not propagated


def test_gate_quantity_unpriceable_denies(monkeypatch) -> None:
    _patch_gate(monkeypatch, mandate=_mandate())

    class _NoQuoteConn(_FakeConnector):
        def get_quote(self, symbol, *, config=None):
            return {"status": "error", "error": "no quote"}

    monkeypatch.setattr("src.live.enforcement.last_price_usd", lambda *a, **k: pytest.fail("unexpected loader fallback"))
    out = gate.execute_live_order(
        broker="alpaca", connector_module=_NoQuoteConn(), config=object(),
        intent=_intent(notional=None, qty=5.0),
        place_kwargs={"symbol": "AAPL", "side": "buy", "quantity": 5.0},
    )
    assert out["status"] == "blocked" and "priced" in out["reason"]


# --------------------------------------------------------------------------- #
# Connector order-method validation (fail-closed, no SDK needed)
# --------------------------------------------------------------------------- #


def test_longbridge_place_order_paper_only_guard() -> None:
    from src.trading.connectors.longbridge import sdk as lb

    cfg = lb.LongbridgeConfig(app_key="k", app_secret="s", access_token="t", profile="live-readonly")
    out = lb.place_order(cfg, symbol="700.HK", side="buy", quantity=100)
    assert out["status"] == "error" and "paper" in out["error"].lower()
    out2 = lb.cancel_order(cfg, "OID", symbol="700.HK")
    assert out2["status"] == "error" and "paper" in out2["error"].lower()


@pytest.mark.parametrize("connector", ["tiger", "alpaca", "okx", "binance", "futu", "longbridge", "mt5"])
def test_connector_place_order_rejects_bad_side(connector) -> None:
    import importlib

    mod = importlib.import_module(f"src.trading.connectors.{connector}.sdk")
    cfg = mod.build_config({"profile": "paper"}, None)
    out = mod.place_order(cfg, symbol="AAPL", side="hold", quantity=1)
    assert out["status"] == "error"


@pytest.mark.parametrize("connector", ["tiger", "alpaca", "okx", "binance", "futu", "longbridge", "mt5"])
def test_connector_place_order_rejects_both_qty_and_notional(connector) -> None:
    import importlib

    mod = importlib.import_module(f"src.trading.connectors.{connector}.sdk")
    cfg = mod.build_config({"profile": "paper"}, None)
    out = mod.place_order(cfg, symbol="AAPL", side="buy", quantity=1, notional=100)
    assert out["status"] == "error"


def test_okx_order_result_rejects_failed_scode() -> None:
    from src.trading.connectors.okx import sdk as ox

    cfg = ox.OKXConfig(api_key="k", api_secret="s", passphrase="p")
    # A 200 envelope (code 0) whose per-order sCode != 0 is a FAILED order.
    failed = ox._order_result(cfg, {"code": "0", "data": [{"sCode": "51008", "sMsg": "insufficient"}]}, symbol="BTC-USDT", side="buy", order_type="market", time_in_force="day")
    assert failed["status"] == "error"
    ok = ox._order_result(cfg, {"code": "0", "data": [{"ordId": "O1", "sCode": "0"}]}, symbol="BTC-USDT", side="buy", order_type="market", time_in_force="day")
    assert ok["status"] == "ok" and ok["order_id"] == "O1"


@pytest.mark.parametrize("wrong", ["live", "live-readonly", "unknown"])
def test_paper_dispatch_rejects_environment_override_before_building_config(monkeypatch, wrong):
    from src.trading.profiles import BUILTIN_PROFILES

    def unexpected(*args, **kwargs):
        pytest.fail("environment override reached the connector")

    monkeypatch.setattr(service, "_sdk_module", lambda broker: SimpleNamespace(build_config=unexpected))
    for profile in BUILTIN_PROFILES:
        if profile.transport != "broker_sdk" or profile.environment != "paper" or profile.readonly:
            continue
        with pytest.raises(ValueError, match="environment override"):
            service.place_order("AAPL", profile.id, side="buy", quantity=1, profile=wrong)
        with pytest.raises(ValueError, match="environment override"):
            service.cancel_order("test", profile.id, environment=wrong)


@pytest.mark.parametrize("resolved", ["live", None])
def test_unexpected_sdk_environment_cannot_use_paper_path(monkeypatch, resolved):
    connector = SimpleNamespace(build_config=lambda *args: SimpleNamespace(environment=resolved))
    monkeypatch.setattr(service, "_sdk_module", lambda broker: connector)
    with pytest.raises(ValueError, match="environment mismatch"):
        service.place_order("AAPL", "alpaca-paper-trade", side="buy", quantity=1)
    with pytest.raises(ValueError, match="environment mismatch"):
        service.cancel_order("test", "alpaca-paper-trade")
    with pytest.raises(ValueError, match="environment mismatch"):
        service.cancel_close_order("test", "etoro-paper-trade")


def test_longbridge_local_receipts_cannot_reach_a_token_selected_broker(tmp_path, monkeypatch):
    from src.trading.connectors.longbridge import sdk
    from src.tools.trading_connector_tool import TradingCancelOrderTool, TradingPlaceOrderTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))

    def forbidden(*args, **kwargs):
        pytest.fail("local simulation touched a broker transport")

    monkeypatch.setattr(sdk, "_trade_context", forbidden)
    monkeypatch.setattr(sdk, "_require_openapi", forbidden)
    monkeypatch.setattr(sdk, "_call", forbidden)
    profile = "longbridge-paper-trade"
    assert service.get_open_orders(profile)["open_orders"] == []
    assert not (tmp_path / "paper").exists()
    for invalid in (float("nan"), float("inf"), -1):
        assert service.place_order("700.HK", profile, quantity=invalid, side="buy")["status"] == "error"
    receipt = json.loads(TradingPlaceOrderTool().execute(
        connection=profile, symbol="700.HK", side="buy", quantity=10, order_type="limit", limit_price=100,
    ))
    assert receipt["paper_guard"] == "simulated_locally"
    assert receipt["order_status"] == "simulated_pending"
    oid = receipt["order_id"]
    assert service.cancel_order("broker-order", profile)["status"] == "error"
    assert service.cancel_order("PAPER-LB-fake", profile)["status"] == "error"
    assert service.cancel_order(oid, profile, symbol="5.HK")["status"] == "error"
    rows = service.get_open_orders(profile, include_executions=True)
    assert [r["order_id"] for r in rows["open_orders"]] == [oid]
    assert rows["open_orders"][0]["status"] == "simulated_pending"
    assert not rows["executions"]
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "other"))
    assert service.cancel_order(oid, profile)["status"] == "error"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    cancelled = json.loads(TradingCancelOrderTool().execute(connection=profile, order_id=oid))
    assert cancelled["order_status"] == "simulated_cancelled"
    assert service.cancel_order(oid, profile)["status"] == "error"
    assert not service.get_open_orders(profile)["open_orders"]


@pytest.mark.parametrize("action", [False, True])
@pytest.mark.parametrize("change", ["halt", "expiry", "revoked", "limits"])
def test_recheck_after_account_read(monkeypatch, action, change):
    mandate = _mandate()
    _patch_gate(monkeypatch, mandate=mandate)
    conn = _FakeConnector()

    def read_account(config):
        if change == "halt":
            monkeypatch.setattr(gate, "halt_flag_set", lambda broker: True)
        elif change == "expiry":
            monkeypatch.setattr(gate, "_is_expired", lambda m: True)
        else:
            current = None if change == "revoked" else _mandate(max_order=20)
            monkeypatch.setattr(gate, "load_mandate", lambda broker: current)
        return conn._balance

    conn.get_account_snapshot = read_account
    if action:
        result = gate.execute_live_action(
            broker="alpaca", connector_module=conn, config=object(),
            remote_tool="increase", risk_reducing=False, intent=_intent(),
            execute_fn=lambda: conn.place_order(None),
        )
    else:
        result = _place(conn)
    assert result["status"] == "blocked"
    assert not conn.placed
    assert load_pending_action("alpaca") is None


@pytest.mark.parametrize("change", [
    "none", "configured", "unbound", "conflict", "positions", "balance", "demo", "halt", "revoked",
    "both_sizes", "amount_only", "interrupted", "timeout", "missing_id", "wrong_account",
    "wrong_side", "demo_reply", "invalid_id", "bad_status", "reserve_failed", "halt_after_reserve",
])
def test_futu_pins_each_opend_context_to_consent(monkeypatch, tmp_path, change):
    from dataclasses import asdict, replace
    from src.trading.connectors.futu import sdk

    account = 9007199254740993
    mandate = _mandate()
    consent = replace(mandate.consent, broker="futu", account_ref="" if change == "unbound" else str(account))
    directory = live_paths.broker_dir("futu")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "mandate.json"
    path.write_text(json.dumps(asdict(replace(mandate, consent=consent))))
    configured = {"configured": account, "conflict": account + 1}.get(change, 0)
    seen = []

    class OpenD(_FakeConnector):
        def get_open_orders(self, config):
            assert config.acc_id == account
            return dict(super().get_open_orders(config), acc_id=account, trd_env="REAL")

        def get_positions(self, config):
            seen.append(config.acc_id)
            return dict(self._positions, acc_id=account + (change == "positions"), trd_env="REAL")

        def get_account_snapshot(self, config):
            seen.append(config.acc_id)
            if change == "halt":
                live_halt.trip_halt(by="cli", reason="test", broker="futu")
            elif change == "revoked":
                path.unlink()
            return dict(self._balance, acc_id=account + (change == "balance"),
                        trd_env="SIMULATE" if change == "demo" else "REAL")

        def place_order(self, config, **kwargs):
            seen.append(config.acc_id)
            if change == "interrupted":
                raise SystemExit
            if change == "timeout":
                raise TimeoutError("private diagnostics")
            result = super().place_order(config, **kwargs)
            result.update(profile="live", trd_env="REAL", acc_id=config.acc_id, broker_order_status="SUBMITTED")
            result.update({
                "missing_id": {"order_id": ""},
                "invalid_id": {"order_id": "None"},
                "wrong_account": {"acc_id": account + 1},
                "wrong_side": {"side": "sell"},
                "demo_reply": {"trd_env": "SIMULATE"},
                "bad_status": {"order_status": "rejected"},
            }.get(change, {}))
            return result

    from src.live import daily_count
    write = daily_count._write_counter

    def persist(*args):
        if change == "reserve_failed":
            raise gate.DailyCountError("counter unavailable")
        write(*args)
        if change == "halt_after_reserve":
            live_halt.trip_halt(by="cli", reason="test", broker="futu")

    monkeypatch.setattr(daily_count, "_write_counter", persist)
    connector = OpenD()
    monkeypatch.setattr(sdk, "get_runtime_root", lambda: tmp_path)
    for method in ("get_open_orders", "get_positions", "get_account_snapshot", "get_quote", "place_order"):
        monkeypatch.setattr(sdk, method, getattr(connector, method))
    invalid_size = change in ("both_sizes", "amount_only")
    if invalid_size:
        monkeypatch.setattr(sdk, "get_quote", lambda *a, **kw: pytest.fail("unexpected OpenD quote"))
    if change == "interrupted":
        with pytest.raises(SystemExit):
            service.place_order("US.AAPL", "futu-live-trade", side="buy", quantity=1)
        assert read_daily_count("futu") == 1
        return
    result = service.place_order("US.AAPL", "futu-live-trade", side="buy", acc_id=configured,
                                 quantity=None if change == "amount_only" else 1,
                                 notional=100 if invalid_size else None)
    records = [json.loads(line) for line in live_audit.audit_ledger_path().read_text().splitlines()]
    assert records == [result["live_action"]]
    if change in ("timeout", "missing_id", "invalid_id", "wrong_account", "wrong_side", "demo_reply", "bad_status"):
        assert result["status"] == "error" and result["outcome"] == "unknown"
        assert result["retryable"] is False and "private diagnostics" not in str(result)
        assert records[0]["kind"] == "order_submit_unconfirmed"
        assert read_daily_count("futu") == 1
        return
    if change in ("none", "configured"):
        assert result["status"] == "ok"
        assert seen == [account] * 3
        assert read_daily_count("futu") == 1
    else:
        assert result["status"] == "blocked"
        assert records[0]["outcome"] == "blocked"
        assert read_daily_count("futu") == 0
        assert not connector.placed
        assert seen == ([] if invalid_size or change in ("unbound", "conflict") else [account] * 2)
        if invalid_size:
            assert result["reason_code"] == "futu_quantity_required"


@pytest.mark.parametrize("change", ["account", "disabled", "unknown", "blocked", "paper", "paper_book", "empty"])
def test_alpaca_account_evidence_required_before_pending_marker(monkeypatch, change):
    conn = _FakeConnector()
    _patch_gate(monkeypatch, mandate=_mandate())
    account = conn._balance["account"]
    if change == "account":
        account["account_number"] = "other"
    elif change == "disabled":
        account["status"] = "DISABLED"
    elif change == "unknown":
        del account["trading_blocked"]
    elif change == "blocked":
        account["trading_blocked"] = True
    elif change == "paper":
        conn._balance["is_paper"] = True
    elif change == "paper_book":
        conn._positions["is_paper"] = True
    else:
        conn._balance = {}
    result = _place(conn)
    assert result["status"] == "blocked"
    assert conn.placed == []
    assert load_pending_action("alpaca") is None


@pytest.mark.parametrize("field", ["account_blocked", "trade_suspended_by_user", "trading_blocked"])
@pytest.mark.parametrize("value", [True, "false", 0, None])
def test_alpaca_restrictions_require_explicit_clearance(monkeypatch, field, value):
    conn = _FakeConnector()
    _patch_gate(monkeypatch, mandate=_mandate())
    conn._balance["account"][field] = value
    result = _place(conn)
    assert result["status"] == "blocked"
    assert not conn.placed and load_pending_action("alpaca") is None
    assert read_daily_count("alpaca") == 0


def test_pending_alpaca_limit_buy_reserves_only_unfilled_units(monkeypatch):
    _patch_gate(monkeypatch, mandate=_mandate())
    conn = _FakeConnector()
    row = dict(order_id="pending-1", asset_class="us_equity", order_class="simple", has_legs=False,
               symbol="AAPL", side="buy", order_type="limit", status="partially_filled",
               quantity="10000", filled_qty="4", limit_price="100", notional=None)
    book = {"status": "ok", "is_paper": False, "open_orders": [row]}
    conn.get_open_orders = lambda config: book
    result = _place(conn)
    assert result["breach"]["limit"] == "max_total_exposure_usd"
    for change in ({"side": "sell"}, {"filled_qty": "-1"}, {"quantity": "NaN"},
                   {"order_class": "bracket"}, {"asset_class": "us_option"}, {"has_legs": True}):
        book["open_orders"] = [dict(row, **change)]
        assert _place(conn)["status"] == "blocked"
    assert not conn.placed
    book["open_orders"] = [dict(row, filled_qty="5")]
    assert _place(conn)["status"] == "ok"
    assert len(conn.placed) == 1


def test_cancel_receipt_audit_is_not_final(monkeypatch):
    from src.live import sdk_order_gate as gate

    monkeypatch.setattr(gate, "_audit_action", lambda *args, **kwargs: kwargs)
    for state, status, kind in (
        ("requested", "ok", "order_cancel_requested"),
        ("unknown", "error", "order_cancel_unconfirmed"),
    ):
        result = gate._execute_and_audit_live_action(
            broker="tiger", session_id="offline", remote_tool="cancel_order", mandate=None,
            intent=None, execute_fn=lambda: dict(status=status, cancel_state=state, order_id="17",
                                                 cancellation_confirmed=False),
            audit_request={"order_id": "17"}, checked=[], audit_kind="order_cancelled",
        )
        assert result[gate.LIVE_ACTION_RESULT_KEY]["kind"] == kind


def test_unsupported_terms_block_before_submission(monkeypatch):
    _patch_gate(monkeypatch, mandate=_mandate())
    audit = []
    monkeypatch.setattr(gate, "write_live_action", lambda event, **kw: audit.append(event))
    monkeypatch.setattr(gate, "increment_daily_count", lambda *a, **kw: pytest.fail("unexpected charge"))
    conn = _FakeConnector()
    out = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(), intent=_intent(),
        place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0, "time_in_force": "fok"},
    )
    assert out["status"] == "blocked" and "time_in_force" in out["reason"]
    assert conn.placed == []
    assert len(audit) == 1 and audit[0].kind == "order_rejected"
    assert audit[0].gate_decision["reason_code"] == "unsupported_order_terms"
    assert audit[0].broker_request is None


@pytest.mark.parametrize("receipt", [
    None, "private-data", TimeoutError("private-data"), {"status": "ok"},
    {"status": "ok", "cancel_state": "unknown"},
    {"status": "ok", "cancel_state": "requested", "order_id": "18"},
    {"status": "ok", "cancel_state": "requested", "order_id": "17", "cancellation_confirmed": True},
    {"status": "ok", "cancel_state": "confirmed", "order_id": "17", "cancellation_confirmed": True},
])
def test_live_cancel_requires_consistent_evidence(monkeypatch, receipt, caplog):
    monkeypatch.setattr(gate, "_audit_action", lambda *args, **kwargs: kwargs)

    def dispatch():
        if isinstance(receipt, Exception):
            raise receipt
        return receipt

    result = gate._execute_and_audit_live_action(
        broker="tiger", session_id="offline", remote_tool="cancel_order", mandate=None,
        intent=None, execute_fn=dispatch, audit_request={"order_id": "17"},
        checked=[], audit_kind="order_cancelled",
    )
    assert "private-data" not in str(result) + caplog.text
    assert result["status"] == "error" and result["cancel_state"] == "unknown"
    assert result[gate.LIVE_ACTION_RESULT_KEY]["kind"] == "order_cancel_unconfirmed"


@pytest.mark.parametrize("state", ["new", "rejected", "timeout", "mismatch"])
def test_agent_alpaca_submit_uses_broker_receipt(monkeypatch, state):
    pytest.importorskip("alpaca.trading.client")
    import requests
    from urllib.parse import urlsplit
    from src.tools.trading_connector_tool import TradingPlaceOrderTool

    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "write_live_action", live_audit.write_live_action)
    counts = []
    monkeypatch.setattr(gate, "increment_daily_count", lambda broker, action: counts.append(action))
    monkeypatch.setattr(alpaca_sdk.tap_forward, "tap_enabled", lambda: False)
    monkeypatch.setattr(alpaca_sdk, "load_config", lambda: alpaca_sdk.AlpacaConfig(
        api_key="offline", secret_key="offline", profile="live"))
    uid = "00000000-0000-4000-8000-000000000001"
    at = "2026-01-05T15:00:00Z"
    sent = []

    lookups = []

    def replay(self, request, **kwargs):
        from urllib.parse import parse_qs

        url = urlsplit(request.url)
        assert url.hostname == "api.alpaca.markets" and request.headers["APCA-API-KEY-ID"] == "offline"
        if request.method == "POST":
            assert url.path == "/v2/orders"
            body = json.loads(request.body)
            sent.append(body)
            if state == "timeout":
                raise requests.Timeout("private-data")
            payload = dict(body, notional=str(body["notional"]), id=uid, created_at=at, updated_at=at, submitted_at=at,
                           order_class="simple", extended_hours=False, filled_qty="0",
                           status="new" if state == "mismatch" else state)
            if state == "mismatch":
                payload["symbol"] = "MSFT"
        elif url.path == "/v2/orders:by_client_order_id":
            assert request.method == "GET"
            assert parse_qs(url.query)["client_order_id"] == [sent[0]["client_order_id"]]
            lookups.append(url.path)
            payload = dict(sent[0], notional=str(sent[0]["notional"]), id=uid, created_at=at, updated_at=at,
                           submitted_at=at, order_class="simple", extended_hours=False, filled_qty="0",
                           status="new" if len(lookups) == 1 else "canceled")
        else:
            assert request.method == "GET"
            payload = {
                "/v2/account": dict(id=uid, account_number="acct-1", status="ACTIVE", currency="USD",
                                    cash="100000", equity="100000", buying_power="100000", trading_blocked=False,
                                    account_blocked=False, trade_suspended_by_user=False),
                "/v2/positions": [], "/v2/orders": [],
            }[url.path]
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests.Session, "send", replay)
    from src.api.session_reads import _live_action_frame_from_tool_result

    raw = TradingPlaceOrderTool().execute(
        connection="alpaca-live-trade", symbol="AAPL", side="buy", notional=500)
    result = json.loads(raw)
    frame = _live_action_frame_from_tool_result(SimpleNamespace(
        event_type="item.completed", session_id="local",
        data={"kind": "tool.completed" if state == "new" else "tool.failed",
              "item": {"name": "trading_place_order", "content": raw[:200]}},
    ))
    assert frame and result["live_action"]["audit_id"] in frame and result["live_action"]["kind"] in frame
    assert len(sent) == 1, result
    assert result["client_order_id"] == sent[0]["client_order_id"]
    assert len(counts) == int(state == "new")
    assert "private-data" not in str(result) + live_audit.audit_ledger_path().read_text()
    if state in {"timeout", "mismatch"}:
        assert result["live_action"]["kind"] == "order_submit_unconfirmed"
        assert result["outcome"] == "unknown" and result["recovery_pending"]
        assert load_pending_action("alpaca").client_order_id == sent[0]["client_order_id"]
        if state == "timeout":
            for code in ("pending_action_needs_revalidation", "pending_action_resolved_terminal"):
                checked = json.loads(TradingPlaceOrderTool().execute(
                    connection="alpaca-live-trade", symbol="AAPL", side="buy", notional=500))
                assert checked["status"] == "blocked" and checked["reason_code"] == code
            assert len(sent) == len(counts) == 1 and len(lookups) == 2
            assert load_pending_action("alpaca") is None
    else:
        assert result["status"] == ("ok" if state == "new" else "error")
        assert result["live_action"]["kind"] == ("order_placed" if state == "new" else "order_rejected")
        assert load_pending_action("alpaca") is None


@pytest.mark.parametrize("scenario", ["switched", "mid_read", "route_roundtrip", "paper", "legacy"])
def test_recovery_requires_original_live_account(monkeypatch, scenario):
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    path = pending_action_path("alpaca")
    assert "acct-1" not in path.read_text()
    connector.lookup_result = _exact_order(action, status="canceled")
    if scenario == "switched":
        connector._balance["account"]["account_number"] = "acct-2"
    elif scenario == "route_roundtrip":
        route = ["first"]
        connector.credential_route = lambda: route[0]
        snapshot = connector.get_account_snapshot

        def lookup(config, **kwargs):
            route[0] = "second"
            return connector.lookup_result

        def read_account(config):
            route[0] = "first"
            return snapshot(config)

        connector.get_order_by_client_order_id = lookup
        connector.get_account_snapshot = read_account
    elif scenario == "paper":
        connector._balance["is_paper"] = True
    elif scenario == "legacy":
        payload = json.loads(path.read_text())
        payload.pop("account_digest", None)
        payload["schema_version"] = 1
        path.write_text(json.dumps(payload))
    else:
        def switch(config, **kwargs):
            connector._balance["account"]["account_number"] = "acct-2"
            return connector.lookup_result
        connector.get_order_by_client_order_id = switch
    monkeypatch.setattr(gate, "increment_daily_count", lambda *a: pytest.fail("wrong account counted"))
    result = _place(connector)
    assert result["reason_code"] == "pending_action_unresolved"
    assert path.exists() and len(connector.placed) == 1 and not connector.lookups


@pytest.mark.parametrize("partial", [False, True])
def test_working_recovery_advances_to_terminal_once(monkeypatch, partial):
    _patch_gate(monkeypatch, mandate=_mandate())
    counts = []
    monkeypatch.setattr(gate, "increment_daily_count", lambda b, aid: counts.append(aid))
    connector = _LostResponseConnector()
    _place(connector, quantity=10, notional=None)
    action = load_pending_action("alpaca")
    if partial:
        connector._positions = {"status": "ok", "positions": [{"symbol": "AAPL", "quantity": 3}]}
        connector.lookup_result = _exact_order(action, status="partially_filled", filled_qty="3")
    else:
        connector.lookup_result = _exact_order(action)
    assert _place(connector)["reason_code"] == "pending_action_needs_revalidation"
    for change in ({"broker_order_id": "another"}, {"submitted_at": "2026-08-25T01:00:00Z"}):
        connector.lookup_result = _exact_order(action, status="canceled", **change)
        assert _place(connector)["reason_code"] == "pending_action_unresolved"
        assert load_pending_action("alpaca").broker_order_id == "broker-1"
    if partial:
        connector.lookup_result = _exact_order(action, status="canceled", filled_qty="0")
        assert _place(connector)["reason_code"] == "pending_action_unresolved"
        connector._positions = {"status": "ok", "positions": [{"symbol": "AAPL", "quantity": 10}]}
        connector.lookup_result = _exact_order(action, status="filled", filled_qty="10")
    else:
        connector.lookup_result = _exact_order(action, status="canceled")
    result = _place(connector)
    assert result["status"] == "blocked" and result["recovery_pending"] is False
    assert result["reason_code"] == ("pending_action_resolved_fill" if partial else "pending_action_resolved_terminal")
    assert load_pending_action("alpaca") is None and counts == [action.action_id]
    assert len(connector.placed) == 1


@pytest.mark.parametrize("method", ["get_open_orders", "get_positions", "get_account_snapshot"])
@pytest.mark.parametrize("conflict", [
    {"profile": "paper"}, {"environment": "paper"}, {"partial": True},
    {"error_code": "account_changed"}, {"complete": False}, {"account_number": "other"},
])
def test_mixed_live_book_never_reaches_dispatch(monkeypatch, method, conflict):
    _patch_gate(monkeypatch, mandate=_mandate())
    conn = _FakeConnector()
    original = getattr(conn, method)
    monkeypatch.setattr(conn, method, lambda cfg: {**original(cfg), **conflict})
    result = _place(conn)
    assert result["status"] == "blocked"
    assert conn.placed == []
    assert load_pending_action("alpaca") is None


@pytest.mark.parametrize("conflict", [
    {"environment": "paper"}, {"is_paper": True}, {"partial": True},
    {"account_number": "another"}, {"account": {"account_number": "another"}},
    {"order": {"environment": "paper"}}, {"order": {"account_number": "another"}},
])
def test_recovery_rejects_conflicting_lookup_scope(monkeypatch, conflict):
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _LostResponseConnector()
    _place(connector)
    action = load_pending_action("alpaca")
    lookup = _exact_order(action, status="canceled")
    if "order" in conflict:
        lookup["order"].update(conflict["order"])
    else:
        lookup.update(conflict)
    connector.lookup_result = lookup
    monkeypatch.setattr(gate, "increment_daily_count", lambda *a, **kw: pytest.fail("unexpected count"))
    assert _place(connector)["reason_code"] == "pending_action_unresolved"
    assert load_pending_action("alpaca") == action
    assert len(connector.placed) == 1


@pytest.mark.parametrize("change", [
    {"symbol": "MSFT"}, {"symbol": None}, {"status": "partial"}, {"partial": True},
    {"is_demo": True}, {"quote": {"code": "US.MSFT", "last": 1}},
    {"quote": {"last": True}}, {"quote": {"last": "1_0"}},
    {"quote": {"last": "NaN", "bid": 1}}, {"quote": {"last": "Infinity"}},
    {"quote": {"last": 1, "ask": 120}},
])
def test_live_quantity_cannot_use_unrelated_or_understated_quote(monkeypatch, change):
    _patch_gate(monkeypatch, mandate=_mandate(max_order=500.0))
    conn = _FakeConnector()
    conn.get_quote = lambda *a, **kw: {"status": "ok", "symbol": "AAPL", "quote": {"last": 1}, **change}
    monkeypatch.setattr("src.live.enforcement.last_price_usd", lambda *args: pytest.fail("unrelated loader"))
    result = gate.execute_live_order(
        broker="alpaca", connector_module=conn, config=object(),
        intent=_intent(notional=None, qty=5.0),
        place_kwargs={"symbol": "AAPL", "side": "buy", "quantity": 5.0},
    )
    assert result["status"] == "blocked"
    assert not conn.placed and load_pending_action("alpaca") is None


@pytest.mark.parametrize("quote,price", [
    ({"last": "110", "ask": "112.50", "bid": 109, "close": 150}, 112.5),
    ({"last": 111, "ask": 110, "bid": 109}, 111),
    ({"last": None, "ask": "0.0000", "bid": "101.50"}, 101.5),
    ({"last": 0, "close": "102.50"}, 102.5),
    ({"ask": False, "bid": 20}, None),
    ({"last": "inf"}, None),
    ({"last": 0, "ask": 0}, None),
])
def test_live_buy_valuation_uses_current_prices_before_close(quote, price):
    connector = _FakeConnector()
    connector.get_quote = lambda symbol, **kw: {"status": "ok", "symbol": symbol, "quote": quote}
    assert gate._connector_quote_price(connector, None, "AAPL", buy=True) == price


def test_sdk_rejects_future_consent(monkeypatch):
    from dataclasses import replace

    mandate = _mandate()
    _patch_gate(monkeypatch, mandate=replace(mandate, consent=replace(
        mandate.consent, created_at="2998-01-01T00:00:00Z",
    )))
    connector = _FakeConnector()
    result = _place(connector)
    assert result["status"] == "blocked" and result["requires_reauthorization"]
    assert connector.placed == []


def test_sdk_invalid_daily_counter_prevents_forward(monkeypatch):
    _patch_gate(monkeypatch, mandate=_mandate())

    def unreadable(broker):
        raise gate.DailyCountError("invalid daily order count")

    monkeypatch.setattr(gate, "read_daily_count", unreadable)
    connector = _FakeConnector()
    result = _place(connector)
    assert result["status"] == "blocked" and "daily" in result["reason"]
    assert not connector.placed


@pytest.mark.parametrize("broker", ["alpaca", "tiger", "futu", "okx", "binance", "mt5"])
@pytest.mark.parametrize("case", ["halt", "expired", "switched", "malformed", "unbound", "revoked", "wrong_broker"])
def test_live_cancel_preserves_account_binding(monkeypatch, broker, case):
    from src.trading.connectors.futu.sdk import FutuConfig
    from src.trading.connectors.mt5._client import _account_scope

    sent, audit = [], []
    cfg = SimpleNamespace(profile="live", environment="live", account="12345678", login=12345678, server="real")
    ref = cfg.account
    if broker == "futu":
        cfg = FutuConfig(profile="live", acc_id=17 if case == "switched" else 0)
    elif broker == "mt5":
        ref = _account_scope(cfg)
    elif broker in ("okx", "binance"):
        ref = "a" * 64
    if case == "switched" and broker != "futu":
        ref = "b" * 64
    mandate = _mandate()
    consent = replace(mandate.consent, broker="other" if case == "wrong_broker" else broker,
                      account_ref="" if case == "unbound" else ref,
                      expires_at="2026-01-02T00:00:00+00:00" if case == "expired" else mandate.consent.expires_at)
    mandate = replace(mandate, consent=consent)
    if case == "malformed":
        directory = live_paths.broker_dir(broker)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "mandate.json").write_text("{")
        mandate = None
    calls = []

    def load(name):
        calls.append(name)
        return None if case == "revoked" and len(calls) > 1 else mandate

    monkeypatch.setattr(gate, "load_mandate", load)
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: True)
    monkeypatch.setattr(gate, "write_live_action", lambda event, **kw: audit.append(event) or {"audited": True})
    monkeypatch.setattr(service, "_sdk_config", lambda *args: cfg)

    def snapshot(config):
        return {"status": "ok", "account_scope": "a" * 64, "is_testnet": False,
                "account": {"account_number": "12345678", "trading_blocked": True},
                "is_paper": False, "is_demo": False, "spot_mode": True, "can_trade": False}

    def cancel(config, order_id, **kwargs):
        sent.append(config)
        return {"status": "ok", "cancel_state": "requested", "cancellation_confirmed": False, "order_id": order_id}

    module = SimpleNamespace(get_account_snapshot=snapshot, cancel_order=cancel)
    monkeypatch.setattr(service, "_sdk_module", lambda name: module)
    result = service.cancel_order("17", f"{broker}-live-trade", symbol="BTC-USDT")
    if case in ("halt", "expired"):
        assert len(sent) == 1 and result["cancel_state"] == "requested"
        if broker == "futu":
            assert sent[0].acc_id == 12345678
        assert audit[0].kind == "order_cancel_requested"
    else:
        assert not sent and result["status"] == "blocked"
        assert audit[0].outcome == "blocked" and audit[0].remote_tool == "cancel_order"


@pytest.mark.parametrize("method,conflict", [
    ("get_account_snapshot", {"profile_id": "alpaca-paper-sdk"}),
    ("get_positions", {"config": {"is_paper": True}}),
    ("get_open_orders", {"transport": "remote_mcp"}),
    ("get_account_snapshot", {"config": {"account_number": "other"}}),
    ("get_positions", {"success": False}),
    ("get_open_orders", {"profile_id": "tiger-live-trade"}),
])
def test_contradictory_live_book_never_reaches_submit(monkeypatch, method, conflict):
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _FakeConnector()
    read = getattr(connector, method)
    monkeypatch.setattr(connector, method, lambda config: {**read(config), **conflict})
    assert _place(connector)["status"] == "blocked"
    assert not connector.placed and load_pending_action("alpaca") is None


@pytest.mark.parametrize("conflict", [
    {"profile_id": "alpaca-paper-trade"}, {"profile": "live-readonly"},
    {"account": "other"}, {"config": {"environment": "paper"}},
    {"connector": "tiger"}, {"is_paper": True}, {"success": False},
    {"order_evidence": {"account_number": "other"}}, {"order_evidence": {"is_paper": True}},
])
def test_conflicting_submit_keeps_original_account_recovery(monkeypatch, conflict):
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _FakeConnector()
    place = connector.place_order

    def submit(config, **kwargs):
        receipt = place(config, **kwargs)
        return {**receipt, **conflict, "order_evidence": {**receipt["order_evidence"], **conflict.get("order_evidence", {})}}

    monkeypatch.setattr(connector, "place_order", submit)
    result = _place(connector)
    assert result["reason_code"] == "pending_action_unresolved"
    pending = load_pending_action("alpaca")
    assert pending.phase == "pending_write"
    connector.lookup_result = dict(_exact_order(pending), profile_id="alpaca-paper-sdk")
    assert _place(connector)["reason_code"] == "pending_action_unresolved"
    assert len(connector.placed) == 1
    assert load_pending_action("alpaca").action_id == pending.action_id


@pytest.mark.parametrize("conflict", [
    {"profile_id": "tiger-paper-trade"}, {"account": "other"}, {"is_paper": True},
    {"profile": "live-readonly"}, {"config": {"connector": "alpaca"}}, {"ok": False},
])
def test_conflicting_live_cancellation_is_not_success(monkeypatch, conflict):
    monkeypatch.setattr(gate, "_audit_action", lambda *args, **kwargs: kwargs)
    receipt = {"status": "ok", "cancel_state": "requested", "order_id": "17", "cancellation_confirmed": False}
    mandate = _mandate()
    mandate = replace(mandate, consent=replace(mandate.consent, broker="tiger"))
    result = gate._execute_and_audit_live_action(
        broker="tiger", session_id="offline", remote_tool="cancel_order", mandate=mandate,
        intent=None, execute_fn=lambda: {**receipt, **conflict}, audit_request={"order_id": "17"},
        checked=[], audit_kind="order_cancelled",
    )
    assert result["cancel_state"] == "unknown"
    assert result[gate.LIVE_ACTION_RESULT_KEY]["kind"] == "order_cancel_unconfirmed"


def test_conflicting_tap_denial_keeps_pending_action(monkeypatch):
    _patch_gate(monkeypatch, mandate=_mandate())
    connector = _FakeConnector()

    def deny(config, **kwargs):
        return {"status": "error", "via": "tap", "tap_decision": "denied",
                "client_order_id": kwargs["client_order_id"], "is_paper": True}

    monkeypatch.setattr(connector, "place_order", deny)
    assert _place(connector)["reason_code"] == "pending_action_unresolved"
    assert load_pending_action("alpaca").phase == "pending_write"


@pytest.mark.parametrize("conflict", [
    {}, {"account_digest": "wrong"}, {"account_number": "acct-2"}, {"account": "acct-2"}, {"profile_id": "alpaca-paper-sdk"},
    {"is_paper": True}, {"environment": "paper"}, {"nextPageToken": "more"}, {"hasMore": True},
    {"config": {"account_number": "acct-2"}}, {"partial": True}, {"complete": False},
])
def test_gate_checks_each_position_before_submit(monkeypatch, conflict):
    _patch_gate(monkeypatch, mandate=_mandate())
    position = {"symbol": "AAPL", "quantity": 25, "market_value": 2500, "side": "long",
                "account_number": "acct-1", **conflict}
    connector = _FakeConnector(positions={"status": "ok", "positions": [position]})
    result = gate.execute_live_order(
        broker="alpaca", connector_module=connector, config=object(),
        intent=_intent(notional=500.0), place_kwargs={"symbol": "AAPL", "side": "buy", "notional": 500.0},
    )
    if conflict:
        assert result["status"] == "blocked" and not connector.placed
        assert load_pending_action("alpaca") is None
    else:
        assert result["status"] == "ok" and len(connector.placed) == 1


def test_sdk_ambiguous_on_disk_count_stops_before_forward(monkeypatch):
    from src.live import daily_count

    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "read_daily_count", daily_count.read_daily_count)
    path = live_paths.broker_dir("alpaca") / "trade_counter.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = '{"date":"' + daily_count._utc_today() + '","count":100,"count":0}'
    path.write_text(raw)
    connector = _FakeConnector()
    result = _place(connector)
    assert result["status"] == "blocked" and "daily" in result["reason"]
    assert not connector.placed and load_pending_action("alpaca") is None
    assert path.read_text() == raw
