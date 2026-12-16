"""eToro trading write operations (open, close, cancel, edit)."""

from __future__ import annotations

import math
import uuid
from typing import Any

from src.trading.order_terms import order_terms_error, write_profile_error
from src.trading.crypto_reads import valid_price
from src.trading.connectors.etoro.client import (
    EtoroAPIError,
    EtoroConfig,
    execution_root,
    execution_v1_root,
    make_client,
    positions_root,
)
from src.trading.connectors.etoro.instruments import resolve_instrument_id, _looks_like_ticker


def _base(cfg: EtoroConfig) -> dict[str, Any]:
    return {
        "profile": cfg.profile,
        "environment": cfg.environment,
        "paper_guard": "path_separated_key_bound",
    }


def _order_error(cfg: EtoroConfig, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": "error", "error": message, **_base(cfg), **extra}


def place_order(
    config: EtoroConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal
    clean_side = str(side or "").strip().lower()
    if clean_side not in ("buy", "sell"):
        return _order_error(cfg, "side must be 'buy' or 'sell'", symbol=symbol)

    has_qty = quantity is not None
    has_notional = notional is not None
    if has_qty == has_notional:
        return _order_error(cfg, "exactly one of quantity or notional is required", symbol=symbol, side=clean_side)

    clean_type = str(order_type or "market").strip().lower()
    if clean_type not in ("market", "limit"):
        return _order_error(cfg, "order_type must be 'market' or 'limit'", symbol=symbol, side=clean_side)
    error = order_terms_error("etoro", cfg.environment, order_type, limit_price, time_in_force)
    if error:
        return _order_error(cfg, error, symbol=symbol, side=clean_side)

    if not valid_price(quantity if has_qty else notional):
        return _order_error(cfg, "Provide a positive finite size")

    try:
        instrument_ref = _order_instrument_ref(symbol, cfg)
    except EtoroAPIError as exc:
        return _order_error(cfg, str(exc), symbol=symbol, side=clean_side)

    body: dict[str, Any] = {
        "action": "open",
        "transaction": clean_side,
        **instrument_ref,
        "orderType": "mkt" if clean_type == "market" else "limitIOC",
        "orderCurrency": "usd",
        "leverage": 1,
        "stopLossType": "fixed",
    }
    if has_notional:
        body["amount"] = float(notional)
    else:
        body["units"] = float(quantity)
    if clean_type == "limit" and limit_price is not None:
        body["limitRate"] = float(limit_price)

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{execution_root(cfg)}/orders"
    try:
        payload = make_client(cfg).request("POST", path, json_body=body, request_id=req_id)
    except EtoroAPIError as exc:
        return _order_error(cfg, str(exc), symbol=symbol, side=clean_side, request_id=req_id)

    receipt = payload if isinstance(payload, dict) else {}
    order_id = receipt.get("orderId", receipt.get("orderID"))
    if (type(order_id) is not int or not 0 < order_id < 2**63
            or receipt.get("orderID", order_id) != order_id
            or receipt.get("referenceId", req_id) != req_id
            or receipt.get("error") or receipt.get("errorCode")):
        return _order_error(
            cfg, "Order outcome unknown. Check the request ID in eToro before retrying.",
            error_code="order_outcome_unknown", request_id=req_id, symbol=symbol,
        )
    instrument_id = instrument_ref.get("instrumentId")
    return {
        "status": "ok",
        **_base(cfg),
        "symbol": symbol,
        "instrument_id": instrument_id,
        "side": clean_side,
        "order_type": clean_type,
        "time_in_force": "ioc" if clean_type == "limit" else None,
        "order_id": str(order_id),
        "execution_confirmed": False,
        "request_id": req_id,
        "raw": payload,
    }


def cancel_order(
    config: EtoroConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal
    clean_id = str(order_id or "").strip()
    if _positive_id(clean_id) is None:
        return _order_error(cfg, "Provide a positive eToro order id", symbol=symbol)

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{execution_root(cfg)}/orders/{clean_id}"
    try:
        payload = make_client(cfg).request("DELETE", path, request_id=req_id)
    except EtoroAPIError:
        payload = None
    if not _cancel_ack(payload, clean_id, req_id):
        return _order_error(cfg, "Check the eToro order and fills before retrying.", order_id=clean_id,
                            symbol=symbol, request_id=req_id, cancel_state="unknown",
                            cancellation_confirmed=False, retryable=False)

    return {
        "status": "ok",
        "cancel_state": "requested",
        "cancellation_confirmed": False,
        **_base(cfg),
        "order_id": clean_id,
        "symbol": symbol,
        "request_id": req_id,
    }


def _cancel_ack(payload, order_id, request_id):
    """An empty DELETE acknowledgement can only establish a request."""
    if not isinstance(payload, dict):
        return False
    for row in (payload, payload.get("data", {})):
        if (not isinstance(row, dict) or row.get("success", True) is not True
                or row.get("isSuccess", True) is not True
                or str(row.get("status", "")).strip().lower() in {"failed", "error", "rejected", "denied"}
                or any(row.get(k) for k in ("error", "errors", "errorCode", "errorMessage"))
                or any(row[k] != request_id for k in ("requestId", "requestID", "referenceId", "referenceID") if k in row)
                or any(_positive_id(row[k]) != int(order_id) for k in ("orderID", "orderId", "order_id", "id") if k in row)):
            return False
    return True


def _positive_id(value):
    if type(value) not in (int, str):
        return None
    if type(value) is int:
        return value if 0 < value < 2**63 else None
    token = value.strip()
    if not (1 <= len(token) <= 19 and token.isascii() and token.isdecimal() and token[0] != "0"):
        return None
    number = int(token)
    return number if number < 2**63 else None


def close_position(
    config: EtoroConfig | None = None,
    *,
    position_id: int | str,
    instrument_id: int | None = None,
    units_to_close: float | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal
    position = _positive_id(position_id)
    if position is None:
        return _order_error(cfg, "Provide a positive eToro position_id")
    pos_id = str(position)
    clean_instrument_id = _positive_id(instrument_id)
    if clean_instrument_id is None:
        return _order_error(cfg, "instrument_id is required and must be a positive integer", position_id=pos_id)

    body: dict[str, Any] = {"InstrumentId": clean_instrument_id}
    if isinstance(units_to_close, bool):
        return _order_error(cfg, "units_to_close must be a finite positive number", position_id=pos_id)
    if units_to_close is not None:
        try:
            clean_units = float(units_to_close)
        except (TypeError, ValueError, OverflowError):
            return _order_error(cfg, "units_to_close must be a finite positive number", position_id=pos_id)
        if not math.isfinite(clean_units) or clean_units <= 0:
            return _order_error(cfg, "units_to_close must be a finite positive number", position_id=pos_id)
        body["UnitsToDeduct"] = clean_units

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{execution_v1_root(cfg)}/market-close-orders/positions/{pos_id}"
    try:
        payload = make_client(cfg).request("POST", path, json_body=body, request_id=req_id)
    except EtoroAPIError:
        payload = None
    order_id = _close_receipt(payload, position, clean_instrument_id, req_id)
    if order_id is None:
        return _order_error(cfg, "Close unconfirmed. Check the eToro position and orders before retrying.",
                            request_id=req_id, position_id=pos_id, outcome="unknown",
                            error_code="order_outcome_unknown", execution_confirmed=False, retryable=False)

    return {
        "status": "ok",
        **_base(cfg),
        "position_id": pos_id,
        "units_to_close": units_to_close,
        "request_id": req_id,
        "order_id": str(order_id),
        "execution_confirmed": False,
    }


def cancel_close_order(
    config: EtoroConfig | None = None,
    order_id: str = "",
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile, paper_only=True):
        return refusal
    clean_id = str(order_id or "").strip()
    if not clean_id:
        return _order_error(cfg, "order_id is required")

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{execution_v1_root(cfg)}/market-close-orders/{clean_id}"
    try:
        payload = make_client(cfg).request("DELETE", path, request_id=req_id)
    except EtoroAPIError as exc:
        return _order_error(cfg, str(exc), order_id=clean_id, request_id=req_id)

    return {"status": "ok", **_base(cfg), "order_id": clean_id, "request_id": req_id, "raw": payload}


def edit_position_stops(
    config: EtoroConfig | None = None,
    *,
    position_id: int | str,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    trailing_stop_loss: bool | None = None,
    clear_stop_loss: bool = False,
    clear_take_profit: bool = False,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile, paper_only=True):
        return refusal
    pos_id = str(position_id).strip()
    if not pos_id:
        return _order_error(cfg, "position_id is required")
    if (
        stop_loss is None
        and take_profit is None
        and trailing_stop_loss is None
        and not clear_stop_loss
        and not clear_take_profit
    ):
        return _order_error(
            cfg,
            "at least one stop-loss/take-profit update is required",
        )
    if stop_loss is not None and clear_stop_loss:
        return _order_error(cfg, "stop_loss and clear_stop_loss are mutually exclusive")
    if take_profit is not None and clear_take_profit:
        return _order_error(cfg, "take_profit and clear_take_profit are mutually exclusive")

    body: dict[str, Any] = {}
    if stop_loss is not None:
        try:
            value = float(stop_loss)
        except (TypeError, ValueError, OverflowError):
            return _order_error(cfg, "stop_loss must be a finite positive rate")
        if not math.isfinite(value) or value <= 0:
            return _order_error(cfg, "stop_loss must be a finite positive rate")
        body["stopLossRate"] = value
    if take_profit is not None:
        try:
            value = float(take_profit)
        except (TypeError, ValueError, OverflowError):
            return _order_error(cfg, "take_profit must be a finite positive rate")
        if not math.isfinite(value) or value <= 0:
            return _order_error(cfg, "take_profit must be a finite positive rate")
        body["takeProfitRate"] = value
    if trailing_stop_loss is not None:
        body["stopLossType"] = "trailing" if trailing_stop_loss else "fixed"
    if clear_stop_loss:
        body["clearStopLoss"] = True
    if clear_take_profit:
        body["clearTakeProfit"] = True

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{positions_root(cfg)}/positions/{pos_id}"
    try:
        payload = make_client(cfg).request("PATCH", path, json_body=body, request_id=req_id)
    except EtoroAPIError as exc:
        return _order_error(cfg, str(exc), position_id=pos_id, request_id=req_id)

    return {"status": "ok", **_base(cfg), "position_id": pos_id, "request_id": req_id, "raw": payload}


def _order_instrument_ref(symbol: str, cfg: EtoroConfig) -> dict[str, Any]:
    """Build exactly one of ``symbol`` or ``instrumentId`` for open-order bodies."""
    token = str(symbol or "").strip()
    if not token:
        raise EtoroAPIError("symbol is required")
    if _looks_like_ticker(token):
        return {"symbol": token}
    instrument_id = resolve_instrument_id(token, cfg)
    return {"instrumentId": instrument_id}


def _close_receipt(payload, position, instrument, request_id):
    """Accept a single explicit order ID with no contradictory identity echoes."""
    if not isinstance(payload, dict):
        return None
    ids = set()
    rows = [payload]
    if "data" in payload:
        rows.append(payload["data"])
    for item in tuple(rows):
        if isinstance(item, dict) and "orderForClose" in item:
            rows.append(item["orderForClose"])
    for row in rows:
        if (not isinstance(row, dict) or row.get("success", True) is not True
                or str(row.get("status", "")).lower() in {"error", "failed", "rejected"}
                or any(row.get(key) for key in ("error", "errors", "errorCode", "errorMessage"))
                or row.get("referenceId", request_id) != request_id):
            return None
        for expected, keys in ((position, ("positionID", "positionId")), (instrument, ("instrumentID", "instrumentId"))):
            if any(_positive_id(row[k]) != expected for k in keys if k in row):
                return None
        ids.update(_positive_id(row[k]) for k in ("orderID", "orderId", "order_id") if k in row)
    return ids.pop() if len(ids) == 1 else None
