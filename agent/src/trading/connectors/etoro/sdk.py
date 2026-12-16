"""Read adapters and generic broker_sdk entry points for eToro."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from typing import Any

from src.trading.types import AccountIdentityConflict
from src.trading.connectors.etoro.client import (
    BASE_URL,
    EtoroAPIError,
    EtoroConfig,
    EtoroConfigError,
    MARKET_DATA_RATES_PATH,
    PAPER_GUARD,
    aggregate_portfolio_path,
    build_config,
    credential_source,
    info_root,
    load_config,
    make_client,
    public_config,
    save_config,
    trade_history_root,
    _missing_credential_code,
    _missing_fields,
)
from src.trading.connectors.etoro.copy_trading import (
    copy_close,
    copy_poll,
    copy_precheck,
    copy_start_or_adjust,
)
from src.trading.connectors.etoro.instruments import (
    get_instrument_metadata,
    get_instrument_types,
    list_instruments_by_type,
    resolve_instrument_id,
    search_instruments,
)
from src.trading.connectors.etoro.trading import (
    cancel_close_order,
    cancel_order as cancel_open_order,
    close_position,
    edit_position_stops,
    place_order as place_open_order,
)

__all__ = [
    "build_config",
    "load_config",
    "save_config",
    "check_status",
    "get_user_profile",
    "get_account_snapshot",
    "get_positions",
    "get_open_orders",
    "get_quote",
    "get_historical_bars",
    "place_order",
    "cancel_order",
    "close_position",
    "cancel_close_order",
    "edit_position_stops",
    "copy_precheck",
    "copy_start_or_adjust",
    "copy_poll",
    "copy_close",
    "search_instruments",
    "list_instruments_by_type",
    "get_instrument_types",
    "get_instrument_metadata",
    "EtoroConfig",
    "EtoroConfigError",
    "EtoroAPIError",
]


def _client(cfg: EtoroConfig):
    return make_client(cfg)


def _base_payload(cfg: EtoroConfig) -> dict[str, Any]:
    return {
        "profile": cfg.profile,
        "environment": cfg.environment,
        "paper_guard": PAPER_GUARD,
    }


def _checked_identity(me, cfg):
    """Require the selected environment's identity and portfolio scope before reading."""
    _check_envelope(me)
    scope = "demo" if cfg.environment == "paper" else "real"
    accepted = {f"etoro-public:{prefix}{scope}:{access}"
                for prefix in ("", "trade.") for access in ("read", "write")}
    scopes = me.get("scopes")
    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes) or accepted.isdisjoint(scopes):
        raise EtoroAPIError("Check the eToro key environment and portfolio permissions.")
    cid = me.get(scope + "Cid", me.get(scope + "CID"))
    other = "real" if scope == "demo" else "demo"
    if (type(cid) is not int or cid <= 0
            or any(type(me[k]) is not int or me[k] != cid for k in (scope + "Cid", scope + "CID") if k in me)
            or any(me.get(other + suffix) == cid for suffix in ("Cid", "CID"))):
        raise EtoroAPIError("Check the selected eToro account identity.")
    return cid


def _account_scope(cfg, cid):
    return sha256(f"etoro:{cfg.environment}:{cid}".encode()).hexdigest()


def _check_envelope(payload):
    if isinstance(payload, dict) and (
        payload.get("success", True) is not True or payload.get("status") in ("error", "failed")
        or any(payload.get(field) for field in ("error", "errors", "errorMessage", "errorCode"))
    ):
        raise EtoroAPIError("The broker reported a failed read. Check eToro permissions and retry.")


def _check_rows(rows, cid):
    for row in rows:
        if not isinstance(row, dict):
            raise EtoroAPIError("Invalid eToro account record. Check portfolio access.")
        for key in ("CID", "cid", "cId"):
            if key not in row:
                continue
            if type(row[key]) is not int or row[key] <= 0:
                raise EtoroAPIError("Invalid eToro account identity. Check portfolio access.")
            if row[key] != cid:
                raise AccountIdentityConflict("Inconsistent eToro account. Check the selected environment and key.")


def _check_book(payload, book, cid):
    """Check all direct records before discarding identifiers or filtering rows."""
    _check_envelope(payload)
    _check_envelope(book)
    _check_rows([book, payload] if isinstance(payload, dict) else [book], cid)
    for key in ("positions", "mirrors", *_ORDER_KEYS):
        items = book.get(key, [])
        if not isinstance(items, list):
            raise EtoroAPIError("Invalid eToro account records. Check portfolio access.")
        _check_rows(items, cid)


def check_status(config: EtoroConfig | None = None) -> dict[str, Any]:
    """Check read-only readiness with stable, redaction-safe diagnostics."""
    cfg = config or load_config()
    configured = not _missing_fields(cfg)
    report: dict[str, Any] = {
        "status": "ok",
        "configured": configured,
        "credential_source": credential_source(),
        "connection_state": "connected",
        "error_code": None,
        "error": None,
        "config": public_config(cfg),
        "sdk": {"package": "requests", "installed": True},
        "paper_guard": PAPER_GUARD,
        "base_url": BASE_URL,
    }
    if not configured:
        code = _missing_credential_code(cfg)
        fields = ", ".join(_missing_fields(cfg))
        message = (
            f"eToro credentials are partial; missing fields: {fields}."
            if code == "credentials_partial"
            else f"eToro connector not configured: missing {fields}."
        )
        return _status_error(report, code, message)
    try:
        me = get_user_profile(cfg)
        cid = _checked_identity(me, cfg)
        portfolio = _account_snapshot(cfg, cid)
    except (EtoroConfigError, EtoroAPIError) as exc:
        code = _connection_error_code(exc)
        return _status_error(report, code, _connection_error_message(code))
    except Exception:  # noqa: BLE001
        return _status_error(report, "broker_error", _connection_error_message("broker_error"))
    report["account"] = {
        "profile": cfg.profile,
        "portfolio_status": portfolio.get("status"),
        "scopes": me.get("scopes"),
        "real_cid": me.get("realCid") or me.get("realCID"),
        "demo_cid": me.get("demoCid") or me.get("demoCID"),
    }
    account = portfolio.get("account") if isinstance(portfolio.get("account"), dict) else {}
    pnl = account.get("pnl") if isinstance(account.get("pnl"), dict) else {}
    if pnl.get("account_current_pnl") is not None:
        report["account"]["account_current_pnl"] = pnl.get("account_current_pnl")
    report["last_checked_at"] = datetime.now(timezone.utc).isoformat()
    return report


def _status_error(report: dict[str, Any], code: str, message: str) -> dict[str, Any]:
    if code in ("credentials_missing", "credentials_partial"):
        report["configured"] = False
    report.update(
        status="error",
        connection_state=(
            "not_configured" if code in ("credentials_missing", "credentials_partial") else "error"
        ),
        error_code=code,
        error=message,
    )
    return report


def _connection_error_code(exc: Exception) -> str:
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "network_unreachable"
    if isinstance(exc, EtoroAPIError):
        text = str(exc).lower()
        if any(token in text for token in ("401", "403", "auth", "unauthorized", "forbidden")):
            return "authentication_failed"
        if "network error" in text:
            return "network_unreachable"
    return "broker_error"


def _connection_error_message(code: str) -> str:
    if code == "authentication_failed":
        return "eToro authentication failed."
    if code == "network_unreachable":
        return "eToro Public API is unreachable."
    return "Check the eToro key environment, permissions and account, then retry."


def get_user_profile(config: EtoroConfig | None = None) -> dict[str, Any]:
    """Return authenticated user profile and granted API scopes (`GET /api/v1/me`)."""
    cfg = config or load_config()
    payload = _client(cfg).request("GET", "/api/v1/me", allow_retry=True)
    if isinstance(payload, dict):
        return payload
    return {"raw": payload}


def get_account_snapshot(config: EtoroConfig | None = None) -> dict[str, Any]:
    """Read a portfolio for the authenticated environment.

    Args:
        config: Account settings or the saved connector configuration.

    Returns:
        Validated snapshot or a safe read error.

    Raises:
        AccountIdentityConflict: Reported account IDs disagree.
    """
    cfg = config or load_config()
    try:
        return _account_snapshot(cfg, _checked_identity(get_user_profile(cfg), cfg))
    except EtoroAPIError:
        return {"status": "error", **_base_payload(cfg), "error": "Check eToro account access and key environment."}


def _account_snapshot(cfg, cid):
    client = _client(cfg)
    portfolio = client.request("GET", f"{info_root(cfg)}/portfolio", allow_retry=True)
    book = portfolio.get("clientPortfolio") if isinstance(portfolio, dict) else None
    credit = book.get("credit") if isinstance(book, dict) else None
    if (not isinstance(book, dict) or not book
            or ("credit" in book and (type(credit) not in (int, float) or not isfinite(credit)))
            or ("credit" not in book and not isinstance(book.get("positions"), list))):
        raise EtoroAPIError("Missing eToro account data. Check portfolio access.")
    _check_book(portfolio, book, cid)
    account: dict[str, Any] = {"portfolio": portfolio}
    try:
        aggregated = client.request("GET", aggregate_portfolio_path(cfg), allow_retry=True)
    except EtoroAPIError:
        account["pnl_error"] = "Check eToro aggregate portfolio access."
    else:
        _check_envelope(aggregated)
        _check_rows([aggregated], cid)
        account["aggregated_portfolio"] = aggregated
        account["pnl"] = _pnl_from_aggregate_portfolio(aggregated)
    return {
        "status": "ok",
        **_base_payload(cfg),
        "account_scope": _account_scope(cfg, cid),
        "account": account,
    }


def get_positions(config: EtoroConfig | None = None) -> dict[str, Any]:
    cfg = config or load_config()
    try:
        cid = _checked_identity(get_user_profile(cfg), cfg)
        payload = _client(cfg).request("GET", f"{info_root(cfg)}/portfolio", allow_retry=True)
        _check_book(payload, _direct_book(payload), cid)
        positions = _extract_positions(payload)
    except EtoroAPIError:
        return {"status": "error", **_base_payload(cfg), "error": "Check eToro positions and key environment."}
    _enrich_positions_with_metadata(cfg, positions)
    return {"status": "ok", **_base_payload(cfg), "positions": positions,
            "account_scope": _account_scope(cfg, cid),
            "mirrors_empty": _direct_book(payload).get("mirrors") == [],
            "book_clear": empty_direct_book(payload)}


def _closed_trades(payload: Any, minimum: str) -> list[dict]:
    """Keep the broker's closed positions separate from execution-level fills."""
    error = "Invalid eToro closed trades. Check the history response and retry."
    if not isinstance(payload, list):
        raise EtoroAPIError(error)
    rows = []
    seen = set()
    for trade in payload:
        if (not isinstance(trade, dict)
                or any(type(trade.get(k)) is not int or trade[k] <= 0 for k in ("positionId", "instrumentId"))
                or type(trade.get("isBuy")) is not bool):
            raise EtoroAPIError(error)
        stamp = trade.get("closeTimestamp")
        try:
            closed = datetime.fromisoformat(stamp)
        except (ValueError, TypeError):
            raise EtoroAPIError(error) from None
        if (closed.tzinfo is None or closed > datetime.now(timezone.utc)
                or closed.astimezone(timezone.utc).date().isoformat() < minimum):
            raise EtoroAPIError(error)
        key = (trade["positionId"], trade.get("orderId"), closed)
        if "orderId" in trade and type(trade["orderId"]) is not int:
            raise EtoroAPIError(error)
        if key in seen:
            raise EtoroAPIError(error)
        seen.add(key)
        row = {k: trade[k] for k in ("positionId", "instrumentId", "isBuy", "closeTimestamp", "orderId") if k in trade}
        for name in ("units", "closeRate", "netProfit", "fees", "openRate", "investment", "leverage"):
            if name not in trade and name not in ("units", "closeRate"):
                continue
            value = trade.get(name)
            if (type(value) not in (float, int) or not isfinite(value)
                    or (name in ("units", "closeRate") and value <= 0)):
                raise EtoroAPIError(error)
            row[name] = value
        rows.append(row)
    return rows


def get_open_orders(config: EtoroConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Read direct orders and optionally one broker page of closed trades.

    Args:
        config: Account configuration for both reads.
        include_executions: Include the closed-trade preview from the last seven UTC dates.

    Returns:
        Open orders and optional history, or an error if either requested read fails.
    """
    cfg = config or load_config()
    client = _client(cfg)
    try:
        cid = _checked_identity(get_user_profile(cfg), cfg)
        payload = client.request("GET", f"{info_root(cfg)}/portfolio", allow_retry=True)
        book = _direct_book(payload)
        _check_book(payload, book, cid)
        for section in (payload, book):
            if isinstance(section, dict):
                _check_order_scope(section, cfg)
        orders = _extract_portfolio_orders(payload, cfg)
    except (EtoroAPIError, OverflowError):
        return {"status": "error", **_base_payload(cfg), "error": "Check eToro direct portfolio access and retry."}
    # Keep the original SDK key for callers predating the shared connector contract.
    result = {"status": "ok", **_base_payload(cfg), "orders": orders, "open_orders": orders,
              "account_scope": _account_scope(cfg, cid)}
    if include_executions:
        minimum = (datetime.now(timezone.utc).date() - timedelta(days=6)).isoformat()
        try:
            history = client.request("GET", f"{trade_history_root(cfg)}/history",
                                     params={"minDate": minimum, "pageSize": 20}, allow_retry=True)
            if isinstance(history, list):
                _check_rows(history, cid)
            result.update(history=_closed_trades(history, minimum), history_min_date=minimum,
                          history_page_only=True, execution_scope="etoro_closed_trades")
        except (EtoroAPIError, OverflowError):
            return {"status": "error", **_base_payload(cfg),
                    "error": "Cannot verify eToro closed trades. Check history access or request open orders alone."}
    return result


def get_quote(symbol: str, *, config: EtoroConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a quote via the flat market-data rates route (all profiles)."""
    cfg = config or load_config()
    instrument_id = resolve_instrument_id(symbol, cfg)
    payload = _client(cfg).request(
        "GET",
        MARKET_DATA_RATES_PATH,
        params={"instrumentIds": instrument_id},
        allow_retry=True,
    )
    quote = _first_rate(payload, instrument_id)
    return {
        "status": "ok",
        **_base_payload(cfg),
        "symbol": symbol,
        "instrument_id": instrument_id,
        "quote": quote,
    }


def get_historical_bars(
    symbol: str,
    *,
    config: EtoroConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    interval = _map_interval(period)
    cfg = config or load_config()
    instrument_id = resolve_instrument_id(symbol, cfg)
    count = max(1, min(int(limit), 1000))
    path = f"/api/v1/market-data/instruments/{instrument_id}/history/candles/desc/{interval}/{count}"
    payload = _client(cfg).request("GET", path, allow_retry=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("candles"), list):
        raise EtoroAPIError("Missing eToro candle list. Check the history response.")
    if "interval" in payload and payload["interval"] != interval:
        raise EtoroAPIError("Unexpected eToro candle interval. Request history again.")
    bars = _normalize_candles(payload, instrument_id=instrument_id)
    return {
        "status": "ok",
        **_base_payload(cfg),
        "symbol": symbol,
        "instrument_id": instrument_id,
        "period": period,
        "bars": bars,
    }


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
    return place_open_order(
        config,
        symbol=symbol,
        side=side,
        quantity=quantity,
        notional=notional,
        order_type=order_type,
        limit_price=limit_price,
        time_in_force=time_in_force,
        request_id=request_id,
    )


def cancel_order(
    config: EtoroConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return cancel_open_order(config, order_id, symbol=symbol, request_id=request_id)


def _map_interval(period: str) -> str:
    token = str(period).strip()
    mapping = {
        "1m": "OneMinute",
        "5m": "FiveMinutes",
        "10m": "TenMinutes",
        "15m": "FifteenMinutes",
        "30m": "ThirtyMinutes",
        "1h": "OneHour",
        "4h": "FourHours",
        "1d": "OneDay",
        "1w": "OneWeek",
    }
    if token in {"1H", "4H", "1D", "1W"}:
        token = token.lower()
    if token in mapping:
        return mapping[token]
    raise EtoroAPIError(f"unsupported period {period!r}. Choose from {', '.join(mapping)}")


def _direct_book(payload: Any) -> dict:
    """Recognize one explicit book. Copy portfolios require separate reconciliation."""
    if isinstance(payload, list):
        return {"positions": payload}
    if not isinstance(payload, dict):
        raise EtoroAPIError("Missing eToro portfolio. Refresh the account.")
    wrappers = [k for k in ("clientPortfolio", "portfolio", "data") if k in payload]
    if len(wrappers) > 1 or (wrappers and any(k in payload for k in ("positions", "mirrors", *_ORDER_KEYS))):
        raise EtoroAPIError("Ambiguous eToro portfolio. Check the account response.")
    book = payload[wrappers[0]] if wrappers else payload
    if isinstance(book, list):
        book = {"positions": book}
    if not isinstance(book, dict) or book.get("mirrors", []) != []:
        raise EtoroAPIError("Cannot verify a direct eToro book. Check copy allocations separately.")
    return book


def _extract_positions(payload: Any) -> list[dict[str, Any]]:
    rows = _direct_book(payload).get("positions")
    if not isinstance(rows, list) or any(not isinstance(item, dict) or not item for item in rows):
        raise EtoroAPIError("Missing or invalid eToro positions. Refresh the account.")
    positions = [_position_row(item) for item in rows]
    if any(not row["position_id"] or not (row["symbol"] or row["instrument_id"]) for row in positions):
        raise EtoroAPIError("Missing eToro position identity. Refresh the account.")
    return positions


def _position_row(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "position_id": item.get("positionID") or item.get("positionId") or item.get("id"),
        "instrument_id": item.get("instrumentID") or item.get("instrumentId"),
        "symbol": item.get("instrumentDisplayName") or item.get("symbol") or item.get("instrumentName"),
        "units": item.get("units", item.get("amountInUnits")),
        "open_rate": item.get("openRate") or item.get("openPrice"),
        "pnl": item.get("profit", item.get("pnl")),
        "is_buy": item.get("isBuy"),
        "raw": item,
    }


def _pnl_from_aggregate_portfolio(payload: Any) -> dict[str, Any]:
    """Normalize account-level PnL from ``GET …/aggregate-portfolio``."""
    if not isinstance(payload, dict):
        return {"source": "aggregate-portfolio", "raw": payload}
    totals = payload.get("accountTotals")
    if not isinstance(totals, dict):
        return {"source": "aggregate-portfolio", "raw": payload}
    return {
        "source": "aggregate-portfolio",
        "account_current_pnl": totals.get("accountCurrentPnl"),
        "account_total_value": totals.get("accountTotalValue"),
        "account_balance": totals.get("accountBalance"),
        "account_available_cash": totals.get("accountAvailableCash"),
        "account_frozen_cash": totals.get("accountFrozenCash"),
        "account_total_used_margin": totals.get("accountTotalUsedMargin"),
        "account_currency": payload.get("accountCurrency"),
        "timestamp": payload.get("timestamp"),
        "account_totals": totals,
    }


_DIRECT_ORDER_KEYS = ("orders", "ordersForOpen", "ordersForClose", "ordersForCloseMultiple",
                      "entryOrders", "exitOrders", "stockOrders")
_OPTIONAL_ORDER_KEYS = ("pendingOrders", "delayedOrderForOpen", "delayedOrderForClose")
_ORDER_KEYS = _DIRECT_ORDER_KEYS + _OPTIONAL_ORDER_KEYS


def empty_direct_book(payload: Any) -> bool:
    """Check the entire direct book before allowing new live exposure.

    Args:
        payload: Raw portfolio breakdown from a single broker read.

    Returns:
        True only for an explicit empty client portfolio with no commitments.
    """
    if not isinstance(payload, dict) or "clientPortfolio" not in payload:
        return False
    try:
        book = _direct_book(payload)
    except EtoroAPIError:
        return False
    return (all(book.get(key) == [] for key in ("positions", "mirrors", *_DIRECT_ORDER_KEYS))
            and all(book.get(key, []) == [] for key in _OPTIONAL_ORDER_KEYS))


def _check_order_scope(row, cfg):
    """Check coverage and environment before stripping broker-specific fields."""
    if (row.get("complete", True) is not True
            or any(row.get(k) for k in ("partial", "truncated", "hasMore", "has_more", "next_cursor", "nextCursor"))
            or row.get("environment", cfg.environment) != cfg.environment
            or any(row[k] is not (cfg.environment == "paper")
                   for k in ("isDemo", "is_demo", "is_paper", "is_testnet") if k in row)):
        raise EtoroAPIError("Incomplete or mismatched eToro orders. Refresh the account.")


def _extract_portfolio_orders(payload: Any, cfg: EtoroConfig) -> list[dict[str, Any]]:
    book = _direct_book(payload)
    if not any(key in book for key in _ORDER_KEYS):
        raise EtoroAPIError("Missing eToro order lists. Refresh open orders.")
    seen_ids = set()
    rows: list[dict[str, Any]] = []
    for key in _ORDER_KEYS:
        items = book.get(key, [])
        if not isinstance(items, list):
            raise EtoroAPIError("Invalid eToro order list. Refresh open orders.")
        for item in items:
            if not isinstance(item, dict):
                raise EtoroAPIError("Invalid eToro order row. Refresh open orders.")
            order_id = item.get("orderID", item.get("orderId", item.get("id")))
            if type(order_id) not in (int, str) or not str(order_id).isascii() or not str(order_id).isdecimal() or str(order_id).startswith("0"):
                raise EtoroAPIError("Missing eToro order identity. Refresh open orders.")
            if str(order_id) in seen_ids or any(
                str(item[k]) != str(order_id) for k in ("orderID", "orderId", "id") if k in item
            ):
                raise EtoroAPIError("Ambiguous eToro order records. Refresh open orders.")
            seen_ids.add(str(order_id))
            _check_envelope(item)
            _check_order_scope(item, cfg)
            if str(item.get("status", "")).strip().lower() in {
                "filled", "closed", "cancelled", "canceled", "expired", "rejected", "failed", "error",
            }:
                raise EtoroAPIError("Unexpected terminal eToro order. Refresh open orders.")
            instrument = item.get("instrumentID", item.get("instrumentId"))
            if "instrumentId" in item and (type(item["instrumentId"]) is not int or item["instrumentId"] != instrument):
                raise EtoroAPIError("Invalid eToro instrument. Refresh open orders.")
            status = item.get("statusID", item.get("status"))
            if ((instrument is not None and (type(instrument) is not int or instrument <= 0))
                    or (status is not None and type(status) not in (str, int))):
                raise EtoroAPIError("Invalid eToro order fields. Refresh open orders.")
            row = {"order_id": order_id, "instrument_id": instrument, "status": status, "order_kind": key}
            if "isBuy" in item:
                if type(item["isBuy"]) is not bool:
                    raise EtoroAPIError("Invalid eToro order direction. Refresh open orders.")
                row["direction"] = "long" if item["isBuy"] else "short"
            for field in ("units", "rate", "amount", "leverage"):
                if field in item:
                    if type(item[field]) not in (int, float) or not isfinite(item[field]):
                        raise EtoroAPIError("Invalid eToro order amount. Refresh open orders.")
                    row[field] = item[field]
            rows.append(row)
    return rows


def _enrich_positions_with_metadata(cfg: EtoroConfig, positions: list[dict[str, Any]]) -> None:
    missing_ids: list[int] = []
    for row in positions:
        if row.get("symbol"):
            continue
        instrument_id = row.get("instrument_id")
        if instrument_id is None:
            continue
        try:
            missing_ids.append(int(instrument_id))
        except (TypeError, ValueError):
            continue
    if not missing_ids:
        return
    unique = list(dict.fromkeys(missing_ids))
    labels = {}
    for offset in range(0, len(unique), 50):
        batch = unique[offset:offset + 50]
        try:
            metadata = get_instrument_metadata(batch, cfg)
        except EtoroAPIError:
            continue
        for item in metadata.get("instruments") or []:
            instrument = item.get("instrument_id")
            if instrument in batch:
                label = item.get("symbol") or item.get("display_name")
                labels[instrument] = label if labels.get(instrument, label) == label else None
    for row in positions:
        instrument_id = row.get("instrument_id")
        if row.get("symbol") or instrument_id is None:
            continue
        try:
            label = labels.get(int(instrument_id))
        except (TypeError, ValueError):
            label = None
        if label:
            row["symbol"] = label


def _first_rate(payload: Any, instrument_id: int) -> dict[str, Any]:
    """Resolve one requested instrument without falling back to an unrelated rate."""
    if isinstance(payload, dict):
        containers = [payload[key] for key in ("items", "data", "rates") if key in payload]
        if len(containers) > 1:
            raise EtoroAPIError("Ambiguous eToro rate lists. Refresh the instrument.")
        items = containers[0] if containers else [payload]
    else:
        items = payload
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise EtoroAPIError("Expected a single eToro rate. Check the instrument.")
    item = items[0]
    ids = [item[key] for key in ("instrumentId", "instrumentID") if key in item]
    if not ids or any(type(value) is not int or value != instrument_id for value in ids):
        raise EtoroAPIError("Unexpected eToro rate instrument. Check the requested symbol.")
    quote = {}
    for field, aliases in (("bid", ("bid", "bidRate")), ("ask", ("ask", "askRate")),
                           ("last", ("lastExecution", "last", "rate"))):
        value = next((item[k] for k in aliases if item.get(k) is not None), None)
        if value is not None and (type(value) not in (int, float) or not isfinite(value) or value < 0):
            raise EtoroAPIError("Invalid eToro price. Refresh the quote.")
        quote[field] = value
    if not any(quote.values()):
        raise EtoroAPIError("No usable eToro price. Refresh the quote.")
    return quote


def _normalize_candles(payload: dict, *, instrument_id: int | None = None) -> list[dict[str, Any]]:
    def check_identity(row, expected, *, required=False):
        if not isinstance(row, dict):
            raise EtoroAPIError("Invalid eToro candle record")
        ids = [row[key] for key in ("instrumentId", "instrumentID") if key in row]
        if required and not ids:
            raise EtoroAPIError("Missing eToro candle instrument")
        if any(type(value) is not int or value != expected for value in ids):
            raise EtoroAPIError("Unexpected eToro candle instrument")

    rows = []
    seen = set()
    for bucket in payload["candles"]:
        expected = instrument_id
        if expected is None and isinstance(bucket, dict):
            expected = bucket.get("instrumentId")
        check_identity(bucket, expected, required=True)
        if not isinstance(bucket.get("candles"), list):
            raise EtoroAPIError("Missing eToro instrument candles")
        for candle in bucket["candles"]:
            check_identity(candle, expected)
            stamp = candle.get("fromDate")
            try:
                start = datetime.fromisoformat(stamp)
            except (ValueError, TypeError):
                raise EtoroAPIError("Missing or invalid eToro candle start time") from None
            if start.tzinfo is None or start in seen:
                raise EtoroAPIError("Ambiguous or duplicate eToro candle start time")
            seen.add(start)
            rows.append(_normalize_candle_row(candle))
    return rows


def _normalize_candle_row(candle: dict[str, Any]) -> dict[str, Any]:
    for key in ("open", "high", "low", "close", "volume"):
        value = candle.get(key)
        if key == "volume" and value is None:
            continue
        if type(value) not in (int, float) or not isfinite(value) or (key == "volume" and value < 0):
            raise EtoroAPIError(f"Invalid eToro candle {key}")
    if any(not candle["low"] <= candle[key] <= candle["high"] for key in ("open", "close")):
        raise EtoroAPIError("Inconsistent eToro candle range")
    return {"timestamp": candle["fromDate"], **{k: candle.get(k) for k in ("open", "high", "low", "close", "volume")}}
