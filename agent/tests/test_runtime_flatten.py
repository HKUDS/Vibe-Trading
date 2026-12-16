"""Tests for the preemptive kill-switch sweep (src/live/runtime/flatten.py).

SPEC §7.5 component 6. Verifies cancel-then-flatten ordering, the cancel-only
default when the mandate forbids flatten, the no-retry-on-error contract
(SPEC §8.5), and that every broker call is audited.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.live import audit, paths
from src.live.runtime import flatten


class _Broker:
    """In-memory broker stub recording the order of injected calls."""

    def __init__(
        self,
        open_orders: list[dict[str, Any]],
        positions: list[dict[str, Any]],
        fail_on: set[str] | None = None,
    ) -> None:
        self._open_orders = open_orders
        self._positions = positions
        self._fail_on = fail_on or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def read_open_orders(self) -> list[dict[str, Any]]:
        return list(self._open_orders)

    def read_positions(self) -> list[dict[str, Any]]:
        return list(self._positions)

    def submit(self, request: dict[str, Any]) -> dict[str, Any]:
        action = request.get("action", "")
        key = request.get("order_id") or request.get("symbol") or action
        self.calls.append((action, request))
        if key in self._fail_on:
            raise RuntimeError(f"broker rejected {key}")
        if action == "cancel":
            return {"state": "cancelled", "order_id": key}
        return {"state": "accepted", "order_id": "close-1", "symbol": key, "side": request["side"]}


@pytest.fixture
def live_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the live runtime root at an isolated tmp dir."""
    monkeypatch.setattr(paths, "get_runtime_root", lambda: tmp_path)
    return tmp_path


def _read_ledger() -> list[dict[str, Any]]:
    path = audit.audit_ledger_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_cancel_only_default_when_mandate_absent(live_runtime: Path) -> None:
    # No mandate on file → fail-closed to cancel-only; positions untouched.
    broker = _Broker(
        open_orders=[{"order_id": "o1"}, {"order_id": "o2"}],
        positions=[{"symbol": "NVDA", "qty": 3}],
    )
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders
    )
    assert report["cancelled_order_ids"] == ["o1", "o2"]
    assert report["flatten_orders_submitted"] == []
    assert report["flatten_skipped_reason"] is not None
    # Only cancels were submitted — no flatten/close calls.
    assert all(action == "cancel" for action, _ in broker.calls)


def test_cancel_then_flatten_order(live_runtime: Path) -> None:
    broker = _Broker(
        open_orders=[{"order_id": "o1"}],
        positions=[{"symbol": "NVDA", "qty": 3}, {"symbol": "AAPL", "qty": -2}],
    )
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    # Cancels MUST precede flattens.
    actions = [action for action, _ in broker.calls]
    assert actions == ["cancel", "close", "close"]
    assert report["cancelled_order_ids"] == ["o1"]
    submitted = report["flatten_orders_submitted"]
    # Long closed by sell, short closed by buy.
    by_symbol = {s["symbol"]: s for s in submitted}
    assert by_symbol["NVDA"]["side"] == "sell" and by_symbol["NVDA"]["qty"] == 3
    assert by_symbol["AAPL"]["side"] == "buy" and by_symbol["AAPL"]["qty"] == 2
    assert report["flatten_skipped_reason"] is None


def test_zero_qty_position_skipped(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[], positions=[{"symbol": "GME", "qty": 0}])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert report["flatten_orders_submitted"] == []
    assert broker.calls == []


def test_errored_cancel_is_not_retried(live_runtime: Path) -> None:
    broker = _Broker(
        open_orders=[{"order_id": "o1"}, {"order_id": "o2"}],
        positions=[],
        fail_on={"o1"},
    )
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders
    )
    # o1 failed once and was NOT retried; o2 still cancelled.
    assert [r for r in broker.calls if r[1].get("order_id") == "o1"] == [
        ("cancel", {"action": "cancel", "order_id": "o1"})
    ]
    assert report["cancelled_order_ids"] == ["o2"]
    assert report["errors"] == [
        {"phase": "cancel", "order_id": "o1", "error": "broker rejected o1"}
    ]


def test_errored_flatten_is_not_retried(live_runtime: Path) -> None:
    broker = _Broker(
        open_orders=[],
        positions=[{"symbol": "NVDA", "qty": 3}, {"symbol": "AAPL", "qty": 1}],
        fail_on={"NVDA"},
    )
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    nvda_calls = [r for r in broker.calls if r[1].get("symbol") == "NVDA"]
    assert len(nvda_calls) == 1  # errored once, not retried
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == ["AAPL"]
    assert report["errors"] == [
        {"phase": "flatten", "symbol": "NVDA", "error": "broker rejected NVDA"}
    ]


def test_every_action_is_audited(live_runtime: Path) -> None:
    broker = _Broker(
        open_orders=[{"order_id": "o1"}],
        positions=[{"symbol": "NVDA", "qty": 2}],
        fail_on={"o1"},
    )
    flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    records = _read_ledger()
    # One audit per broker call: failed cancel (rejected) + accepted flatten.
    kinds = sorted(r["kind"] for r in records)
    assert kinds == ["order_placed", "order_rejected"]
    rejected = next(r for r in records if r["kind"] == "order_rejected")
    assert rejected["remote_tool"] == "cancel_equity_order"
    assert rejected["outcome"] == "error"
    assert rejected["error"] == "broker rejected o1"
    placed = next(r for r in records if r["kind"] == "order_placed")
    assert placed["remote_tool"] == "place_equity_order"
    assert placed["outcome"] == "accepted"
    assert placed["server"] == "robinhood"


def test_read_failure_recorded_not_raised(live_runtime: Path) -> None:
    def boom_orders() -> list[dict[str, Any]]:
        raise RuntimeError("read failed")

    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, boom_orders
    )
    assert {"phase": "read_open_orders", "error": "read failed"} in report["errors"]


def test_mandate_flatten_flag_honored(
    live_runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    class _Mandate:
        schema_version = 1
        consent = SimpleNamespace(created_at="2020-01-01T00:00:00Z", expires_at="2099-01-01T00:00:00Z")
        flatten_on_halt = True

    monkeypatch.setattr(flatten, "load_mandate", lambda broker: _Mandate)
    broker = _Broker(open_orders=[], positions=[{"symbol": "NVDA", "qty": 1}])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders
    )
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == ["NVDA"]
    assert report["flatten_skipped_reason"] is None


def test_error_envelope_read_open_orders_recorded_not_raised(
    live_runtime: Path,
) -> None:
    # MCPServerAdapter.call_tool returns an error envelope instead of raising;
    # the sweep must reject it as a structured read error, not crash while
    # iterating the mapping's string keys.
    broker = _Broker(open_orders=[{"order_id": "o1"}], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: _error_envelope("open orders"),
    )
    assert {
        "phase": "read_open_orders",
        "error": "connection reset while cancelling open orders",
    } in report["errors"]
    assert broker.calls == []  # nothing was cancelled


def test_error_envelope_read_positions_recorded_not_raised(
    live_runtime: Path,
) -> None:
    broker = _Broker(open_orders=[], positions=[{"symbol": "NVDA", "qty": 1}])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        lambda: _error_envelope("positions"),
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert {
        "phase": "read_positions",
        "error": "connection reset while cancelling positions",
    } in report["errors"]
    assert broker.calls == []  # no close order was submitted


def test_non_list_read_rejected_without_iterating(live_runtime: Path) -> None:
    # A dict-shaped read result (e.g. a wrapped payload) must be rejected
    # safely rather than iterated as a mapping.
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: {"orders": [{"order_id": "o1"}]},
    )
    read_errors = [e for e in report["errors"] if e["phase"] == "read_open_orders"]
    assert read_errors and "got dict" in read_errors[0]["error"]
    assert broker.calls == []


def test_invalid_read_entries_skipped_safely(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[{"order_id": "o1"}], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: ["o1", {"order_id": "o2"}, 42],
    )
    assert report["cancelled_order_ids"] == ["o2"]  # only the dict entry
    assert any(
        e["phase"] == "read_open_orders" and "invalid entry" in e["error"]
        for e in report["errors"]
    )


def test_adapter_ok_envelope_open_orders_unwrapped(live_runtime: Path) -> None:
    # A REAL successful MCPServerAdapter response is {"status": "ok",
    # "data": ...} — the sweep must decode it, not treat it as a failure
    # ("expected a list of records, got dict"), or the halt action never runs.
    broker = _Broker(open_orders=[{"order_id": "o1"}], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: {"status": "ok", "data": {"orders": [{"order_id": "o1"}]}},
    )
    assert report["cancelled_order_ids"] == ["o1"]
    assert report["errors"] == []
    assert report["side_effects_attempted"] is True


def test_adapter_ok_envelope_positions_unwrapped(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        lambda: {"status": "ok", "data": {"positions": [{"symbol": "NVDA", "qty": 3}]}},
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == ["NVDA"]
    assert report["errors"] == []
    assert report["side_effects_attempted"] is True


def test_adapter_ok_envelope_bare_list_data_unwrapped(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: {"status": "ok", "data": [{"order_id": "o1"}]},
    )
    assert report["cancelled_order_ids"] == ["o1"]


def test_adapter_ok_envelope_missing_pinned_key_rejected(live_runtime: Path) -> None:
    # A wrapper dict without the pinned key must NOT be accepted generically
    # (metadata would become fake broker records).
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        lambda: {"status": "ok", "data": {"foo": [{"order_id": "o1"}]}},
    )
    assert any(
        e["phase"] == "read_open_orders" and "unexpected broker response" in e["error"]
        for e in report["errors"]
    )
    assert broker.calls == []
    assert report["side_effects_attempted"] is False


def test_read_failure_but_flatten_attempted_sets_side_effects_flag(
    live_runtime: Path,
) -> None:
    # The reviewer's sequence: order read fails, position read succeeds, a
    # close is submitted. side_effects_attempted must be True so the runner
    # latches — replaying that close after restart would be a duplicate.
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        lambda: {"status": "ok", "data": {"positions": [{"symbol": "NVDA", "qty": 3}]}},
        lambda: _error_envelope("open orders"),
        allow_flatten=True,
    )
    assert {"phase": "read_open_orders", "error": "connection reset while cancelling open orders"} in report["errors"]
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == ["NVDA"]
    assert report["side_effects_attempted"] is True


def test_all_reads_failed_no_side_effects_flag(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        lambda: _error_envelope("positions"),
        lambda: _error_envelope("open orders"),
        allow_flatten=True,
    )
    assert report["side_effects_attempted"] is False
    assert broker.calls == []


def _error_envelope(key: str) -> dict[str, Any]:
    """The shape MCPServerAdapter.call_tool returns instead of raising."""
    return {
        "status": "error",
        "server": "robinhood",
        "remote_tool": "cancel_equity_order",
        "tool": "cancel_equity_order",
        "error": f"connection reset while cancelling {key}",
        "error_type": "ConnectionError",
    }


def test_error_envelope_cancel_is_not_a_success(live_runtime: Path) -> None:
    # A broker failure that comes back as an envelope must not be recorded
    # as a cancelled order: the resting order is still live.
    broker = _Broker(
        open_orders=[{"order_id": "o1"}, {"order_id": "o2"}], positions=[]
    )
    real_submit = broker.submit

    def submit(request: dict[str, Any]) -> dict[str, Any]:
        if request.get("order_id") == "o1":
            return _error_envelope("o1")
        return real_submit(request)

    report = flatten.flatten_and_cancel(
        "robinhood", submit, broker.read_positions, broker.read_open_orders
    )
    assert report["cancelled_order_ids"] == ["o2"]
    assert report["errors"] == [
        {
            "phase": "cancel",
            "order_id": "o1",
            "error": "connection reset while cancelling o1",
        }
    ]
    rejected = [r for r in _read_ledger() if r["kind"] == "order_rejected"]
    assert len(rejected) == 1
    assert rejected[0]["outcome"] == "error"
    assert rejected[0]["error"] == "connection reset while cancelling o1"
    assert rejected[0]["broker_response"]["status"] == "error"


def test_error_envelope_flatten_is_not_a_success(live_runtime: Path) -> None:
    broker = _Broker(
        open_orders=[],
        positions=[{"symbol": "NVDA", "qty": 3}, {"symbol": "AAPL", "qty": 1}],
    )
    real_submit = broker.submit

    def submit(request: dict[str, Any]) -> dict[str, Any]:
        if request.get("symbol") == "NVDA":
            return _error_envelope("NVDA")
        return real_submit(request)

    report = flatten.flatten_and_cancel(
        "robinhood",
        submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == ["AAPL"]
    assert report["errors"] == [
        {
            "phase": "flatten",
            "symbol": "NVDA",
            "error": "connection reset while cancelling NVDA",
        }
    ]


def test_nested_broker_error_cancel_is_not_a_success(live_runtime: Path) -> None:
    # MCP transport succeeded but the broker rejected inside its own payload
    # ({"status": "ok", "data": {"status": "error", ...}}): the order stays
    # live, so it must NOT be recorded as cancelled.
    broker = _Broker(open_orders=[{"order_id": "o1"}, {"order_id": "o2"}], positions=[])
    real_submit = broker.submit

    def submit(request: dict[str, Any]) -> dict[str, Any]:
        if request.get("order_id") == "o1":
            return {
                "status": "ok",
                "data": {"status": "error", "error": "broker rejected o1"},
            }
        return real_submit(request)

    report = flatten.flatten_and_cancel(
        "robinhood", submit, broker.read_positions, broker.read_open_orders
    )
    assert report["cancelled_order_ids"] == ["o2"]  # only the accepted one
    assert {
        "phase": "cancel",
        "order_id": "o1",
        "error": "broker rejected o1",
    } in report["errors"]
    assert report["side_effects_attempted"] is True  # submitted, just rejected


def test_nested_broker_error_flatten_is_not_a_success(live_runtime: Path) -> None:
    broker = _Broker(open_orders=[], positions=[{"symbol": "NVDA", "qty": 3}])
    real_submit = broker.submit

    def submit(request: dict[str, Any]) -> dict[str, Any]:
        if request.get("symbol") == "NVDA":
            return {
                "status": "ok",
                "data": {"ok": False, "message": "insufficient buying power"},
            }
        return real_submit(request)

    report = flatten.flatten_and_cancel(
        "robinhood",
        submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert report["flatten_orders_submitted"] == []
    assert {
        "phase": "flatten",
        "symbol": "NVDA",
        "error": "insufficient buying power",
    } in report["errors"]
    assert report["side_effects_attempted"] is True


# --- fail-open hardening on the kill-switch path ---------------------------
# A failure that only concerns the audit file must not abort the sweep: the
# runner latches a failed sweep permanently (runner.py:697-726), so an escaping
# exception here disables the kill-switch for this process and every restart.


def test_audit_write_failure_does_not_abort_sweep(
    live_runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # write_live_action does real I/O (mkdir/json.dumps/open/write); a disk
    # fault must cost us an audit line, not the sweep.
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(flatten, "write_live_action", boom)
    broker = _Broker(
        open_orders=[{"order_id": "o1"}, {"order_id": "o2"}],
        positions=[{"symbol": "NVDA", "qty": 3}, {"symbol": "AAPL", "qty": -2}],
    )
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    # Every order and every position was still acted on despite the audit fault.
    assert [action for action, _ in broker.calls] == [
        "cancel",
        "cancel",
        "close",
        "close",
    ]
    assert report["cancelled_order_ids"] == ["o1", "o2"]
    assert [s["symbol"] for s in report["flatten_orders_submitted"]] == [
        "NVDA",
        "AAPL",
    ]
    assert report["errors"] == []
    assert report["side_effects_attempted"] is True


@pytest.mark.parametrize("bad_order", [{"order_id": None}, {"order_id": ""}, {"order_id": "   "}, {}])
def test_missing_or_blank_order_id_is_not_submitted(
    live_runtime: Path, bad_order: dict[str, Any]
) -> None:
    # A cancel keyed on a missing/blank id would be recorded as a successful
    # cancellation of an order that is still resting.
    broker = _Broker(open_orders=[bad_order, {"order_id": "o2"}], positions=[])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders
    )
    assert broker.calls == [("cancel", {"action": "cancel", "order_id": "o2"})]
    assert report["cancelled_order_ids"] == ["o2"]
    assert any(
        e["phase"] == "cancel" and "missing or invalid order_id" in e["error"]
        for e in report["errors"]
    )


@pytest.mark.parametrize(
    "dirty_qty",
    ["n/a", "", None, float("nan"), float("inf"), {"a": 1}, True, 10**400],
    ids=["str", "blank", "none", "nan", "inf", "dict", "bool", "overflow"],
)
def test_dirty_position_qty_is_recorded_and_sweep_continues(
    live_runtime: Path, dirty_qty: Any
) -> None:
    # ValueError/TypeError from a bare float() escaped the loop and left every
    # later position unflattened; NaN slipped past the zero/sign checks and
    # reached the broker as a real market order size.
    broker = _Broker(
        open_orders=[],
        positions=[{"symbol": "DIRTY", "qty": dirty_qty}, {"symbol": "NVDA", "qty": 3}],
    )
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert [
        r[1]["symbol"] for r in broker.calls if r[0] == "close"
    ] == ["NVDA"]
    for request in (r[1] for r in broker.calls):
        qty = request.get("qty")
        assert qty is not None and qty > 0
    assert report["flatten_orders_submitted"] == [
        {"symbol": "NVDA", "qty": 3.0, "side": "sell", "response": {"state": "accepted", "order_id": "close-1", "symbol": "NVDA", "side": "sell"}}
    ]
    assert any(
        e["phase"] == "flatten"
        and e["symbol"] == "DIRTY"
        and "invalid or missing position qty" in e["error"]
        for e in report["errors"]
    )


def test_missing_qty_field_is_an_error_not_a_silent_zero(
    live_runtime: Path,
) -> None:
    # `float(position.get("qty", 0) or 0)` folded an absent field into a genuine
    # zero position, so the report looked clean while exposure stayed open.
    broker = _Broker(open_orders=[], positions=[{"symbol": "NVDA"}])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert report["flatten_orders_submitted"] == []
    assert any(
        e["phase"] == "flatten" and "invalid or missing position qty" in e["error"]
        for e in report["errors"]
    )


def test_zero_qty_still_skipped_without_error(live_runtime: Path) -> None:
    # The genuine zero position stays a clean skip — distinct from bad data.
    broker = _Broker(open_orders=[], positions=[{"symbol": "GME", "qty": 0}])
    report = flatten.flatten_and_cancel(
        "robinhood",
        broker.submit,
        broker.read_positions,
        broker.read_open_orders,
        allow_flatten=True,
    )
    assert report["flatten_orders_submitted"] == []
    assert report["errors"] == []


@pytest.mark.parametrize("symbol", [None, "", "  ", True, {"symbol": "AAPL"}])
def test_invalid_symbol_never_reaches_a_close_submission(live_runtime, symbol) -> None:
    broker = _Broker([], [{"symbol": symbol, "qty": 1}, {"symbol": "AAPL", "qty": -2}])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders,
        allow_flatten=True,
    )
    assert [request["symbol"] for _, request in broker.calls] == ["AAPL"]
    assert report["flatten_orders_submitted"][0]["side"] == "buy"
    assert any(error["phase"] == "flatten" and "symbol" in error["error"] for error in report["errors"])


@pytest.mark.parametrize(("version", "expiry"), [
    (999, "2099-01-01T00:00:00Z"),
    (1, "2001-01-01T00:00:00Z"),
    (1, "invalid"),
])
def test_unusable_mandate_only_cancels(live_runtime, monkeypatch, version, expiry):
    from types import SimpleNamespace

    mandate = SimpleNamespace(
        schema_version=version, consent=SimpleNamespace(created_at="2000-01-01T00:00:00Z", expires_at=expiry), flatten_on_halt=True,
    )
    monkeypatch.setattr(flatten, "load_mandate", lambda broker: mandate)
    broker = _Broker(open_orders=[{"order_id": "a"}], positions=[{"symbol": "NVDA", "qty": 1}])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders
    )
    assert report["flatten_orders_submitted"] == []
    assert report["cancelled_order_ids"] == ["a"]


@pytest.mark.parametrize("change", ["new_account", "expired", "removed", "future", "after_first", "cancel"])
def test_sweep_never_reuses_records_under_another_mandate(live_runtime, monkeypatch, change):
    from dataclasses import replace
    from tests.test_mandate_enforcement import _mandate

    original = replace(_mandate(), flatten_on_halt=True)
    other = replace(original, consent=replace(original.consent, account_ref="different"))
    active = [original]
    if change == "future":
        active[0] = replace(original, consent=replace(original.consent, created_at="2098-01-01T00:00:00Z"))
    monkeypatch.setattr(flatten, "load_mandate", lambda broker: active[0])
    broker = _Broker(open_orders=[], positions=[{"symbol": "AAPL", "qty": 1}, {"symbol": "MSFT", "qty": 2}])

    def orders():
        if change == "cancel":
            active[0] = other
            return [{"order_id": "old"}]
        return []

    def positions():
        if change == "new_account":
            active[0] = other
        if change == "removed":
            active[0] = None
        if change == "expired":
            monkeypatch.setattr(flatten, "consent_current", lambda *args: False)
        return broker.read_positions()

    def submit(request):
        if change == "after_first":
            active[0] = other
        return broker.submit(request)

    report = flatten.flatten_and_cancel("robinhood", submit, positions, orders)
    assert len(broker.calls) == int(change == "after_first")
    assert report["side_effects_attempted"] == bool(broker.calls)
    assert report["flatten_skipped_reason"]
    if change != "future":
        assert report["errors"]


def test_duplicate_records_never_repeat_or_guess_a_close(live_runtime):
    broker = _Broker(
        [{"order_id": "o1"}, {"order_id": "o1"}],
        [{"symbol": "NVDA", "qty": 3}, {"symbol": "AAPL", "qty": -1, "broker_type": "short"},
         {"symbol": " nvda ", "qty": 2}],
    )
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders, allow_flatten=True,
    )
    assert [request.get("order_id") or request["symbol"] for _, request in broker.calls] == ["o1", "AAPL"]
    assert report["flatten_orders_submitted"][0]["side"] == "buy"
    assert any("duplicate" in e["error"] and "NVDA" in e["error"] for e in report["errors"])


@pytest.mark.parametrize("direction,qty", [
    ("long", -1), ("short", 1), ("boxed", 1), ("boxed", 0), ("empty", 2), ("unknown", 1), (None, 1),
])
def test_inconsistent_direction_is_not_a_flat_book(live_runtime, direction, qty):
    broker = _Broker([], [{"symbol": "NVDA", "qty": qty, "broker_type": direction}])
    report = flatten.flatten_and_cancel(
        "robinhood", broker.submit, broker.read_positions, broker.read_open_orders, allow_flatten=True,
    )
    assert not broker.calls
    assert report["errors"]
    assert not report["side_effects_attempted"]


@pytest.mark.parametrize("reply", [
    None, {}, "ok", {"status": "ok"}, {"status": "ok", "data": {}},
    {"status": "ok", "data": {"state": "rejected", "order_id": "o1"}},
    {"status": "ok", "data": {"state": "accepted", "symbol": "OTHER", "order_id": "other"}},
    {"status": "ok", "structured_content": {"success": False},
     "data": {"state": "accepted", "symbol": "NVDA", "order_id": "o1"}},
    {"status": "ok", "data": {"state": "filled", "order_id": "o1", "symbol": "NVDA", "side": "buy"}},
])
def test_unconfirmed_halt_writes_never_report_success(live_runtime, reply):
    report = flatten.flatten_and_cancel(
        "robinhood", lambda request: reply, lambda: [{"symbol": "NVDA", "qty": 1}],
        lambda: [{"order_id": "o1"}], allow_flatten=True,
    )
    assert not report["cancelled_order_ids"]
    assert not report["flatten_orders_submitted"]
    assert report["side_effects_attempted"]
    assert [error["phase"] for error in report["errors"]] == ["cancel", "flatten"]
    assert [r["outcome"] for r in _read_ledger()] == ["error", "error"]


def test_matching_halt_receipts_in_mcp_transport(live_runtime):
    def submit(request):
        payload = ({"state": "canceled", "order_id": "o1"} if request["action"] == "cancel" else
                   {"state": "accepted", "symbol": "NVDA", "side": "sell", "order_id": "next"})
        return {"status": "ok", "data": payload, "structured_content": dict(payload)}

    report = flatten.flatten_and_cancel(
        "robinhood", submit, lambda: [{"symbol": "NVDA", "qty": 1, "broker_type": "long"}],
        lambda: [{"order_id": "o1"}], allow_flatten=True,
    )
    assert report["cancelled_order_ids"] == ["o1"]
    assert [r["symbol"] for r in report["flatten_orders_submitted"]] == ["NVDA"]
    assert not report["errors"]
