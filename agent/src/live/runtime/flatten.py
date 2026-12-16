"""Preemptive kill-switch action: cancel resting orders, then flatten positions.

SPEC.md §7.5 component 6. The filesystem ``HALT`` sentinel (``src.live.halt``)
is the LLM-independent *trigger*; this module is the *action* the runner executes
once a trip is observed. It upgrades the cooperative order-time halt (which only
refuses the next order) to **preemptive**: on trip the runner

1. cancels every resting/open order, then
2. — only if the active mandate permits flattening — submits closing orders for
   every open position.

Cancel-before-flatten ordering is deliberate: a resting order left live while we
flatten could fill against our closing trade and re-open exposure. Cancelling
first quiesces the book, then the position sweep closes what is actually held.

**Per-mandate flatten flag (SPEC §7.5 #6).** Cancel only by default. Automatic
exits require a current, supported mandate with explicit opt-in. Callers can
also supply an explicit boolean override.

**No-retry (SPEC §8.5).** Trading is not idempotent. A broker call that errors is
recorded and we move on — it is NEVER retried, exactly like ``mcp._call_tool``.
A failed cancel/flatten must surface as an error in the returned report, not be
silently re-sent (which could double-trade).

Every broker call — each cancel, each flatten submit, and each error — is written
to the live-action audit ledger via :func:`src.live.audit.write_live_action`
BEFORE the report is returned, so the preemptive sweep is fully reconstructable.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from src.live.audit import LiveActionEvent, write_live_action
from src.live.mandate.model import MANDATE_SCHEMA_VERSION, consent_current
from src.live.mandate.store import load_mandate

logger = logging.getLogger(__name__)

#: Session id stamped on audit records emitted by the preemptive sweep. The
#: sweep is runner-initiated (not a chat turn), so it has no user session.
_RUNTIME_SESSION_ID = "live-runtime"

#: Broker remote-tool names recorded in the audit ledger for sweep actions.
_CANCEL_TOOL = "cancel_order"
_FLATTEN_TOOL = "place_order"

#: Type aliases for the injected broker callables (stubbed in tests).
SubmitFn = Callable[[dict[str, Any]], dict[str, Any]]
ReadPositionsFn = Callable[[], list[dict[str, Any]]]
ReadOpenOrdersFn = Callable[[], list[dict[str, Any]]]


def flatten_and_cancel(
    broker: str,
    submit: SubmitFn,
    read_positions: ReadPositionsFn,
    read_open_orders: ReadOpenOrdersFn,
    *,
    allow_flatten: bool | None = None,
) -> dict[str, Any]:
    """Cancel all resting orders, then (if permitted) flatten open positions.

    Executed by the runner the moment a halt trip is observed. Cancels run first
    to quiesce the order book; the position sweep runs only when the mandate
    permits flattening (see module docstring for the per-mandate flag policy).
    Every broker call and every error is audited before this returns; no errored
    call is ever retried (SPEC §8.5).

    Args:
        broker: Broker key, e.g. ``"robinhood"``. Used to load the active mandate
            and to stamp audit records.
        submit: Injected broker callable that places one order. Receives a
            normalized order dict; returns the broker's raw response dict. Used
            for both cancel (``{"action": "cancel", "order_id": ...}``) and
            flatten (a closing order) submissions.
        read_positions: Injected broker callable returning the list of open
            position dicts (each with at least ``symbol`` and a signed ``qty``).
        read_open_orders: Injected broker callable returning the list of
            resting/open order dicts (each with at least ``order_id``).
        allow_flatten: Explicit override for whether to flatten positions. When
            ``None`` (default) the decision is taken from the active mandate's
            ``flatten_on_halt`` attribute if present, else ``False`` (cancel-only).

    Returns:
        A structured report dict::

            {
                "broker": "robinhood",
                "cancelled_order_ids": ["o1", ...],   # successfully cancelled
                "flatten_orders_submitted": [          # closing orders accepted
                    {"symbol": "NVDA", "qty": 3, "side": "sell", "response": {...}},
                ],
                "flatten_skipped_reason": "mandate forbids flatten" | None,
                "side_effects_attempted": bool,      # any cancel/close submit tried
                "errors": [                            # one per failed broker call
                    {"phase": "cancel", "order_id": "o2", "error": "..."},
                ],
            }

        ``side_effects_attempted`` is set the moment a cancel or close order
        submit is attempted (not merely read). The runner uses it to decide
        whether the sweep's side effects made replay after a restart unsafe
        (see ``LiveRunner._run_preemptive_sweep``).
    """
    report: dict[str, Any] = {
        "broker": broker,
        "cancelled_order_ids": [],
        "flatten_orders_submitted": [],
        "flatten_skipped_reason": None,
        "side_effects_attempted": False,
        "errors": [],
    }

    mandate = load_mandate(broker)
    from_mandate = allow_flatten is None

    def unchanged(phase):
        # A cancellation may still reduce risk after expiry. A new closing
        # order needs current consent even when a previous close succeeded.
        if load_mandate(broker) != mandate:
            reason = "Mandate changed during halt sweep. Check the original broker account."
        elif (phase == "read_positions" and from_mandate
              and not consent_current(mandate.consent, datetime.now(timezone.utc))):
            reason = "Consent is no longer current. Check remaining positions at the broker."
        else:
            return True
        report["flatten_skipped_reason"] = reason
        report["errors"].append({"phase": phase, "error": reason})
        return False

    _cancel_resting_orders(broker, submit, read_open_orders, report, unchanged)
    if report["flatten_skipped_reason"] or not unchanged("read_open_orders"):
        return report
    if allow_flatten is None:
        allow_flatten = (
            mandate is not None and mandate.schema_version == MANDATE_SCHEMA_VERSION
            and mandate.flatten_on_halt is True and consent_current(mandate.consent, datetime.now(timezone.utc))
        )
    if allow_flatten is not True:
        report["flatten_skipped_reason"] = "mandate forbids flatten (cancel-only)"
        logger.warning("live preemptive sweep (broker=%s): cancel-only, flatten not permitted", broker)
        return report

    _flatten_open_positions(broker, submit, read_positions, report, unchanged)
    return report


def _read_broker_state(
    phase: str,
    expected_key: str,
    read_fn: Callable[[], Any],
    report: dict[str, Any],
) -> list[Any] | None:
    """Read broker state for the sweep, or record a structured read error.

    Broker reads are wired to ``MCPServerAdapter.call_tool``, whose contract
    is: a failed call returns an error envelope (``{"status": "error",
    "error": ...}``) instead of raising; a successful call returns
    ``{"status": "ok", "data": <value>}``. ``data`` is either the records
    list itself or a wrapper dict carrying the pinned per-tool key
    (``positions`` for a positions read, ``orders`` for an open-orders
    read). Anything else — an exception, a non-list, a non-``ok`` status, or
    a wrapper without the expected key — is rejected into
    ``report["errors"]`` under ``phase`` and the sweep phase aborts without
    attempting side effects. Wrapper dicts are never accepted generically:
    that would turn unrelated metadata into fake broker records.

    Returns:
        The broker record list, or ``None`` (after recording the error).
    """
    try:
        response = read_fn()
    except Exception as exc:  # noqa: BLE001 — broker read must not abort the sweep
        report["errors"].append({"phase": phase, "error": str(exc)})
        return None
    envelope_error = _read_envelope_error(response)
    if envelope_error is not None:
        report["errors"].append({"phase": phase, "error": envelope_error})
        return None
    records = _unwrap_ok_payload(response, expected_key)
    if records is None:
        report["errors"].append(
            {
                "phase": phase,
                "error": (
                    f"unexpected broker response: expected a records list or an "
                    f"adapter {{status: ok, data: ...}} payload carrying "
                    f"{expected_key!r}, got {type(response).__name__}"
                ),
            }
        )
        return None
    return records


def _unwrap_ok_payload(response: Any, expected_key: str) -> list[Any] | None:
    """Decode a successful adapter read payload into a records list.

    Accepts a bare list (injected/legacy read stubs) or the adapter's
    ``{"status": "ok", "data": <value>}`` shape, where ``data`` is either the
    records list or a wrapper dict carrying the pinned ``expected_key``.
    Returns ``None`` for anything else — never a generic dict.
    """
    if isinstance(response, list):
        return response
    if not isinstance(response, dict) or response.get("status") != "ok":
        return None
    payload = response.get("data")
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        records = payload.get(expected_key)
        if isinstance(records, list):
            return records
    return None


def _cancel_resting_orders(
    broker: str,
    submit: SubmitFn,
    read_open_orders: ReadOpenOrdersFn,
    report: dict[str, Any],
    unchanged: Callable[[str], bool],
) -> None:
    """Cancel every resting/open order, auditing each call (no retry on error).

    Args:
        broker: Broker key for audit stamping.
        unchanged: Recheck the mandate before each broker call.
        submit: Injected broker callable (receives a cancel request dict).
        read_open_orders: Injected broker callable returning open-order dicts.
        report: Mutated in place — successful ids appended to
            ``cancelled_order_ids``, failures to ``errors``.
    """
    open_orders = _read_broker_state(
        "read_open_orders", "orders", read_open_orders, report
    )
    if open_orders is None:
        return

    seen_ids: set[str] = set()
    for order in open_orders:
        if not isinstance(order, dict):
            report["errors"].append(
                {
                    "phase": "read_open_orders",
                    "error": f"invalid entry: {type(order).__name__}",
                }
            )
            continue
        order_id = order.get("order_id")
        if not isinstance(order_id, str) or not order_id.strip():
            # A cancel request is keyed entirely by order_id. Without a usable
            # one the broker call is meaningless, yet a non-error envelope would
            # be recorded as a cancellation of a real order that is still
            # resting. Record it and move on — no side effect is attempted, so
            # side_effects_attempted must stay as-is.
            report["errors"].append(
                {
                    "phase": "cancel",
                    "error": f"missing or invalid order_id: {order_id!r}",
                }
            )
            continue
        # A duplicate row must never retry a failed or uncertain cancel.
        if order_id in seen_ids:
            continue
        seen_ids.add(order_id)
        request = {"action": "cancel", "order_id": order_id}
        if not unchanged("read_open_orders"):
            return
        report["side_effects_attempted"] = True
        try:
            response = submit(request)
        except Exception as exc:  # noqa: BLE001 — record + move on, never retry
            report["errors"].append(
                {"phase": "cancel", "order_id": order_id, "error": str(exc)}
            )
            _audit(
                broker,
                _sweep_tool(broker, "cancel_order", _CANCEL_TOOL),
                f"cancel order {order_id}",
                request,
                None,
                "error",
                str(exc),
            )
            continue
        envelope_error = _sweep_receipt_error(response, request)
        if envelope_error is not None:
            report["errors"].append(
                {"phase": "cancel", "order_id": order_id, "error": envelope_error}
            )
            _audit(
                broker,
                _sweep_tool(broker, "cancel_order", _CANCEL_TOOL),
                f"cancel order {order_id}",
                request,
                response,
                "error",
                envelope_error,
            )
            continue
        report["cancelled_order_ids"].append(order_id)
        _audit(
            broker,
            _sweep_tool(broker, "cancel_order", _CANCEL_TOOL),
            f"cancel order {order_id}",
            request,
            response,
            "accepted",
            None,
        )


def _flatten_open_positions(
    broker: str,
    submit: SubmitFn,
    read_positions: ReadPositionsFn,
    report: dict[str, Any],
    unchanged: Callable[[str], bool],
) -> None:
    """Submit a closing order for each open position, auditing each (no retry).

    A long position (``qty > 0``) is closed by a sell of ``abs(qty)``; a short
    (``qty < 0``) by a buy. A zero-qty position is skipped.

    Args:
        broker: Broker key for audit stamping.
        unchanged: Recheck the mandate before each broker call.
        submit: Injected broker callable (receives a closing order dict).
        read_positions: Injected broker callable returning position dicts.
        report: Mutated in place — accepted closes appended to
            ``flatten_orders_submitted``, failures to ``errors``.
    """
    positions = _read_broker_state("read_positions", "positions", read_positions, report)
    if positions is None:
        return

    # A close is keyed by symbol alone. Inspect the whole read before
    # dispatch so even the first ambiguous row cannot trigger an order.
    counts = Counter(
        row["symbol"].strip().upper() for row in positions
        if isinstance(row, dict) and isinstance(row.get("symbol"), str)
    )
    for key, count in counts.items():
        if key and count > 1:
            report["errors"].append({
                "phase": "read_positions", "symbol": key,
                "error": f"duplicate position for {key}. Check the quantity at the broker.",
            })
    for position in positions:
        if not isinstance(position, dict):
            report["errors"].append(
                {
                    "phase": "read_positions",
                    "error": f"invalid entry: {type(position).__name__}",
                }
            )
            continue
        symbol = position.get("symbol")
        if isinstance(symbol, str) and symbol.strip() and counts[symbol.strip().upper()] > 1:
            continue
        qty = _coerce_position_qty(position.get("qty"))
        if qty is None:
            report["errors"].append(
                {
                    "phase": "flatten",
                    "symbol": symbol,
                    "error": f"invalid or missing position qty: {position.get('qty')!r}",
                }
            )
            continue
        if "broker_type" in position:
            expected = "long" if qty > 0 else "short" if qty < 0 else "empty"
            if position["broker_type"] != expected:
                report["errors"].append({
                    "phase": "read_positions", "symbol": symbol,
                    "error": f"Ambiguous position direction for {symbol}. Check both sides at the broker.",
                })
                continue
        if qty == 0.0:
            continue
        if not isinstance(symbol, str) or not symbol.strip():
            report["errors"].append(
                {"phase": "flatten", "error": f"invalid or missing position symbol: {symbol!r}"}
            )
            continue
        side = "sell" if qty > 0 else "buy"
        close_qty = abs(qty)
        request = {
            "action": "close",
            "symbol": symbol,
            "side": side,
            "qty": close_qty,
            "type": "market",
        }
        intent = f"flatten {symbol}: {side} {close_qty} @ market"
        if not unchanged("read_positions"):
            return
        report["side_effects_attempted"] = True
        try:
            response = submit(request)
        except Exception as exc:  # noqa: BLE001 — record + move on, never retry
            report["errors"].append(
                {"phase": "flatten", "symbol": symbol, "error": str(exc)}
            )
            _audit(
                broker,
                _sweep_tool(broker, "submit_order", _FLATTEN_TOOL),
                intent,
                request,
                None,
                "error",
                str(exc),
            )
            continue
        envelope_error = _sweep_receipt_error(response, request)
        if envelope_error is not None:
            report["errors"].append(
                {"phase": "flatten", "symbol": symbol, "error": envelope_error}
            )
            _audit(
                broker,
                _sweep_tool(broker, "submit_order", _FLATTEN_TOOL),
                intent,
                request,
                response,
                "error",
                envelope_error,
            )
            continue
        report["flatten_orders_submitted"].append(
            {"symbol": symbol, "qty": close_qty, "side": side, "response": response}
        )
        _audit(
            broker,
            _sweep_tool(broker, "submit_order", _FLATTEN_TOOL),
            intent,
            request,
            response,
            "accepted",
            None,
        )


def _coerce_position_qty(raw: Any) -> float | None:
    """Parse a broker position ``qty`` into a finite float, or ``None``.

    The signed quantity decides the close side and size, so it must be a real
    finite number. A bare ``float()`` cannot be trusted here: a non-numeric or
    non-finite value (``"n/a"``, a dict, ``nan``, ``inf``) either raises out of
    the sweep loop — aborting every remaining position on this trip — or, worse,
    slips past ``qty == 0`` / ``qty > 0`` with ``nan`` and submits a real market
    order of NaN shares. Booleans are rejected too: ``float(True)`` is ``1.0``,
    which would close one share off a malformed record.

    Returns:
        The signed quantity as a float, ``0.0`` for a genuine zero position, or
        ``None`` when the value is absent, malformed, or non-finite (the caller
        records it in ``report["errors"]`` and moves on to the next position).
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        qty = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return qty if math.isfinite(qty) else None


def _read_envelope_error(response: Any) -> str | None:
    """Read calls can return bare lists or wrapped records without order receipts."""
    if isinstance(response, dict):
        for row in (response, response.get("data"), response.get("structured_content")):
            if isinstance(row, dict) and (
                row.get("status", "ok") != "ok" or row.get("ok", True) is not True
                or row.get("success", True) is not True or row.get("error")
            ):
                return str(row.get("error") or row.get("message") or "broker read failed")
    return None


def _sweep_receipt_error(response: Any, request: dict[str, Any]) -> str | None:
    """Require a matching broker receipt before reporting a sweep success.

    MCP status describes transport. An acknowledged cancel request alone
    does not establish cancellation. Unknown replies still latch the sweep.
    """
    unknown = "Unconfirmed broker response. Check the order at the broker before taking further action."
    if not isinstance(response, dict):
        return unknown
    cancel = request["action"] == "cancel"
    allowed = ("cancelled", "canceled") if cancel else ("accepted", "filled")
    payloads = [response[key] for key in ("structured_content", "data") if key in response]
    order_id = request.get("order_id")
    for row in [response, *payloads]:
        if not isinstance(row, dict):
            return unknown
        if (row.get("error") or row.get("errors") or row.get("ok", True) is not True
                or row.get("success", True) is not True or row.get("status", "ok") not in ("ok", *allowed)):
            return str(row.get("error") or row.get("message") or unknown)
        if "order_id" in row:
            if order_id is None:
                order_id = row["order_id"]
            if not isinstance(order_id, str) or not order_id.strip() or row["order_id"] != order_id:
                return unknown
        if not cancel and any(key in row and row[key] != request[key] for key in ("symbol", "side")):
            return unknown
        if "state" in row and row["state"] not in allowed:
            return unknown
    for receipt in payloads or [response]:
        if receipt.get("state", receipt.get("status")) not in allowed:
            return unknown
        if "order_id" not in receipt or (not cancel and ("symbol" not in receipt or "side" not in receipt)):
            return unknown
    return None


def _sweep_tool(broker: str, operation: str, fallback: str) -> str:
    """Return the connector-specific sweep tool name for audit records."""
    try:
        from src.trading.service import runner_tool_name

        return runner_tool_name(broker, operation) or fallback
    except Exception:  # pragma: no cover - audit should not fail the sweep
        return fallback


def _audit(
    broker: str,
    remote_tool: str,
    intent: str,
    request: dict[str, Any],
    response: dict[str, Any] | None,
    outcome: str,
    error: str | None,
) -> None:
    """Append one redacted live-action record for a sweep broker call.

    Fail-safe: an audit write must never abort the sweep. The ledger write does
    real I/O (``mkdir`` / ``json.dumps`` / ``open`` / ``write``), any of which can
    raise on a bad record or a failing disk — and an exception escaping here
    propagates out of ``flatten_and_cancel`` into the runner, which then latches
    the sweep permanently (``mark_sweep_fired``) so no further cancel or flatten
    ever runs, for this process or any restart. A dropped audit line is a
    detectable gap; a permanently disabled kill-switch is not. This mirrors the
    chain-ledger branch of :func:`src.live.audit.write_live_action`, which states
    the same policy for the same reason.

    Args:
        broker: Broker key (stamped as ``server``).
        remote_tool: Broker remote tool invoked (``cancel_order`` | ``place_order``).
        intent: Human-readable normalized intent for the ledger.
        request: Raw broker request (redacted before write by the ledger).
        response: Raw broker response, or ``None`` on error.
        outcome: ``"accepted"`` on success, ``"error"`` on failure.
        error: Error string when ``outcome == "error"``, else ``None``.
    """
    try:
        write_live_action(
            LiveActionEvent(
                kind="order_placed" if outcome == "accepted" else "order_rejected",
                session_id=_RUNTIME_SESSION_ID,
                outcome=outcome,  # type: ignore[arg-type]
                server=broker,
                remote_tool=remote_tool,
                intent_normalized=intent,
                broker_request=request,
                broker_response=response,
                error=error,
            )
        )
    except Exception as exc:  # noqa: BLE001 — a logging fault must not stop the sweep
        logger.exception(
            "live preemptive sweep audit write failed (%s: %s) for %s/%s; the "
            "broker call itself is unaffected and the sweep continues",
            type(exc).__name__,
            exc,
            broker,
            remote_tool,
        )
