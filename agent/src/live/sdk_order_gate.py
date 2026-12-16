"""Pre-trade mandate gate for DIRECT-SDK connectors (SPEC Mandate Enforcement §3).

The MCP :class:`~src.live.order_guard.LiveOrderGuardTool` gates Robinhood by
wrapping a remote MCP tool. Direct-SDK connectors (tiger / alpaca / okx /
binance / futu) place orders through a normal Python call, not an MCP tool, so
they need a function-based gate with the SAME ceremony, all fail-closed before
any order reaches the broker:

1. ``load_mandate`` — no valid mandate / unknown schema version → DENY.
2. expiry — past ``consent.expires_at`` → DENY (routes to re-auth).
3. ``halt_flag_set`` — kill switch tripped → DENY, no broker call.
4. notional normalization — a ``quantity`` order is priced from the connector and enforced on the LARGER of explicit notional and
   ``quantity × price``; fail-closed DENY when unpriceable.
5. read positions + balance via the connector's own READ functions.
6. ``check_mandate`` — ALLOW → ``connector.place_order`` / DENY (structural) /
   PAUSE_FOR_REAUTH (quantitative).

Alpaca accounts through durable pending-action recovery. Other live submissions
reserve daily capacity before dispatch and retain it on uncertain outcomes. Every decision writes one audit event and the
returned payload carries the redacted record under ``live_action``.
"""

from __future__ import annotations

import logging
import math
from functools import partial
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from src.trading.order_terms import order_terms_error
from src.data_gateway.service import GatewayError
from src.live import pending_action
from src.live.audit import LiveActionEvent, write_live_action
from src.live.daily_count import (
    DailyCountError,
    DailyOrderLockUnavailable,
    daily_order_lock,
    increment_daily_count,
    read_daily_count,
    release_daily_slot,
    reserve_daily_slot,
)
from src.live.enforcement import (
    BREACH_KIND_INSTRUMENT,
    BREACH_KIND_UNIVERSE,
    OrderIntent,
    check_mandate,
)
from src.live.halt import halt_flag_set, trip_halt
from src.live.mandate.model import MANDATE_SCHEMA_VERSION, Mandate, consent_current
from src.trading.verification import alpaca_account_digest
from src.live.mandate.sdk_accounts import SDK_ACCOUNT_BROKERS, consistent_live_read, etoro_live_ref, live_account_ref
from src.live.mandate.store import load_mandate, mandate_absent

logger = logging.getLogger(__name__)

LIVE_ACTION_RESULT_KEY = "live_action"
_REMOTE_TOOL = "place_order"

_DECISION_ALLOW = "allow"
_DECISION_DENY = "deny"
_DECISION_PAUSE = "pause_for_reauth"


def execute_live_order(
    *,
    broker: str,
    connector_module: Any,
    config: Any,
    intent: OrderIntent,
    place_kwargs: dict[str, Any],
    session_id: str = "",
) -> dict[str, Any]:
    """Run the live mandate gate around a direct-SDK ``place_order``.

    Args:
        broker: Broker key (mandate/halt/counter/audit are keyed by this).
        connector_module: The connector's ``sdk`` module (provides
            ``place_order``/``get_positions``/``get_account_snapshot``/``get_quote``).
        config: The connector config object for a LIVE profile.
        intent: Normalized :class:`OrderIntent` built from the tool args.
        place_kwargs: Keyword args forwarded verbatim to ``connector_module.place_order``
            on ALLOW (``symbol``/``side``/``quantity``/``notional``/``order_type``/
            ``limit_price``/``time_in_force``).
        session_id: Originating session id, stamped onto audit events.

    Returns:
        On ALLOW: the connector's ``place_order`` result dict (with a
        ``live_action`` record attached). Otherwise a refusal envelope
        ``{"status":"blocked","decision",...}``.
    """
    broker = (broker or "").strip().lower()

    mandate = load_mandate(broker)
    route = None
    if broker == "alpaca":
        if "/" in intent.symbol or "/" in str(place_kwargs.get("symbol", "")):
            return _deny(
                broker, session_id, "Alpaca crypto pairs are read-only. Orders require a US equity.",
                ["instrument_type"], mandate, intent=intent,
            )
        route = _alpaca_route(connector_module)
        try:
            with daily_order_lock(broker):
                recovery = _pending_recovery_result(
                    broker, session_id, connector_module, config, mandate
                )
        except DailyOrderLockUnavailable as exc:
            return _deny(
                broker, session_id, str(exc),
                ["pending_action", "daily_order_lock"], mandate, intent=None,
            )
        if recovery is not None:
            return recovery

    if mandate is None or mandate.schema_version != MANDATE_SCHEMA_VERSION:
        return _deny(broker, session_id, "no valid mandate on file", ["mandate"], mandate, intent=None)

    if _is_expired(mandate):
        return _deny(
            broker,
            session_id,
            "mandate expired or not yet valid — check the clock and re-authorize",
            ["mandate", "expiry"],
            mandate,
            intent=None,
            reauth=True,
        )

    if halt_flag_set(broker):
        return _deny(
            broker, session_id, "live trading halted", ["mandate", "expiry", "halt_flag"], mandate, intent=None
        )

    error = order_terms_error(
        broker, "live", place_kwargs.get("order_type", "market"),
        place_kwargs.get("limit_price"), place_kwargs.get("time_in_force", "day"),
    )
    if error:
        return _deny(broker, session_id, error, ["mandate", "order_terms"], mandate,
                     intent=intent, reason_code="unsupported_order_terms")

    ref = mandate.consent.account_ref
    if broker in SDK_ACCOUNT_BROKERS and (
        not ref or mandate.consent.broker != broker
        or (broker == "tiger" and getattr(config, "account", None) != ref)
    ):
        return _deny(
            broker, session_id, "Select the matching live account and renew the mandate",
            ["mandate", "account"], mandate, intent=intent, reauth=True,
        )

    if broker == "mt5":
        from src.trading.connectors.mt5._client import _account_scope

        if config.profile != "live" or _account_scope(config) != ref:
            return _deny(
                broker, session_id, "Select the authorized MT5 login and server",
                ["mandate", "account"], mandate, intent=intent, reauth=True,
            )

    if broker == "futu":
        # Reject conflicting sizes before any quote, account or submit call.
        if place_kwargs.get("notional") is not None or place_kwargs.get("quantity") is None:
            return _deny(
                broker, session_id, "Futu requires an explicit quantity. Omit notional.",
                ["mandate", "order_size"], mandate, intent=intent, reason_code="futu_quantity_required",
            )
        # Pin every OpenD context (including submit) to the user's consent.
        # Resolving the sole available account separately could switch logins.
        try:
            bound = config.with_overrides(acc_id=int(ref))
        except (ValueError, TypeError, RuntimeError):
            bound = None
        if (bound is None or not bound.acc_id or str(bound.acc_id) != ref
                or config.acc_id not in (0, bound.acc_id) or bound.profile != "live"):
            return _deny(
                broker, session_id, "Futu requires a matching OpenD account in the live mandate",
                ["mandate", "account"], mandate, intent=intent, reauth=True,
            )
        config = bound

    quote_times: list[datetime] = []
    if broker == "binance":
        # Price the pair and the wallet from one set of USD conversions inside the lock.
        normalized = intent
    elif broker == "okx" and intent.quantity is not None:
        # This pair is priced in quote units. A loader fallback in another
        # currency would invalidate the wallet conversion below.
        price = _connector_quote_price(
            connector_module, config, intent.symbol, buy=intent.side == "buy", quote_times=quote_times,
        )
        if price and intent.side == "buy" and intent.limit_price is not None:
            price = max(price, intent.limit_price)
        normalized = replace(intent, notional_usd=price * intent.quantity) if price else None
    else:
        normalized = _normalize_notional(intent, connector_module, config)
    if normalized is None:
        return _deny(
            broker,
            session_id,
            "quantity order notional could not be priced (fail-closed)",
            ["mandate", "expiry", "halt_flag", "quote"],
            mandate,
            intent=intent,
        )
    intent = normalized

    try:
        with daily_order_lock(broker):
            # Read outstanding commitments before positions. A fill between
            # reads can then be counted twice, rather than missed entirely.
            reads = ["get_positions", "get_account_snapshot"]
            if broker in SDK_ACCOUNT_BROKERS and broker != "etoro":
                reads.insert(0, "get_open_orders")
            book = {}
            for method in reads:
                if broker == "alpaca" and _alpaca_route(connector_module) != route:
                    return _deny(
                        broker, session_id, "Alpaca credential route changed. Check the selected account and restart the order check.",
                        ["mandate", "account", "book_recheck"], mandate, intent=intent, reauth=True,
                    )
                book[method] = _safe_read(connector_module, method, config)
            orders = book.get("get_open_orders")
            positions = book["get_positions"]
            balance = book["get_account_snapshot"]
            if "get_open_orders" in book and not consistent_live_read(broker, orders, account_ref=ref):
                return _deny(
                    broker, session_id, f"Verify the authorized {broker} account and refresh outstanding orders.",
                    ["mandate", "account", "open_orders"], mandate, intent=intent,
                )
            if broker in SDK_ACCOUNT_BROKERS and (
                any(not consistent_live_read(broker, reply, account_ref=ref) for reply in (positions, balance))
                or (broker != "etoro" and live_account_ref(broker, balance) != ref)
                or not isinstance(positions, dict) or positions.get("status") != "ok"
                or (broker in {"futu", "mt5", "okx", "binance"} and live_account_ref(broker, positions) != ref)
                or (broker == "okx" and live_account_ref(broker, orders) != ref)
                or (broker == "tiger" and positions.get("account") != ref)
                or (broker == "alpaca" and positions.get("is_paper") is not False)
            ):
                return _deny(
                    broker, session_id, f"Check the authorized {broker} account and its trading status",
                    ["mandate", "account", "positions", "balance"], mandate, intent=intent,
                )

            if broker == "binance":
                try:
                    intent, positions = _binance_spot_exposure(
                        intent, balance, positions, orders, connector_module, config, quote_times,
                    )
                except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError, GatewayError):
                    return _deny(
                        broker, session_id, "Refresh Binance balances, open orders and USDT/USD pricing.",
                        ["mandate", "positions", "balance", "open_orders", "quote"], mandate, intent=intent,
                    )
            if broker == "okx":
                try:
                    intent, positions = _okx_spot_exposure(intent, balance, positions, orders)
                except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
                    return _deny(
                        broker, session_id, "Check OKX spot balances, outstanding orders and quote currency",
                        ["mandate", "positions", "balance"], mandate, intent=intent,
                    )

            if broker == "alpaca":
                recovery = _pending_recovery_result(
                    broker, session_id, connector_module, config, mandate
                )
                if recovery is not None:
                    return recovery
            if broker in {"alpaca", "tiger", "futu", "mt5"}:
                try:
                    positions = _with_pending_commitments(broker, ref, positions, orders, intent)
                except (KeyError, TypeError, ValueError, ArithmeticError):
                    return _deny(
                        broker, session_id,
                        f"Verify the {broker} account and reconcile outstanding orders. Check prices and available shares.",
                        ["mandate", "account", "open_orders"], mandate, intent=intent,
                    )
            if broker == "etoro":
                refusal = _check_etoro_book(session_id, mandate, intent, positions, balance)
                if refusal is not None:
                    return refusal
            try:
                daily_count = read_daily_count(broker)
            except DailyCountError as exc:
                return _deny(
                    broker, session_id, f"{exc}. Check the clock and reconcile today's orders with the broker.",
                    ["mandate", "daily_count"], mandate, intent=intent,
                )
            breach = check_mandate(
                mandate,
                intent,
                positions,
                balance,
                broker=broker,
                remote_tool=_REMOTE_TOOL,
                daily_count=daily_count,
            )

            if breach is None:
                return _allow(
                    broker,
                    session_id,
                    connector_module,
                    config,
                    intent,
                    place_kwargs,
                    mandate,
                    positions,
                    route,
                    quote_times,
                )
    except DailyOrderLockUnavailable as exc:
        return _deny(
            broker,
            session_id,
            str(exc),
            ["mandate", "expiry", "halt_flag", "daily_order_lock"],
            mandate,
            intent=intent,
        )

    reauth = breach.kind not in (BREACH_KIND_UNIVERSE, BREACH_KIND_INSTRUMENT)
    return _deny_breach(broker, session_id, breach, mandate, intent, reauth)


def _pending_recovery_result(broker, session_id, connector, config, mandate):
    """Recover an existing marker under the caller-held broker lock."""
    try:
        unresolved = pending_action.load_pending_action(broker)
    except pending_action.PendingActionError:
        return _deny(
            broker, session_id, "pending broker action is invalid and requires recovery",
            ["pending_action", "exact_broker_evidence"], mandate,
            intent=None, reason_code="pending_action_invalid",
        )
    if unresolved is None:
        return None
    return _recover_pending_order(
        broker, session_id, connector, config, mandate, unresolved
    )


def execute_live_action(
    *,
    broker: str,
    connector_module: Any,
    config: Any,
    remote_tool: str,
    risk_reducing: bool,
    intent: OrderIntent | None,
    execute_fn: Any,
    audit_request: dict[str, Any] | None = None,
    session_id: str = "",
    structural_reason: str | None = None,
    audit_kind: str = "order_placed",
) -> dict[str, Any]:
    """Run the live mandate gate around a direct-SDK write that is not ``place_order``.

    Risk-reducing actions skip halt and mandate checks but are still
    audit-logged. Risk-increasing actions follow the same ceremony as
    :func:`execute_live_order`. The daily-count lock covers the final state
    reads, daily slot reservation, broker execution, and audit write so two
    concurrent actions cannot both consume the same last daily slot.
    """
    broker = (broker or "").strip().lower()
    mandate = load_mandate(broker)

    if structural_reason:
        return _deny(
            broker,
            session_id,
            structural_reason,
            ["structural_contract"],
            mandate,
            intent=intent,
        )

    if risk_reducing:
        checked = ["risk_reducing"]
        reason = None
        if remote_tool == "cancel_order":
            checked.extend(("account", "dispatch_recheck"))
            if broker == "etoro":
                checked.append("open_order")
            bound = _cancel_config(broker, connector_module, config, mandate, audit_request)
            if bound is None:
                reason = "Check the authorized live account and pending order in the broker before retrying."
            else:
                execute_fn = partial(execute_fn, bound)
        elif broker == "etoro" and remote_tool in ("copy_start_or_adjust", "copy_close"):
            checked.extend(("account", "copy_relationship", "dispatch_recheck"))
            if not _verified_etoro_reduction(connector_module, config, mandate, remote_tool, audit_request):
                reason = "Check eToro write permissions, the selected real account and its active copy relationship."
        if reason:
            record = _audit_action(
                broker, session_id, remote_tool=remote_tool, kind="order_rejected", outcome="blocked",
                mandate=mandate, intent=None, broker_request=audit_request, broker_response=None,
                gate_decision={"allowed": False, "decision": _DECISION_DENY, "checked_limits": checked},
                error=reason,
            )
            return _refusal(broker, decision=_DECISION_DENY, reason=reason, reauth=False, record=record)
        return _execute_and_audit_live_action(
            broker=broker,
            session_id=session_id,
            remote_tool=remote_tool,
            mandate=mandate,
            intent=intent,
            execute_fn=execute_fn,
            audit_request=audit_request,
            checked=checked,
            audit_kind=audit_kind,
        )

    if mandate is None or mandate.schema_version != MANDATE_SCHEMA_VERSION:
        return _deny(
            broker,
            session_id,
            "no valid mandate on file",
            ["mandate"],
            mandate,
            intent=intent,
        )
    if intent is None:
        return _deny(
            broker,
            session_id,
            "live action missing risk intent (fail-closed)",
            ["mandate", "intent"],
            mandate,
            intent=None,
        )
    quote_times: list[datetime] = []
    if broker == "okx" and intent.quantity is not None:
        # This pair is priced in quote units. A loader fallback in another
        # currency would invalidate the wallet conversion below.
        price = _connector_quote_price(
            connector_module, config, intent.symbol, buy=intent.side == "buy", quote_times=quote_times,
        )
        if price and intent.side == "buy" and intent.limit_price is not None:
            price = max(price, intent.limit_price)
        normalized = replace(intent, notional_usd=price * intent.quantity) if price else None
    else:
        normalized = _normalize_notional(intent, connector_module, config)
    if normalized is None:
        return _deny(
            broker,
            session_id,
            "quantity order notional could not be priced (fail-closed)",
            ["mandate", "quote"],
            mandate,
            intent=intent,
        )
    intent = normalized
    checked = [
        "mandate",
        "expiry",
        "halt_flag",
        "exclude_symbols",
        "allowed_instruments",
        "asset_classes",
        "max_order_notional_usd",
        "max_total_exposure_usd",
        "max_leverage",
        "max_trades_per_day",
        "account_funding_usd",
        "universe_floors",
    ]
    try:
        with daily_order_lock(broker):
            if _is_expired(mandate):
                return _deny(
                    broker,
                    session_id,
                    "mandate expired or not yet valid — check the clock and re-authorize",
                    ["mandate", "expiry"],
                    mandate,
                    intent=intent,
                    reauth=True,
                )
            if halt_flag_set(broker):
                return _deny(
                    broker,
                    session_id,
                    "live trading halted",
                    ["mandate", "expiry", "halt_flag"],
                    mandate,
                    intent=intent,
                )
            positions = _safe_read(connector_module, "get_positions", config)
            balance = _safe_read(connector_module, "get_account_snapshot", config)
            if broker == "etoro":
                refusal = _check_etoro_book(session_id, mandate, intent, positions, balance)
                if refusal is not None:
                    return refusal
            try:
                daily_count = read_daily_count(broker)
            except DailyCountError as exc:
                return _deny(
                    broker, session_id, f"{exc}. Check the clock and reconcile today's orders with the broker.",
                    ["mandate", "daily_count"], mandate, intent=intent,
                )
            breach = check_mandate(
                mandate,
                intent,
                positions,
                balance,
                broker=broker,
                remote_tool=remote_tool,
                daily_count=daily_count,
            )
            if breach is not None:
                reauth = breach.kind not in (
                    BREACH_KIND_UNIVERSE,
                    BREACH_KIND_INSTRUMENT,
                )
                return _deny_breach(
                    broker,
                    session_id,
                    breach,
                    mandate,
                    intent,
                    reauth,
                )
            refusal = _reserve_and_recheck(broker, session_id, mandate, intent, connector_module, config, quote_times)
            if refusal is not None:
                return refusal
            return _execute_and_audit_live_action(
                broker=broker,
                session_id=session_id,
                remote_tool=remote_tool,
                mandate=mandate,
                intent=intent,
                execute_fn=execute_fn,
                audit_request=audit_request,
                checked=checked,
                audit_kind=audit_kind,
            )
    except DailyOrderLockUnavailable as exc:
        return _deny(
            broker,
            session_id,
            str(exc),
            ["mandate", "expiry", "halt_flag", "daily_order_lock"],
            mandate,
            intent=intent,
        )


def _cancel_receipt(broker, request, result, account_ref=None):
    """Require the adapter's explicit cancellation evidence before recording success."""
    if isinstance(result, dict):
        state = result.get("cancel_state")
        if result.get("status") == "error" and state is None and "cancellation_confirmed" not in result:
            return result
        target = str((request or {}).get("order_id") or "").strip()
        if broker == "mt5":
            target = target.lstrip("0")
        if (target and result.get("order_id") == target
                and consistent_live_read(broker, result, account_ref=account_ref, write=True)):
            confirmed = result.get("cancellation_confirmed")
            if state == "requested" and confirmed is False:
                return result
            if state == "confirmed" and confirmed is True and broker in {"binance", "mt5"}:
                return result
    return {
        "status": "error", "cancel_state": "unknown", "cancellation_confirmed": False,
        "error": "Cancellation unconfirmed. Check orders and fills on the same account before retrying.",
    }


def _execute_and_audit_live_action(
    *,
    broker: str,
    session_id: str,
    remote_tool: str,
    mandate: Mandate | None,
    intent: OrderIntent | None,
    execute_fn: Any,
    audit_request: dict[str, Any] | None,
    checked: list[str],
    audit_kind: str,
) -> dict[str, Any]:
    """Execute one approved action and atomically account for its success."""
    try:
        result = execute_fn()
    except Exception as exc:  # noqa: BLE001
        if remote_tool == "cancel_order":
            logger.warning("Cancellation unconfirmed for %s", broker)
            result = None
        elif remote_tool in ("close_position", "copy_close", "copy_start_or_adjust"):
            result = {"status": "error", "outcome": "unknown", "retryable": False,
                      "error_code": "order_outcome_unknown", "execution_confirmed": False,
                      "error": "Action unconfirmed. Check the account and orders before retrying."}
        else:
            logger.warning("live %s raised for %s: %s", remote_tool, broker, type(exc).__name__)
            result = {"status": "error", "error": str(exc)}

    if remote_tool == "cancel_order":
        result = _cancel_receipt(broker, audit_request, result, mandate.consent.account_ref if mandate else None)

    is_error = not isinstance(result, dict) or str(result.get("status", "")).lower() != "ok"
    cancel_state = result.get("cancel_state") if remote_tool == "cancel_order" and isinstance(result, dict) else None
    if is_error:
        kind = "order_rejected"
        if cancel_state == "unknown":
            kind = "order_cancel_unconfirmed"
        elif isinstance(result, dict) and result.get("outcome") == "unknown":
            kind = "order_submit_unconfirmed"
        record = _audit_action(
            broker,
            session_id,
            remote_tool=remote_tool,
            kind=kind,
            outcome="error",
            mandate=mandate,
            intent=intent,
            broker_request=audit_request,
            broker_response=result if isinstance(result, dict) else {"raw": result},
            gate_decision={
                "allowed": True,
                "decision": _DECISION_ALLOW,
                "checked_limits": checked,
            },
            error=_error_message(result),
        )
    else:
        record = _audit_action(
            broker,
            session_id,
            remote_tool=remote_tool,
            kind="order_cancel_requested" if cancel_state == "requested" else audit_kind,
            outcome="accepted",
            mandate=mandate,
            intent=intent,
            broker_request=audit_request,
            broker_response=result,
            gate_decision={
                "allowed": True,
                "decision": _DECISION_ALLOW,
                "checked_limits": checked,
            },
        )

    if isinstance(result, dict) and record is not None:
        result = {**result, LIVE_ACTION_RESULT_KEY: record}
    if isinstance(result, dict):
        return result
    return {"status": "error", "error": "non-dict broker result"}


# --------------------------------------------------------------------------- #
# Decision helpers
# --------------------------------------------------------------------------- #


def _binance_spot_exposure(intent, balance, positions, orders, connector, config, quote_times):
    """Price the account, cross pairs and unfilled spot buys with consistent rates."""
    from src.trading.connectors.binance.spot import spot_pair, usdt_reference

    if (balance["balance_digest"] != positions["balance_digest"]
            or not isinstance(positions["positions"], list)
            or orders["status"] != "ok" or orders["is_testnet"] is not False
            or not isinstance(orders["open_orders"], list) or orders.get("symbol") is not None):
        raise ValueError("Incomplete Binance account")
    base, quote = spot_pair(intent.symbol)
    prices = {}

    def ticker(pair):
        if pair not in prices:
            value = _connector_quote_price(connector, config, pair, buy=True, quote_times=quote_times)
            if not value:
                raise ValueError("Missing Binance quote")
            prices[pair] = Decimal(str(value))
        return prices[pair]

    def usdt(asset):
        if not asset.isascii() or not asset.isalnum() or asset != asset.upper():
            raise ValueError("Unknown asset")
        return Decimal(1) if asset == "USDT" else ticker(asset + "/USDT")

    def positive(value):
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0:
            raise ValueError("Invalid spot size")
        return amount

    pair = f"{base}/{quote}"
    if intent.quantity is not None:
        price = ticker(pair)
        if intent.side == "buy" and intent.limit_price is not None:
            price = max(price, positive(intent.limit_price))
        amount = positive(intent.quantity) * price
    else:
        amount = positive(intent.notional_usd)
    amount *= usdt(quote)
    holdings = []
    for row in positions["positions"]:
        asset = row["symbol"]
        if asset != "USDT":
            # Sells reduce only spot units. Earn collateral cannot be sold in place.
            symbol = intent.symbol if asset == base and row["source"] == "spot" else "wallet:" + asset
            holdings.append((symbol, positive(row["quantity"]) * usdt(asset)))
    if intent.side == "sell" and quote != "USDT" and base != "USDT":
        # Receiving another coin creates exposure even as the sold coin declines.
        holdings.append(("proceeds:" + quote, amount))
    for row in orders["open_orders"]:
        if row["status"] != "open" or row["side"] not in ("buy", "sell"):
            raise ValueError("Ambiguous spot order")
        _, currency = spot_pair(row["symbol"])
        if row["side"] == "sell" and currency == "USDT":
            continue
        if row["side"] == "sell":
            raise ValueError("Outstanding cross-pair proceeds cannot be bounded")
        if row["order_type"] not in ("limit", "limit_maker"):
            raise ValueError("Unbounded spot buy")
        remaining = positive(row["remaining"])
        filled = Decimal(str(row["filled"]))
        if not filled.is_finite() or filled < 0 or remaining + filled != positive(row["quantity"]):
            raise ValueError("Unreconciled spot order")
        holdings.append(("pending:" + row["order_id"], remaining * positive(row["price"]) * usdt(currency)))
    rate, observed = usdt_reference()
    quote_times.append(datetime.fromisoformat(observed.replace("Z", "+00:00")))
    if not _quotes_current(quote_times):
        raise ValueError("Expired Binance conversion")
    return replace(intent, notional_usd=float(amount * rate)), {
        "positions": [{"symbol": symbol, "market_value": value * rate, "side": "buy"}
                      for symbol, value in holdings],
        "balance_digest": balance["balance_digest"],
    }


def _okx_spot_exposure(intent, balance, positions, orders):
    """Value the spot wallet independently of the derivatives position list."""
    from src.trading.connectors.okx.spot import FUNDING_CURRENCIES, spot_pair, spot_wallet

    _, quote = spot_pair(intent.symbol)
    if positions["positions"] != []:
        raise ValueError("Unsupported OKX book")
    wallet = spot_wallet(balance["account"])
    if not wallet or (quote != "USD" and quote not in wallet):
        raise ValueError("Missing quote conversion")

    def usd_rate(currency):
        if currency not in FUNDING_CURRENCIES:
            raise ValueError("Unsupported OKX quote currency")
        return Decimal(1) if currency == "USD" else wallet[currency][1] / wallet[currency][0]

    rate = usd_rate(quote)
    exposure = [
        {"symbol": f"{currency}-{quote}", "quantity": units, "market_value": usd}
        for currency, (units, usd) in wallet.items() if currency not in FUNDING_CURRENCIES
    ]
    # Reserve remaining buys. Unfilled sells cannot reduce existing exposure.
    if not isinstance(orders["open_orders"], list):
        raise ValueError("Missing OKX orders")
    for order in orders["open_orders"]:
        if (order["instrument_type"] != "SPOT" or order["trade_mode"] != "cash"
                or order["side"] not in ("buy", "sell")
                or order["status"] not in ("live", "partially_filled")):
            raise ValueError("Unsupported OKX open order")
        if order["side"] == "sell":
            continue
        asset, currency = order["symbol"].split("-")
        if not asset or order["order_type"] not in ("limit", "post_only", "ioc", "fok"):
            raise ValueError("Unbounded OKX buy")
        size, filled, price = (Decimal(str(order[k])) for k in ("quantity", "acc_filled_qty", "price"))
        if not all(x.is_finite() for x in (size, filled, price)) or not 0 <= filled < size or price <= 0:
            raise ValueError("Invalid OKX order size")
        reserved = (size - filled) * price * usd_rate(currency)
        exposure.append({"symbol": "pending:" + order["order_id"], "market_value": reserved, "side": "buy"})
    amount = Decimal(str(intent.notional_usd)) * rate
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Invalid OKX order value")
    return replace(intent, notional_usd=float(amount)), {"positions": exposure}


def _with_pending_commitments(broker, ref, positions, orders, intent):
    """Add priced commitments and require full stock coverage for pending sales."""
    from src.trading.equity_orders import alpaca_commitment

    if broker == "alpaca":
        if orders["status"] != "ok" or orders["is_paper"] is not False:
            raise ValueError
    elif live_account_ref(broker, orders) != ref:
        raise ValueError
    rows = orders["open_orders"]
    if not isinstance(rows, list):
        raise ValueError
    seen = set()
    sales = {}
    reserves = []
    for row in rows:
        oid = row["order_id"]
        if (type(oid) not in (int, str) or not oid or not str(oid).strip()
                or str(oid) in seen or (broker == "alpaca" and not isinstance(oid, str))):
            raise ValueError
        seen.add(str(oid))
        commitment = alpaca_commitment(row) if broker == "alpaca" else row
        if "pending_sell_qty" in commitment:
            side_key = {"alpaca": "side", "tiger": "action", "futu": "trd_side"}[broker]
            symbol = row["code" if broker == "futu" else "symbol"]
            qty = _exact_decimal(commitment["pending_sell_qty"])
            if (not isinstance(symbol, str) or not symbol.strip() or symbol.strip() != symbol
                    or row[side_key] not in ("sell", "SELL") or commitment.get("reserved_usd") is not None
                    or qty is None or qty <= 0):
                raise ValueError
            key = symbol.upper()
            sales[key] = sales.get(key, Decimal(0)) + qty
        else:
            value = commitment["reserved_usd"]
            if type(value) not in (int, float) or not 0 < value < float("inf"):
                raise ValueError
            reserves.append(value)
    if sales:
        _check_stock_coverage(broker, positions["positions"], sales, intent)
    return {**positions, "pending_usd": sum(reserves)}


def _check_stock_coverage(broker, holdings, sales, intent):
    """No credit for future fills. Available shares may already exclude frozen lots."""
    if not isinstance(holdings, list) or not all(isinstance(row, dict) for row in holdings):
        raise ValueError
    symbol_key = "code" if broker == "futu" else "symbol"
    for symbol, committed in sales.items():
        holding, = [row for row in holdings if str(row.get(symbol_key, "")).upper() == symbol]
        if broker == "alpaca":
            if holding["asset_class"] != "us_equity" or holding["side"] != "long":
                raise ValueError
            owned = _exact_decimal(holding["exact_quantity"])
            available = holding.get("qty_available")
        else:
            if holding["market"] != "US" or holding["currency"] != "USD":
                raise ValueError
            if broker == "futu":
                if holding["position_side"] != "LONG":
                    raise ValueError
                owned = _exact_decimal(holding["qty"])
                available = holding.get("can_sell_qty")
            else:
                if holding["sec_type"] != "STK":
                    raise ValueError
                owned = _exact_decimal(holding["quantity"])
                available = holding.get("salable_qty")
        if owned is None or committed > owned:
            raise ValueError
        if intent.side == "sell" and intent.symbol.upper() == symbol:
            new_qty = _exact_decimal(intent.quantity)
            if new_qty is None or new_qty <= 0 or committed + new_qty > owned:
                raise ValueError
            if available is not None and new_qty > _exact_decimal(available):
                raise ValueError


def _cancel_config(broker, module, config, mandate, request):
    """Pin cancellations to existing consent without requiring new-risk permission."""
    if broker not in SDK_ACCOUNT_BROKERS or getattr(config, "profile", None) != "live":
        return None
    if mandate is not None:
        ref = mandate.consent.account_ref
        if not ref or mandate.consent.broker != broker:
            return None
    elif not mandate_absent(broker):
        return None
    try:
        if broker == "etoro":
            if not _verified_etoro_reduction(module, config, mandate, "cancel_order", request):
                return None
        elif mandate is not None:
            if broker == "futu":
                # OpenD resolves the available accounts again inside modify_order.
                if not 0 < int(ref) < 2**64 or str(int(ref)) != ref or config.acc_id not in (0, int(ref)):
                    return None
                config = config.with_overrides(acc_id=int(ref))
                if config.profile != "live" or str(config.acc_id) != ref:
                    return None
            elif broker == "mt5":
                from src.trading.connectors.mt5._client import _account_scope

                if _account_scope(config) != ref:
                    return None
            elif broker == "tiger":
                if config.account != ref:
                    return None
            elif not _cancel_account_matches(broker, module, config, ref):
                return None
        if load_mandate(broker) != mandate or (mandate is None and not mandate_absent(broker)):
            return None
    except Exception as exc:
        logger.warning("Cannot verify %s cancellation account: %s", broker, type(exc).__name__)
        return None
    return config


def _cancel_account_matches(broker, module, config, ref):
    """Check identity only. Trading restrictions can still permit cancellation."""
    route = _alpaca_route(module) if broker == "alpaca" else None
    snapshot = _safe_read(module, "get_account_snapshot", config)
    if not consistent_live_read(broker, snapshot, account_ref=ref):
        return False
    if broker == "alpaca":
        account = snapshot.get("account")
        return (snapshot.get("is_paper") is False and isinstance(account, dict)
                and account.get("account_number") == ref and _alpaca_route(module) == route)
    if not isinstance(ref, str) or len(ref) != 64 or snapshot.get("account_scope") != ref:
        return False
    if broker == "binance":
        return snapshot.get("is_testnet") is False
    return broker == "okx" and snapshot.get("is_demo") is False


def _verified_etoro_reduction(module, config, mandate, tool, request):
    """Match one existing target before reducing risk, including during a halt."""
    from src.trading.connectors.etoro.sdk import _account_scope

    if getattr(config, "profile", None) != "live" or not isinstance(request, dict):
        return False
    cancel = tool == "cancel_order"
    snapshot = _safe_read(module, "get_open_orders" if cancel else "get_account_snapshot", config)
    if not consistent_live_read("etoro", snapshot):
        return False
    if cancel:
        if not _matches_etoro_open_order(snapshot, request, config):
            return False
    elif not _matches_etoro_copy(snapshot, tool, request):
        return False
    cid = etoro_live_ref(_safe_read(module, "get_user_profile", config))
    return bool(cid and snapshot.get("account_scope") == _account_scope(config, cid)
                and (mandate is None or mandate.consent.account_ref == cid)
                and load_mandate("etoro") == mandate)


def _matches_etoro_open_order(snapshot, request, config):
    from src.trading.connectors.etoro.instruments import resolve_instrument_id
    from src.trading.connectors.etoro.trading import _positive_id

    target = _positive_id(request.get("order_id"))
    orders = snapshot.get("open_orders")
    if not target or not isinstance(orders, list) or not all(isinstance(row, dict) for row in orders):
        return False
    matches = [row for row in orders if _positive_id(row.get("order_id")) == target]
    if len(matches) != 1 or matches[0].get("order_kind") not in ("ordersForOpen", "entryOrders", "delayedOrderForOpen"):
        return False
    if request.get("symbol") is None:
        return True
    try:
        return resolve_instrument_id(request["symbol"], config) == matches[0].get("instrument_id")
    except Exception:
        return False


def _matches_etoro_copy(snapshot, tool, request):
    if tool == "copy_start_or_adjust":
        amount = request.get("amount")
        if type(amount) not in (float, int) or not math.isfinite(amount) or amount >= 0:
            return False
        target, aliases = request.get("parent_cid"), ("parentCID", "parentCid")
    else:
        if request.get("unregister_type", "Close") not in ("Close", "Detach"):
            return False
        target, aliases = request.get("mirror_id"), ("mirrorID", "mirrorId")
    if type(target) is not int or not 0 < target < 2**63:
        return False
    try:
        portfolio = snapshot["account"]["portfolio"]["clientPortfolio"]
        mirrors = portfolio["mirrors"]
    except (KeyError, TypeError):
        return False
    if not isinstance(mirrors, list) or not consistent_live_read("etoro", {"status": "ok", **portfolio}):
        return False
    matches = 0
    for row in mirrors:
        if not isinstance(row, dict):
            return False
        ids = [row[k] for k in aliases if k in row]
        if not ids or any(type(i) is not int or not 0 < i < 2**63 or i != ids[0] for i in ids):
            return False
        matches += ids[0] == target
    return matches == 1


def _check_etoro_book(session_id, mandate, intent, positions, balance):
    """An empty normalized list alone cannot exclude pending or copied risk."""
    from src.trading.connectors.etoro.sdk import EtoroConfig, _account_scope, empty_direct_book

    try:
        account = balance["account"]
        aggregate = account["aggregated_portfolio"]
        cid = aggregate["cid"]
        clear = (
            consistent_live_read("etoro", positions) and consistent_live_read("etoro", balance)
            and positions["environment"] == balance["environment"] == "live"
            and account["pnl"]["account_currency"] == aggregate["accountCurrency"] == "USD"
            and type(cid) is int and cid > 0 and str(cid) == mandate.consent.account_ref
            and positions["account_scope"] == balance["account_scope"] == _account_scope(EtoroConfig(profile="live"), cid)
            and aggregate["instrumentAggregates"] == aggregate["mirrors"] == []
            and positions["positions"] == []
            and positions["book_clear"] is True
            and empty_direct_book(account["portfolio"])
        )
    except (TypeError, KeyError):
        clear = False
    if not clear:
        return _deny("etoro", session_id,
                     "Cannot verify USD exposure. Check the authorized eToro account, positions, pending orders and copy allocations.",
                     ["mandate", "account", "positions", "open_orders", "mirrors"], mandate, intent=intent)
    return None


def _reserve_and_recheck(broker, session_id, mandate, intent, connector_module, config, quote_times):
    """Reserve under the broker lock and release only on a pre-dispatch refusal."""
    try:
        slot = reserve_daily_slot(broker, mandate.hard_caps.max_trades_per_day)
    except DailyCountError as exc:
        return _deny(
            broker, session_id, f"{exc}. Check storage and reconcile the daily order count.",
            ["mandate", "daily_count"], mandate, intent=intent,
        )
    refusal = _recheck_authority(broker, session_id, mandate, intent, connector_module, config, quote_times)
    if refusal is not None:
        try:
            release_daily_slot(broker, slot)
        except DailyCountError:
            logger.warning("Unsent %s action may still occupy a daily slot", broker)
            refusal["daily_count_unconfirmed"] = True
    return refusal


def _recheck_authority(broker, session_id, mandate, intent, connector_module, config, quote_times):
    """Reject stale approval after slow reads and lock waits, before dispatch."""
    checked = ["mandate", "dispatch_recheck"]
    if broker == "etoro":
        checked.append("account")
        ref = mandate.consent.account_ref
        if (not ref or getattr(config, "profile", None) != "live"
                or etoro_live_ref(_safe_read(connector_module, "get_user_profile", config)) != ref):
            return _deny(broker, session_id, "Verify eToro real account and write permission, then renew authorization",
                         checked, mandate, intent=intent, reauth=True)
    if load_mandate(broker) != mandate or mandate.consent.broker != broker:
        return _deny(broker, session_id, "mandate changed or unavailable — review authorization",
                     checked, mandate, intent=intent, reauth=True)
    checked.append("expiry")
    if _is_expired(mandate):
        return _deny(broker, session_id, "mandate expired or not yet valid — check the clock and re-authorize",
                     checked, mandate, intent=intent, reauth=True)
    checked.append("halt_flag")
    if halt_flag_set(broker):
        return _deny(broker, session_id, "live trading halted", checked, mandate, intent=intent)
    if broker == "binance" or (broker == "okx" and intent.quantity is not None):
        if not _quotes_current(quote_times):
            return _deny(broker, session_id, "Refresh spot prices and retry the order check.",
                         [*checked, "quote"], mandate, intent=intent, reason_code="quote_expired")
    return None


def _submission_receipt(action, result):
    """Match Alpaca's own order fields before charging or clearing a pending write."""
    if not _consistent_alpaca_recovery(action, result, write=True):
        return None
    evidence = _validate_recovery_evidence(action, {"status": "ok", "order": result.get("order_evidence")})
    if (not evidence or evidence["broker_order_id"] != result.get("order_id")
            or action.client_order_id != result.get("client_order_id")):
        return None
    try:
        pending_action.RecoveredOrderEvidence.model_validate(evidence)
    except ValueError:
        return None
    return evidence


def _consistent_alpaca_recovery(action, response, *, write=False):
    """Check optional identity echoes against the original pending action."""
    if not consistent_live_read("alpaca", response, write=write):
        return False
    for section in (response, response.get("order"), response.get("account"),
                    response.get("order_evidence"), response.get("config")):
        if not isinstance(section, dict):
            continue
        if section.get("account_digest", action.account_digest) != action.account_digest:
            return False
        for key in ("account_number", "account"):
            if key not in section or (key == "account" and isinstance(section[key], dict)):
                continue
            if not isinstance(section[key], str) or alpaca_account_digest(section[key]) != action.account_digest:
                return False
    return True


def _matches_recovery_account(connector, config, action, route):
    """Verify the original live account without granting any new authority."""
    if action.account_digest is None or _alpaca_route(connector) != route:
        return False
    snapshot = _safe_read(connector, "get_account_snapshot", config)
    if not _consistent_alpaca_recovery(action, snapshot) or snapshot.get("is_paper") is not False:
        return False
    account = snapshot.get("account")
    return (isinstance(account, dict) and bool(account.get("account_number"))
            and _alpaca_route(connector) == route)


def _alpaca_route(connector):
    """Compare the direct or TAP credential route without recording credentials."""
    identify = getattr(connector, "credential_route", None)
    return identify() if identify else "direct"


def _confirmed_submission(broker, intent, mandate, result):
    """Require a broker order identifier and reject conflicting receipt fields."""
    if not consistent_live_read(broker, result, account_ref=mandate.consent.account_ref, write=True):
        return False
    order_id = result.get("order_id")
    if not isinstance(order_id, str) or order_id.strip().lower() in ("", "0", "none", "null"):
        return False
    if any(result.get(key, "accepted") not in ("accepted", "open", "closed", "filled")
           for key in ("state", "order_status")):
        return False
    if result.get("profile") != "live":
        return False
    symbol = intent.symbol
    if broker == "binance":
        from src.trading.connectors.binance.shaping import normalize_symbol

        symbol = normalize_symbol(symbol)
    actual = result.get("symbol")
    if not isinstance(actual, str) or actual.strip().upper() != symbol or result.get("side") != intent.side:
        return False
    ref = mandate.consent.account_ref
    if broker == "futu":
        return (result.get("trd_env") == "REAL" and type(result.get("acc_id")) is int
                and str(result["acc_id"]) == ref
                and result.get("broker_order_status") in ("SUBMITTED", "FILLED_PART", "FILLED_ALL"))
    if broker == "tiger":
        return result.get("is_paper") is False and result.get("account") == ref
    if broker == "binance":
        return result.get("is_testnet") is False and result.get("order_status") in ("open", "closed")
    if broker in ("mt5", "okx"):
        return result.get("is_demo") is False
    if broker == "etoro":
        return result.get("environment") == "live" and bool(result.get("request_id"))
    return False


def _allow(broker, session_id, connector_module, config, intent, place_kwargs, mandate, positions, route, quote_times) -> dict[str, Any]:
    """Send one order with a pending marker or a durable daily reservation."""
    pending = None
    if broker == "alpaca":
        pre_position_qty = _pre_position_qty(positions, intent.symbol)
        if place_kwargs.get("quantity") is not None and pre_position_qty is None:
            return _deny(
                broker, session_id, "exact pre-position evidence is unavailable",
                ["mandate", "expiry", "halt_flag", "pending_action", "position"],
                mandate, intent=intent,
                reason_code="pending_position_evidence_unavailable",
            )
        try:
            pending = pending_action.new_pending_order(
                broker, place_kwargs,
                pre_position_qty=pre_position_qty,
                account_digest=alpaca_account_digest(mandate.consent.account_ref),
            )
            pending_action.save_pending_action(pending)
        except Exception as exc:  # noqa: BLE001 - missing evidence forbids the write
            logger.warning("pending action write failed for %s: %s", broker, exc)
            return _deny(
                broker, session_id, "pending broker action could not be persisted",
                ["mandate", "expiry", "halt_flag", "pending_action"], mandate,
                intent=intent, reason_code="pending_action_persist_failed",
            )
        place_kwargs = {**place_kwargs, "client_order_id": pending.client_order_id}

    if broker == "binance" and not connector_module._matches_live_scope(
        config, mandate.consent.account_ref, positions["balance_digest"]
    ):
        return _deny(broker, session_id, "Binance account or balance changed. Refresh before retrying.",
                     ["mandate", "account", "dispatch_recheck"], mandate, intent=intent)
    if broker == "okx" and not connector_module._matches_live_scope(config, mandate.consent.account_ref):
        return _deny(broker, session_id, "OKX account changed. Review the approved spot account.",
                     ["mandate", "account", "dispatch_recheck"], mandate, intent=intent, reauth=True)
    check = _recheck_authority if pending is not None else _reserve_and_recheck
    refusal = check(broker, session_id, mandate, intent, connector_module, config, quote_times)
    if refusal is None and pending is not None and _alpaca_route(connector_module) != route:
        refusal = _deny(
            broker, session_id, "Alpaca credential route changed. Check the selected account and restart the order check.",
            ["mandate", "account", "dispatch_recheck"], mandate, intent=intent, reauth=True,
        )
    if refusal is not None:
        if pending is not None:
            # No submit occurred. Never remove another action's recovery marker.
            try:
                pending_action.clear_pending_action(broker, pending.action_id)
            except Exception as exc:  # keep the recovery block on storage failure
                logger.error("unsent order marker cleanup failed for %s: %s", broker, exc)
        return refusal

    try:
        result = connector_module.place_order(config, **place_kwargs)
    except Exception:  # A timeout may follow a successful submission.
        logger.warning("Live submission unconfirmed for %s", broker)
        result = None

    receipt = _submission_receipt(pending, result) if pending else None
    tap_denied = (
        pending is not None and isinstance(result, dict) and result.get("status") == "error"
        and result.get("via") == "tap" and result.get("tap_decision") == "denied"
        and result.get("client_order_id") == pending.client_order_id
        and set(result) <= {"status", "error", "via", "tap_decision", "client_order_id"}
    )
    if receipt is not None:
        result = {**result, "order_evidence": receipt}
    rejected = tap_denied or (receipt is not None and receipt["order_status"] == "rejected")
    if tap_denied:
        result = {"status": "error", "error": "Order denied by TAP approver.", "via": "tap",
                  "client_order_id": pending.client_order_id, "tap_decision": "denied"}
    elif rejected:
        result = {"status": "error", "error": "Order rejected by Alpaca.", "order_id": receipt["broker_order_id"],
                  "client_order_id": pending.client_order_id, "order_status": "rejected"}
    elif (pending is not None and receipt is None) or (
        pending is None and not _confirmed_submission(broker, intent, mandate, result)
    ):
        request_id = result.get("request_id") if broker == "etoro" and isinstance(result, dict) else None
        result = {
            "status": "error", "outcome": "unknown", "retryable": False,
            "error_code": "order_outcome_unknown",
            **({"request_id": request_id} if request_id else {}),
            "error": "Submission unconfirmed. Check the same account's orders and fills before retrying.",
            **({"client_order_id": pending.client_order_id} if pending else {}),
        }
    is_error = not isinstance(result, dict) or str(result.get("status", "")).lower() != "ok"
    accounting_failed = False
    checked = [
        "mandate",
        "expiry",
        "halt_flag",
        "exclude_symbols",
        "allowed_instruments",
        "asset_classes",
        "max_order_notional_usd",
        "max_total_exposure_usd",
        "max_leverage",
        "max_trades_per_day",
        "account_funding_usd",
        "universe_floors",
    ]
    if is_error:
        record = _audit(
            broker,
            session_id,
            kind="order_submit_unconfirmed" if result.get("outcome") == "unknown" else "order_rejected",
            outcome="rejected" if rejected else "error",
            mandate=mandate,
            intent=intent,
            broker_request=dict(place_kwargs),
            broker_response=result,
            gate_decision={"allowed": True, "decision": _DECISION_ALLOW, "checked_limits": checked,
                           **({"reason_code": "pending_action_unresolved"} if pending and not rejected else {})},
            error=_error_message(result),
        )
    else:
        try:
            if pending is not None:
                increment_daily_count(broker, pending.action_id)
        except DailyCountError:
            accounting_failed = True
        record = _audit(
            broker,
            session_id,
            kind="order_placed",
            outcome="filled" if receipt and receipt["order_status"] == "filled" else "accepted",
            mandate=mandate,
            intent=intent,
            broker_request=dict(place_kwargs),
            broker_response=result,
            gate_decision={"allowed": True, "decision": _DECISION_ALLOW, "checked_limits": checked,
                           **({"reason_code": "daily_action_accounting_failed"} if accounting_failed else {})},
        )
    if isinstance(result, dict) and record is not None:
        result = {**result, LIVE_ACTION_RESULT_KEY: record}
    if pending is not None:
        cleared = False
        if (receipt is not None or tap_denied) and not accounting_failed and record is not None:
            try:
                pending_action.clear_pending_action(broker, pending.action_id)
                cleared = True
            except Exception as exc:  # noqa: BLE001 - retain the recovery block
                logger.warning("pending action clear failed for %s: %s", broker, exc)
        if not cleared:
            result = {
                **result,
                "client_order_id": pending.client_order_id,
                "recovery_pending": True,
                "reason_code": "pending_action_unresolved",
            }
    return result


def _recover_pending_order(broker, session_id, connector, config, mandate, action):
    """Resolve one Alpaca submission by exact identity, never by resubmission."""
    checked = ["mandate", "expiry", "halt_flag", "pending_action", "exact_broker_evidence"]

    def unresolved(reason):
        return _deny(
            broker, session_id, reason, checked, mandate,
            intent=None, reason_code="pending_action_unresolved",
        )

    route = _alpaca_route(connector)
    checked.append("original_live_account")
    if not _matches_recovery_account(connector, config, action, route):
        return unresolved("Verify the original live account and pending order before retrying.")
    lookup = getattr(connector, "get_order_by_client_order_id", None)
    if lookup is None:
        return unresolved("connector lacks exact order recovery")
    try:
        response = lookup(config, client_order_id=action.client_order_id)
    except Exception as exc:  # noqa: BLE001 - read failure is insufficient evidence
        response = {"status": "error", "error": str(exc)}
    if not _matches_recovery_account(connector, config, action, route):
        return unresolved("Account changed during order recovery. Reconnect the original account.")
    evidence = _validate_recovery_evidence(action, response) if _consistent_alpaca_recovery(action, response) else None
    if evidence is None:
        return unresolved("exact broker evidence is missing or contradictory")

    status = evidence["order_status"]
    filled = Decimal(str(evidence["filled_qty"]))
    working = {"accepted", "new", "open", "pending_new", "accepted_for_bidding"}
    terminal = {"rejected", "canceled", "expired"}
    fill_statuses = {"partially_filled", "filled"}
    if (filled == 0 and status in fill_statuses) or (
        filled > 0 and status not in fill_statuses | {"canceled", "expired"}
    ):
        return _halt_fill_recovery(
            broker, session_id, mandate, action, evidence, None,
            "broker status contradicts filled quantity", checked,
        )
    prior = action.resolution
    if prior is not None:
        if (evidence["broker_order_id"] != prior.broker_order_id
                or evidence["submitted_at"] != prior.submitted_at
                or filled < Decimal(str(prior.filled_qty)) or status == "rejected"):
            return unresolved("Order identity or cumulative fills conflict with previous recovery.")
        if action.phase == "resolved_needs_revalidation" and (status in working or (
            status == "partially_filled" and filled == Decimal(str(prior.filled_qty))
        )):
            return _recovery_refusal(
                broker, "Original order is still working. Check its status before placing a new order.",
                reason_code="pending_action_needs_revalidation",
            )
    if status != "rejected" and prior is None:
        try:
            increment_daily_count(broker, action.action_id)
        except DailyCountError:
            return unresolved("recovered order could not be durably accounted")
    if filled > 0:
        return _recover_correlated_fill(
            broker, session_id, connector, config, mandate, action, evidence, checked, route
        )

    record = _audit(
        broker, session_id,
        kind="order_rejected" if status == "rejected" else "order_placed",
        outcome="rejected" if status == "rejected" else ("filled" if status == "filled" else "accepted"),
        mandate=mandate, intent=None,
        broker_request=action.request.model_dump(mode="json"), broker_response=evidence,
        gate_decision={"allowed": False, "decision": _DECISION_DENY,
                       "checked_limits": checked, "reason_code": "exact_submit_recovered",
                       "action_id": action.action_id},
    )
    if record is None:
        return _recovery_refusal(broker, "recovery audit was not durable")
    if status in working:
        try:
            pending_action.transition_to_revalidation(action, evidence)
        except Exception as exc:  # noqa: BLE001 - retain the recovery block
            logger.warning("pending action transition failed for %s: %s", broker, exc)
            return _recovery_refusal(broker, "recovered order transition was not durable", record)
        return _recovery_refusal(
            broker, "recovered working order requires policy revalidation", record,
            reason_code="pending_action_needs_revalidation",
        )
    if status in terminal:
        try:
            pending_action.clear_pending_action(broker, action.action_id)
        except Exception as exc:  # noqa: BLE001 - retain the recovery block
            logger.warning("pending action clear failed for %s: %s", broker, exc)
            return _recovery_refusal(broker, "terminal recovery could not be cleared", record)
        return _recovery_refusal(
            broker, "exact terminal broker outcome recovered", record,
            reason_code="pending_action_resolved_terminal", recovery_pending=False,
        )
    return _recovery_refusal(broker, "exact fill requires position attribution", record)


def _recover_correlated_fill(
    broker, session_id, connector, config, mandate, action, evidence, checked, route
):
    """Attribute an exact quantity fill to the signed broker position delta."""
    request_qty = _exact_decimal(action.request.quantity)
    status = evidence["order_status"]
    persisted = action.position_resolution
    same_resolution = (
        action.phase == "resolved_fill_pending_audit"
        and action.resolution is not None
        and action.resolution.model_dump(mode="json") == evidence
        and persisted is not None
    )
    if same_resolution:
        positions = None
        before = _exact_decimal(persisted.pre_position_qty)
        after = _exact_decimal(persisted.current_position_qty)
        filled = _exact_decimal(persisted.attributed_filled_qty)
    else:
        positions = _safe_read(connector, "get_positions", config)
        if not _matches_recovery_account(connector, config, action, route):
            return _recovery_refusal(broker, "Account changed while checking fills. Reconnect the original account.")
        if not _consistent_alpaca_recovery(action, positions) or positions.get("is_paper") is not False:
            positions = None
        before = _exact_decimal(action.pre_position_qty)
        after = _exact_position_qty(positions, action.request.symbol)
        filled = _exact_decimal(evidence["filled_qty"])
    coherent_size = (
        request_qty is not None
        and filled is not None
        and 0 < filled <= request_qty
        and before is not None
        and after is not None
        and (status != "filled" or filled == request_qty)
        and (status not in {"partially_filled", "canceled", "expired"} or filled < request_qty)
    )
    expected_after = None
    if coherent_size:
        expected_after = before + filled if action.request.side == "buy" else before - filled
    if not coherent_size or after != expected_after:
        return _halt_fill_recovery(
            broker, session_id, mandate, action, evidence, positions,
            "exact fill does not match durable quantity and signed position evidence",
            checked,
        )
    position_evidence = {
        "pre_position_qty": format(before, "f"),
        "current_position_qty": format(after, "f"),
        "attributed_filled_qty": format(filled, "f"),
    }
    if not same_resolution:
        try:
            action = pending_action.transition_to_fill_resolution(
                action, evidence, position_evidence
            )
        except Exception as exc:  # noqa: BLE001 - original marker remains fail-closed
            logger.warning("fill resolution persistence failed for %s: %s", broker, exc)
            return _recovery_refusal(broker, "fill resolution was not durable")

    broker_response = {"order": evidence, "position_evidence": position_evidence}
    record = _audit(
        broker, session_id, kind="order_placed", outcome="filled", mandate=mandate,
        intent=None, broker_request=action.request.model_dump(mode="json"),
        broker_response=broker_response,
        gate_decision={"allowed": False, "decision": _DECISION_DENY,
                       "checked_limits": checked + ["signed_position_delta"],
                       "reason_code": "exact_fill_attributed", "action_id": action.action_id},
    )
    if record is None:
        return _recovery_refusal(broker, "fill attribution audit was not durable")
    if status == "partially_filled":
        try:
            pending_action.transition_to_revalidation(action, evidence)
        except Exception as exc:  # noqa: BLE001 - retain exact evidence
            logger.warning("fill recovery transition failed for %s: %s", broker, exc)
            return _recovery_refusal(broker, "fill transition was not durable", record)
        return _recovery_refusal(
            broker, "working partial fill requires policy revalidation", record,
            reason_code="pending_action_needs_revalidation",
        )
    try:
        pending_action.clear_pending_action(broker, action.action_id)
    except Exception as exc:  # noqa: BLE001 - retain exact evidence
        logger.warning("fill recovery clear failed for %s: %s", broker, exc)
        return _recovery_refusal(broker, "resolved fill could not be cleared", record)
    return _recovery_refusal(
        broker, "exact terminal fill recovered", record,
        reason_code="pending_action_resolved_fill", recovery_pending=False,
    )


def _halt_fill_recovery(broker, session_id, mandate, action, evidence, positions, reason, checked):
    try:
        trip_halt(by="file", reason=reason, broker=broker)
    except Exception as exc:  # noqa: BLE001 - marker remains the fail-closed gate
        logger.error("fill recovery could not persist broker halt for %s: %s", broker, exc)
    record = _audit(
        broker, session_id, kind="halt_tripped", outcome="blocked", mandate=mandate,
        intent=None, broker_request=action.request.model_dump(mode="json"),
        broker_response={"order": evidence, "positions": positions},
        gate_decision={"allowed": False, "decision": _DECISION_DENY,
                       "checked_limits": checked + ["signed_position_delta"],
                       "reason_code": "pending_action_fill_inconsistent",
                       "action_id": action.action_id}, error=reason,
    )
    return _recovery_refusal(
        broker, reason, record, reason_code="pending_action_fill_inconsistent"
    )


def _exact_position_qty(positions, symbol) -> Decimal | None:
    rows = positions.get("positions", positions.get("data")) if isinstance(positions, dict) else positions
    if not isinstance(rows, list):
        return None
    target = str(symbol).strip().upper()
    matches = [row for row in rows if isinstance(row, dict)
               and str(row.get("symbol") or "").strip().upper() == target]
    if not matches:
        return Decimal(0)
    if len(matches) != 1:
        return None
    row = matches[0]
    exact_value = row.get("exact_quantity")
    try:
        quantity = _exact_decimal(
            exact_value if exact_value is not None else row.get("quantity", row.get("qty"))
        )
    except InvalidOperation:
        return None
    if quantity is None:
        return None
    if (
        exact_value is None
        and str(row.get("side") or "").strip().lower() in {"short", "sell"}
        and quantity > 0
    ):
        quantity = -quantity
    return quantity


def _validate_recovery_evidence(action, response) -> dict[str, Any] | None:
    order = response.get("order") if isinstance(response, dict) and response.get("status") == "ok" else None
    if (
        not isinstance(order, dict)
        or not isinstance(order.get("broker_order_id"), str)
        or order["broker_order_id"].strip().lower() in {"", "none", "null"}
    ):
        return None
    request = action.request
    expected = {"client_order_id": action.client_order_id, "symbol": request.symbol,
                "side": request.side, "order_type": request.order_type,
                "time_in_force": request.time_in_force}
    if any(order.get(key) != value for key, value in expected.items()):
        return None
    try:
        submitted = datetime.fromisoformat(str(order.get("submitted_at") or "").replace("Z", "+00:00"))
        normalized = dict(order)
        normalized.pop("account_digest", None)
        normalized.pop("account_number", None)
        for key in ("quantity", "notional", "limit_price"):
            actual, wanted = _exact_decimal(order.get(key)), _exact_decimal(getattr(request, key))
            if actual != wanted:
                return None
            normalized[key] = format(actual, "f") if actual is not None else None
        filled = _exact_decimal(order.get("filled_qty"))
    except (InvalidOperation, ValueError):
        return None
    status = str(order.get("order_status") or "").strip().lower()
    supported = {"accepted", "new", "open", "pending_new", "accepted_for_bidding",
                 "rejected", "canceled", "expired", "partially_filled", "filled"}
    if submitted.tzinfo is None or filled is None or filled < 0 or status not in supported:
        return None
    normalized.update(broker_order_id=str(order["broker_order_id"]), filled_qty=format(filled, "f"),
                      order_status=status, submitted_at=submitted.isoformat())
    return normalized


def _exact_decimal(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise InvalidOperation
    number = Decimal(str(value))
    if not number.is_finite():
        raise InvalidOperation
    return number


def _recovery_refusal(
    broker, reason, record=None, *, reason_code="pending_action_unresolved", recovery_pending=True
) -> dict[str, Any]:
    result = _refusal(broker, decision=_DECISION_DENY, reason=reason, reauth=False, record=record)
    result.update(reason_code=reason_code, recovery_pending=recovery_pending)
    return result


def _deny(broker, session_id, reason, checked, mandate, *, intent, reauth=False, reason_code=None) -> dict[str, Any]:
    """Audit + return a refusal for a pre-check / structural DENY."""
    record = _audit(
        broker,
        session_id,
        kind="order_rejected",
        outcome="blocked",
        mandate=mandate,
        intent=intent,
        broker_request=None,
        broker_response=None,
        gate_decision={"allowed": False, "decision": _DECISION_DENY, "checked_limits": checked,
                       **({"reason_code": reason_code} if reason_code else {})},
        error=reason,
    )
    result = _refusal(broker, decision=_DECISION_DENY, reason=reason, reauth=reauth, record=record)
    if reason_code:
        result["reason_code"] = reason_code
    return result


def _deny_breach(broker, session_id, breach, mandate, intent, reauth) -> dict[str, Any]:
    """Audit + return a refusal for a ``check_mandate`` breach."""
    decision = _DECISION_PAUSE if reauth else _DECISION_DENY
    record = _audit(
        broker,
        session_id,
        kind="breach",
        outcome="blocked",
        mandate=mandate,
        intent=intent,
        broker_request=None,
        broker_response=None,
        gate_decision={
            "allowed": False,
            "decision": decision,
            "limit": breach.limit,
            "kind": breach.kind,
            "limit_value": breach.limit_value,
            "attempted_value": breach.attempted_value,
        },
        error=breach.detail or f"order breaches {breach.limit}",
    )
    return _refusal(
        broker,
        decision=decision,
        reason=breach.detail or f"order breaches {breach.limit}",
        reauth=reauth,
        breach=breach,
        record=record,
    )


def _refusal(broker, *, decision, reason, reauth, breach=None, record=None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "blocked",
        "decision": decision,
        "reason": reason,
        "broker": broker,
        "requires_reauthorization": reauth,
    }
    if record is not None:
        payload[LIVE_ACTION_RESULT_KEY] = record
    if breach is not None:
        payload["breach"] = {
            "broker": breach.broker,
            "limit": breach.limit,
            "limit_value": breach.limit_value,
            "attempted_value": breach.attempted_value,
            "overage": breach.overage,
            "kind": breach.kind,
            "detail": breach.detail,
            "proposed_action": {
                "symbol": breach.proposed_action.symbol,
                "side": breach.proposed_action.side,
                "notional_usd": breach.proposed_action.notional_usd,
                "quantity": breach.proposed_action.quantity,
                "instrument_type": breach.proposed_action.instrument_type.value,
            },
        }
    return payload


# --------------------------------------------------------------------------- #
# Notional normalization + reads
# --------------------------------------------------------------------------- #


def _normalize_notional(intent: OrderIntent, connector_module: Any, config: Any) -> OrderIntent | None:
    """Stamp a single authoritative ``notional_usd`` (quantity → priced).

    Currency note: the connector quote is the broker's native currency (HKD for
    HK, CNH for A-share). The mandate caps are USD; treating a local-currency
    figure as USD OVER-states USD exposure for HKD/CNH (≈7-8x), so the caps bind
    CONSERVATIVELY (over-deny, never under-deny). FX normalization is a follow-up
    before HK/CN are promoted past the structural asset-class gate.
    """
    if intent.quantity is None:
        return intent
    implied = _implied_notional(intent, connector_module, config)
    if implied is None or not math.isfinite(implied) or implied <= 0:
        return None
    explicit = intent.notional_usd if intent.notional_usd is not None else 0.0
    enforced = max(float(explicit), implied)
    return replace(intent, notional_usd=enforced)


def _implied_notional(intent: OrderIntent, connector_module: Any, config: Any) -> float | None:
    """USD notional implied by ``intent.quantity``, fail-closed.

    A connector whose quantities are not unit-sized (MT5 lots: 1 lot EURUSD ==
    100,000 EUR) exposes ``quantity_notional_usd(config, symbol, quantity)``.
    When present the hook is AUTHORITATIVE and there is deliberately NO fallback
    to ``quantity x quote price`` — that product under-states a lot-sized order
    by roughly the contract size, which would silently disarm every USD cap.
    Without the hook, use the matching connector quote only.
    """
    sizer = getattr(connector_module, "quantity_notional_usd", None)
    if sizer is not None:
        try:
            options = {"limit_price": intent.limit_price} if intent.limit_price is not None else {}
            value = sizer(config, intent.symbol, intent.quantity, **options)
        except Exception as exc:  # noqa: BLE001 - sizing failure → fail-closed
            logger.warning("connector notional sizing failed for %s: %s", intent.symbol, exc)
            return None
        return _price_number(value)
    price = _connector_quote_price(connector_module, config, intent.symbol, buy=intent.side == "buy")
    # A buy limit is fillable anywhere up to its limit, so the cap must be
    # sized for the worse of the two (#18): pricing it at the quote alone
    # would let a limit at 2x the market fill at twice the authorized amount.
    # Sell limits do not create exposure, so the quote stands there.
    if (
        intent.side == "buy"
        and intent.limit_price is not None
        and price is not None
    ):
        price = max(price, intent.limit_price)
    if price is None:
        return None
    return intent.quantity * price


def _price_number(value: object) -> float | None:
    """Accept finite nonnegative prices, including a zero for an unavailable side."""
    if isinstance(value, bool) or isinstance(value, str) and ("_" in value or not value.isascii()):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price >= 0 else None


def _quote_now() -> datetime:
    return datetime.now(timezone.utc)


def _quotes_current(stamps: list[datetime]) -> bool:
    """Apply the Binance USDT/USD reference window to every spot pricing leg."""
    now = _quote_now()
    return bool(stamps) and all(
        stamp.tzinfo is not None and 0 <= (now - stamp).total_seconds() <= 300 for stamp in stamps
    )


def _connector_quote_price(
    connector_module: Any, config: Any, symbol: str, *, buy: bool = False,
    quote_times: list[datetime] | None = None,
) -> float | None:
    """Check the requested instrument and bound buy exposure by the available ask."""
    try:
        result = connector_module.get_quote(symbol, config=config)
    except Exception:
        logger.warning("Connector quote unavailable for %s", symbol)
        return None
    expected = symbol.strip().upper()
    if (not isinstance(result, dict) or result.get("status") != "ok" or result.get("symbol") != expected
            or result.get("error") or result.get("error_code") or result.get("partial") or result.get("truncated")
            or result.get("complete", True) is not True or result.get("environment", "live") != "live"
            or result.get("profile", "live") != "live"
            or any(result.get(flag, False) is not False for flag in ("is_paper", "is_demo", "is_testnet"))):
        return None
    quote = result.get("quote")
    if not isinstance(quote, dict) or any(quote.get(key, expected) != expected for key in ("symbol", "code")):
        return None
    prices = []
    for key in ("last", "ask", "bid", "close"):
        value = quote.get(key)
        if value is None or value == "":
            continue
        price = _price_number(value)
        if price is None:
            return None
        if price and (not prices or key != "close"):
            prices.append(price)
    if not prices:
        return None
    if quote_times is not None:
        raw = quote.get("time")
        if not isinstance(raw, str) or len(raw) != 13 or not raw.isascii() or not raw.isdigit():
            return None
        stamp = datetime.fromtimestamp(int(raw) / 1000, timezone.utc)
        if not _quotes_current([stamp]):
            return None
        quote_times.append(stamp)
    return max(prices) if buy else prices[0]


def _safe_read(connector_module: Any, fn_name: str, config: Any) -> object:
    """Call a connector read fn, returning ``None`` on any error (fail-closed)."""
    fn = getattr(connector_module, fn_name, None)
    if fn is None:
        return None
    try:
        result = fn(config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("connector read %s failed: %s", fn_name, type(exc).__name__)
        return None
    if isinstance(result, dict) and str(result.get("status", "")).lower() == "error":
        return None
    return result


def _pre_position_qty(positions: object, symbol: str) -> str | None:
    quantity = _exact_position_qty(positions, symbol)
    return format(quantity, "f") if quantity is not None else None


# --------------------------------------------------------------------------- #
# Audit + misc
# --------------------------------------------------------------------------- #


def _audit(
    broker, session_id, *, kind, outcome, mandate, intent, broker_request, broker_response, gate_decision, error=None
) -> dict | None:
    return _audit_action(
        broker,
        session_id,
        remote_tool=_REMOTE_TOOL,
        kind=kind,
        outcome=outcome,
        mandate=mandate,
        intent=intent,
        broker_request=broker_request,
        broker_response=broker_response,
        gate_decision=gate_decision,
        error=error,
        require_durable=broker == "alpaca",
    )


def _audit_action(
    broker,
    session_id,
    *,
    remote_tool: str,
    kind,
    outcome,
    mandate,
    intent,
    broker_request,
    broker_response,
    gate_decision,
    error=None,
    require_durable=False,
) -> dict | None:
    consent = mandate.consent if mandate is not None else None
    try:
        event = LiveActionEvent(
            kind=kind,  # type: ignore[arg-type]
            session_id=session_id,
            outcome=outcome,  # type: ignore[arg-type]
            server=broker,
            remote_tool=remote_tool,
            intent_normalized=_describe_intent(intent),
            mandate_snapshot_ref=consent.consent_token_sha256 if consent else None,
            consent_record_ref=consent.account_ref if consent else None,
            broker_request=broker_request,
            broker_response=broker_response,
            gate_decision=gate_decision,
            error=error,
        )
        try:
            return write_live_action(event, event_callback=None, trace_writer=None, require_durable=require_durable)
        except TypeError:
            return None if require_durable else write_live_action(event)
    except Exception as exc:  # auditing must never block a decision
        logger.warning("live-action audit write failed (%s): %s", kind, exc)
        return None


def _is_expired(mandate: Mandate) -> bool:
    """Refuse mandates outside their authorization window."""
    return not consent_current(mandate.consent, datetime.now(timezone.utc))


def _error_message(result: object) -> str:
    if isinstance(result, dict):
        for key in ("error", "message", "detail"):
            value = result.get(key)
            if isinstance(value, str) and value:
                return value
    return "broker order returned an error"


def _describe_intent(intent: OrderIntent | None) -> str | None:
    if intent is None:
        return None
    size = (
        f"${intent.notional_usd:g}"
        if intent.notional_usd is not None
        else f"{intent.quantity:g} units"
        if intent.quantity is not None
        else "?"
    )
    return f"{intent.side} {size} {intent.symbol} ({intent.instrument_type.value})"
