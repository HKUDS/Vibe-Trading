"""Read-only Trading 212 connector via the public REST API.

Wraps Trading 212's account summary, positions, open-order, order-history,
and metadata endpoints. Market quotes and OHLCV bars are not exposed by the
public API, so the generic quote/history entry points return a clear unsupported
payload instead of fabricating market data from account state.

Paper-vs-live identity guard: none is verifiable from the response body. The
configured ``profile`` is operator-declared from the API key and recorded in
every payload as ``paper_guard="read_only_no_runtime_discriminator"``. Order
placement and cancellation are disabled for every profile until Trading 212
offers a structural paper/demo safety boundary this connector can verify.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urljoin

import requests

from src.config.paths import get_runtime_root
from src.trading.connectors._book_reads import numeric

CONFIG_FILENAME = "trading212.json"
DEFAULT_BASE_URL = "https://live.trading212.com"
DEMO_BASE_URL = "https://demo.trading212.com"
PAPER_GUARD = "read_only_no_runtime_discriminator"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}


class Trading212ConfigError(RuntimeError):
    """Raised when the Trading 212 connector configuration is missing/invalid."""


class Trading212APIError(RuntimeError):
    """Raised when Trading 212 returns an auth, HTTP, network, or JSON error."""


@dataclass(frozen=True)
class Trading212Config:
    """Trading 212 connector connection settings.

    Args:
        api_key: Trading 212 API key.
        api_secret: Optional Trading 212 API secret. When present, requests use
            HTTP Basic auth as described by the current Trading 212 API docs.
            When omitted, the connector falls back to the legacy
            ``Authorization`` API-key header.
        profile: ``paper``, ``live-readonly`` or ``live``. This is
            operator-declared; Trading 212 responses do not prove the account
            environment.
        base_url: Public API base URL.
        timeout: Network timeout in seconds.
        readonly: Always true for built-in profiles; order methods refuse all
            requests regardless of this flag.
    """

    api_key: str = ""
    api_secret: str = ""
    profile: str = "live-readonly"
    base_url: str = DEFAULT_BASE_URL
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "Trading212Config":
        """Build a config from a JSON-like mapping, normalizing profile/URL."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "live-readonly").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise Trading212ConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        base_url = str(payload.get("base_url") or (DEMO_BASE_URL if profile == "paper" else DEFAULT_BASE_URL)).strip().rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            raise Trading212ConfigError("base_url must start with http:// or https://")
        return cls(
            api_key=str(payload.get("api_key") or "").strip(),
            api_secret=str(payload.get("api_secret") or "").strip(),
            profile=profile,
            base_url=base_url,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        profile: str | None = None,
        base_url: str | None = None,
    ) -> "Trading212Config":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if api_key is not None:
            payload["api_key"] = api_key
        if api_secret is not None:
            payload["api_secret"] = api_secret
        if profile is not None:
            payload["profile"] = profile
        if base_url is not None:
            payload["base_url"] = base_url
        return Trading212Config.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for the operator-declared profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "live")


_OVERRIDE_KEYS = ("api_key", "api_secret", "profile", "base_url")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> Trading212Config:
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = Trading212Config.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level Trading 212 config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> Trading212Config:
    """Load Trading 212 settings from ``~/.vibe-trading/trading212.json``."""
    path = config_path()
    if not path.exists():
        return Trading212Config()
    try:
        return Trading212Config.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise Trading212ConfigError(f"invalid Trading 212 config at {path}: {exc}") from exc


def save_config(config: Trading212Config) -> Path:
    """Persist Trading 212 settings with owner-only permissions."""
    return save_private_config(config_path(), config)


def check_status(config: Trading212Config | None = None) -> dict[str, Any]:
    """Check REST readiness and config completeness without mutating broker state."""
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "requests", "installed": True},
        "paper_guard": PAPER_GUARD,
        "base_url": cfg.base_url,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Trading 212 connector not configured: missing {', '.join(missing)}."
        return report

    try:
        snapshot = get_account_snapshot(cfg)
    except (Trading212ConfigError, Trading212APIError) as exc:
        report["status"] = "error"
        report["error"] = str(exc)
        return report
    except Exception as exc:  # noqa: BLE001 - health endpoint reports cleanly
        report["status"] = "error"
        report["error"] = f"Trading 212 connector check failed: {exc}"
        return report

    report["account"] = {
        "profile": cfg.profile,
        "cash_currency": snapshot["account"]["currency"],
        "account_type": _first(snapshot.get("metadata"), ("type", "accountType")),
    }
    report["connection_state"] = "account_checked"
    return report


def get_account_snapshot(config: Trading212Config | None = None) -> dict[str, Any]:
    """Read one account observation in the primary account currency.

    Args:
        config: Selected practice or live configuration.

    Returns:
        Account identity, equity, cash components and investment value.

    Raises:
        Trading212APIError: If the account summary cannot be reconciled.
    """
    cfg = config or load_config()
    data = _get(cfg, "/api/v0/equity/account/summary")
    if not isinstance(data, dict) or type(data.get("id")) is not int or data["id"] <= 0:
        raise Trading212APIError("Trading 212 account ID missing. Check account access and retry.")
    currency = _currency(data)
    cash = data.get("cash")
    investments = data.get("investments")
    if not isinstance(cash, dict) or not isinstance(investments, dict):
        raise Trading212APIError("Trading 212 balances unavailable. Check account access and refresh.")
    total = _amount(data, "totalValue")
    invested = _amount(investments, "currentValue")
    balance = sum(_amount(cash, key) for key in ("availableToTrade", "reservedForOrders", "inPies"))
    if abs(total - invested - balance) > Decimal("0.01"):
        raise Trading212APIError("Trading 212 summary does not reconcile. Refresh and check cash and investments.")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        "cash": cash,
        "metadata": {"id": data["id"], "currency": currency},
        "account": {
            "account_number": str(data["id"]), "currency": currency,
            "equity": str(total), "cash": str(balance), "invested": str(invested),
        },
    }


def get_account_cash(config: Trading212Config | None = None) -> dict[str, Any]:
    """Fetch the cash components from the account summary."""
    snapshot = get_account_snapshot(config)
    return {key: snapshot[key] for key in ("status", "profile", "paper_guard", "cash")}


def get_account_metadata(config: Trading212Config | None = None) -> dict[str, Any]:
    """Fetch the account ID and currency from the account summary."""
    snapshot = get_account_snapshot(config)
    return {key: snapshot[key] for key in ("status", "profile", "paper_guard", "metadata")}


def get_positions(config: Trading212Config | None = None) -> dict[str, Any]:
    """Fetch open positions, keeping instrument and wallet currencies distinct."""
    cfg = config or load_config()
    payload = _get(cfg, "/api/v0/equity/positions")
    if not isinstance(payload, list):
        raise Trading212APIError("Trading 212 positions unavailable. Check portfolio access and retry.")
    rows = [_position_to_dict(item) for item in payload]
    if len({r["symbol"] for r in rows}) != len(rows):
        raise Trading212APIError("Duplicate Trading 212 instrument. Check the position list and retry.")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        "positions": rows,
    }


_HISTORY = "/api/v0/equity/history/orders"


def _history_cursor(path: str) -> str:
    """Validate an unfiltered history continuation without rebuilding the broker query."""
    if isinstance(path, str) and path.startswith(_HISTORY + "?"):
        parts = path[len(_HISTORY) + 1:].split("&")
        if len(parts) in (1, 2) and all(re.fullmatch(r"(cursor=[0-9]{1,19}|limit=([1-9]|[1-4][0-9]|50))", part)
                                        for part in parts):
            fields = dict(part.split("=") for part in parts)
            if len(fields) == len(parts) and "cursor" in fields:
                return fields["cursor"]
    raise Trading212APIError("Unexpected Trading 212 history path. Refresh the order list.")


def get_open_orders(
    config: Trading212Config | None = None, *, include_executions: bool = False,
    execution_cursor: str | None = None,
) -> dict[str, Any]:
    """Fetch current orders and optionally one page of historical trade fills.

    Args:
        config: Configured read-only account.
        include_executions: Request one history page.
        execution_cursor: Previous next_page_path for the same connection.

    Returns:
        Open orders and the requested page with its continuation.

    Raises:
        Trading212APIError: Invalid continuation or incomplete broker response.
    """
    if execution_cursor is not None:
        if not include_executions:
            raise Trading212APIError("Request executions when using a Trading 212 cursor.")
        _history_cursor(execution_cursor)
    cfg = config or load_config()
    payload = _get(cfg, "/api/v0/equity/orders")
    if not isinstance(payload, list):
        raise Trading212APIError("Invalid Trading 212 order list. Check orders access and retry.")
    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
    }
    open_orders = [_order_to_dict(item) for item in payload]
    if include_executions:
        history = get_order_history(cfg, cursor=execution_cursor)
        result["execution_scope"] = "trading212_page"
        result["history_items_on_page"] = len(history["orders"])
        # Keep the continuation visible even in a bounded tool preview.
        result["executions_complete"] = history["next_page_path"] is None
        result["next_page_path"] = history["next_page_path"]
        result["executions"] = [row for row in history["orders"] if row.get("fill_type") == "TRADE"]
    result["open_orders"] = open_orders
    return result


def get_order_history(
    config: Trading212Config | None = None,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Fetch historical orders for the configured account."""
    cfg = config or load_config()
    if type(limit) is not int or not 1 <= limit <= 50:
        raise Trading212APIError("Select a Trading 212 history limit from 1 to 50.")
    current = cursor
    if cursor is not None and not (isinstance(cursor, str) and re.fullmatch(r"[0-9]{1,19}", cursor)):
        current = _history_cursor(cursor)
        payload = _get(cfg, cursor)
    else:
        params = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        payload = _get(cfg, _HISTORY, params=params)
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list) or "nextPagePath" not in payload:
        raise Trading212APIError("Invalid Trading 212 history page. Check history access and retry.")
    next_page = payload["nextPagePath"]
    if next_page is not None and _history_cursor(next_page) == current:
        raise Trading212APIError("Trading 212 repeated a cursor. Refresh the order history.")
    if len(payload["items"]) > 50:
        raise Trading212APIError("Unexpected Trading 212 history length. Refresh the order history.")
    orders = [_history_row(item) for item in payload["items"]]
    fills = [str(row["fill_id"]) for row in orders if row.get("fill_type") == "TRADE"]
    if len(set(fills)) != len(fills):
        raise Trading212APIError("Repeated Trading 212 fill. Refresh the order history.")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        "orders": orders,
        "next_page_path": next_page,
    }


def get_instrument_metadata(
    config: Trading212Config | None = None,
    *,
    ticker: str | None = None,
) -> dict[str, Any]:
    """Fetch Trading 212 instrument metadata, optionally filtered by ticker."""
    cfg = config or load_config()
    payload = _get(cfg, "/api/v0/equity/metadata/instruments")
    rows = [_instrument_to_dict(item) for item in _metadata_rows(payload, "ticker")]
    if ticker:
        clean = ticker.strip().upper()
        rows = [row for row in rows if str(row.get("ticker") or "").upper() == clean]
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        "instruments": rows,
    }


def get_exchanges(config: Trading212Config | None = None) -> dict[str, Any]:
    """Fetch Trading 212 exchange metadata."""
    cfg = config or load_config()
    payload = _get(cfg, "/api/v0/equity/metadata/exchanges")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        "exchanges": _metadata_rows(payload, "id"),
    }


def get_quote(symbol: str, *, config: Trading212Config | None = None, **_: Any) -> dict[str, Any]:
    """Return a clear unsupported payload; Trading 212 exposes no quote endpoint."""
    cfg = config or load_config()
    return _unsupported_market_data(cfg, "quotes.read", symbol=symbol)


def get_historical_bars(
    symbol: str,
    *,
    config: Trading212Config | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Return a clear unsupported payload; Trading 212 exposes no OHLCV endpoint."""
    cfg = config or load_config()
    result = _unsupported_market_data(cfg, "history.read", symbol=symbol)
    result["period"] = period
    result["limit"] = int(limit)
    return result


_ORDER_DISABLED_ERROR = (
    "Trading 212 connector is read-only: order placement and cancellation are "
    "disabled until a structural paper/demo safety boundary is available."
)

_LIVE_ORDER_ERROR = (
    "Trading 212 order placement is not supported for live/read-only profiles "
    "(no runtime paper/live discriminator is available)."
)


def place_order(
    config: Trading212Config | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Refuse Trading 212 order placement before any REST client is touched."""
    cfg = config or load_config()
    # ---- HARD GUARD: no verified live safety boundary (must run first) ----
    if cfg.environment != "paper":
        return _order_refused(cfg, _LIVE_ORDER_ERROR, symbol=symbol, side=side)
    return _order_refused(
        cfg,
        _ORDER_DISABLED_ERROR,
        symbol=symbol,
        side=side,
        quantity=quantity,
        notional=notional,
        order_type=order_type,
        limit_price=limit_price,
        time_in_force=time_in_force,
    )


def cancel_order(
    config: Trading212Config | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Refuse Trading 212 order cancellation before any REST client is touched."""
    cfg = config or load_config()
    # ---- HARD GUARD: no verified live safety boundary (must run first) ----
    if cfg.environment != "paper":
        return _order_refused(cfg, _LIVE_ORDER_ERROR, order_id=order_id, symbol=symbol)
    return _order_refused(cfg, _ORDER_DISABLED_ERROR, order_id=order_id, symbol=symbol)


def _get(config: Trading212Config, path: str, *, params: Mapping[str, Any] | None = None) -> Any:
    """Perform a read-only GET request against the Trading 212 REST API."""
    return _request(config, "GET", path, params=params)


def _request(
    config: Trading212Config,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
) -> Any:
    """Run an HTTP request and normalize Trading 212 failure modes."""
    missing = _missing_fields(config)
    if missing:
        raise Trading212ConfigError(f"Trading 212 connector not configured: missing {', '.join(missing)}.")

    expected = DEMO_BASE_URL if config.profile == "paper" else DEFAULT_BASE_URL
    if config.profile not in PROFILE_ENVIRONMENTS or config.base_url.rstrip("/") != expected:
        raise Trading212ConfigError("Trading 212 host mismatch. Select the official host for the chosen profile.")
    url = urljoin(f"{config.base_url.rstrip('/')}/", path.lstrip("/"))
    headers = {"Accept": "application/json"}
    auth = None
    if config.api_secret:
        auth = (config.api_key, config.api_secret)
    else:
        headers["Authorization"] = config.api_key
    try:
        response = requests.request(
            method.upper(),
            url,
            headers=headers,
            auth=auth,
            params=dict(params or {}),
            timeout=config.timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise Trading212APIError(f"Trading 212 request failed: {exc}") from exc

    if 300 <= response.status_code < 400:
        raise Trading212APIError("Trading 212 redirect refused. Check the selected profile.")
    if response.status_code in (401, 403):
        raise Trading212APIError("Trading 212 API authentication failed: check api_key/api_secret.")
    if response.status_code >= 400:
        raise Trading212APIError(f"Trading 212 API returned HTTP {response.status_code}: {_error_message(response)}")
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise Trading212APIError("Trading 212 API returned invalid JSON.") from exc


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip() or response.reason or "request failed"
    if isinstance(payload, Mapping):
        for key in ("message", "error", "detail", "title"):
            value = payload.get(key)
            if value:
                return str(value)
    return str(payload)


def _missing_fields(config: Trading212Config) -> list[str]:
    missing = []
    if not config.api_key:
        missing.append("api_key")
    return missing


def _public_config(config: Trading212Config) -> dict[str, Any]:
    """Config snapshot with the API key redacted."""
    data = asdict(config)
    if data.get("api_key"):
        data["api_key"] = data["api_key"][:4] + "***"
    if data.get("api_secret"):
        data["api_secret"] = "***redacted***"
    return data


def _unsupported_market_data(config: Trading212Config, capability: str, *, symbol: str) -> dict[str, Any]:
    return {
        "status": "error",
        "profile": config.profile,
        "paper_guard": PAPER_GUARD,
        "symbol": str(symbol or "").strip().upper(),
        "error": f"Trading 212 public API does not expose {capability} market data.",
    }


def _order_refused(config: Trading212Config, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "error": message,
        "profile": config.profile,
        "paper_guard": PAPER_GUARD,
    }
    payload.update({key: value for key, value in extra.items() if value is not None})
    return payload


def _metadata_rows(payload, key):
    if not isinstance(payload, list) or any(not isinstance(row, dict) or not row.get(key) for row in payload):
        raise Trading212APIError("Invalid Trading 212 metadata. Check instrument access and retry.")
    return payload


def _obj_get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _first(obj: Any, names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        value = _obj_get(obj, name, None)
        if value is not None:
            return value
    return default


def _currency(row):
    code = row.get("currency")
    if not isinstance(code, str) or len(code) != 3 or not code.isascii() or not code.isalpha() or not code.isupper():
        raise Trading212APIError("Invalid Trading 212 currency. Check the statement currency and refresh.")
    return code


def _amount(row, key):
    if not numeric(row.get(key)):
        raise Trading212APIError(f"Invalid Trading 212 {key}. Check the broker statement and retry.")
    return Decimal(str(row[key]))


def _position_to_dict(item: Any) -> dict[str, Any]:
    instrument = item.get("instrument") if isinstance(item, dict) else None
    wallet = item.get("walletImpact") if isinstance(item, dict) else None
    ticker = instrument.get("ticker") if isinstance(instrument, dict) else None
    if not isinstance(ticker, str) or not ticker.strip() or not isinstance(wallet, dict):
        raise Trading212APIError("Invalid Trading 212 position. Check instrument and wallet details and refresh.")
    if _amount(item, "quantity") <= 0 or _amount(item, "currentPrice") <= 0 or _amount(item, "averagePricePaid") < 0:
        raise Trading212APIError("Invalid Trading 212 quantity or price. Check the position and retry.")
    _amount(wallet, "currentValue")
    _amount(wallet, "unrealizedProfitLoss")
    return {
        "symbol": ticker.strip(), "ticker": ticker.strip(), "name": instrument.get("name"),
        "quantity": item["quantity"], "average_price": item["averagePricePaid"],
        "current_price": item["currentPrice"], "currency": _currency(instrument),
        "wallet_currency": _currency(wallet), "wallet_value": wallet["currentValue"],
        "pnl": wallet["unrealizedProfitLoss"], "fx_pnl": wallet.get("fxImpact"),
        "initial_fill_date": item.get("createdAt"), "cash_invested": wallet.get("totalCost"),
    }


def _history_row(item):
    if not isinstance(item, dict):
        raise Trading212APIError("Invalid Trading 212 history row. Refresh order history.")
    row = _order_to_dict(item.get("order"))
    fill = item.get("fill")
    if fill is None:
        amounts = [key for key in ("filledQuantity", "filledValue") if item["order"].get(key) is not None]
        if (row["status"] in {"FILLED", "PARTIALLY_FILLED"} or not amounts
                or any(_amount(item["order"], key) != 0 for key in amounts)):
            raise Trading212APIError("Missing Trading 212 fill. Check the execution report and retry.")
        return row
    if not isinstance(fill, dict) or not fill.get("type"):
        raise Trading212APIError("Invalid Trading 212 fill. Check the execution report and retry.")
    if fill["type"] == "TRADE" and (
        not fill.get("id") or not fill.get("filledAt")
        or _amount(fill, "price") <= 0 or _amount(fill, "quantity") == 0
    ):
        raise Trading212APIError("Incomplete Trading 212 trade. Check the execution report and retry.")
    return dict(row, fill_type=fill["type"], fill_id=fill.get("id"), price=fill.get("price"),
                fill_quantity=fill.get("quantity"), executed_at=fill.get("filledAt"))


def _order_to_dict(item: Any) -> dict[str, Any]:
    if (not isinstance(item, dict) or not item.get("id") or not item.get("ticker")
            or not item.get("status") or item.get("side") not in ("BUY", "SELL")):
        raise Trading212APIError("Incomplete Trading 212 order. Refresh the order list.")
    return {
        "order_id": str(_first(item, ("id", "orderId", "order_id"), "")),
        "symbol": _first(item, ("ticker", "symbol")),
        "ticker": _first(item, ("ticker",)),
        "side": str(_first(item, ("side",), "")),
        "order_type": str(_first(item, ("type", "orderType", "order_type"), "")),
        "status": str(_first(item, ("status",), "")),
        "quantity": _first(item, ("quantity",)),
        "filled_quantity": _first(item, ("filledQuantity", "filled_quantity")),
        "limit_price": _first(item, ("limitPrice", "limit_price")),
        "stop_price": _first(item, ("stopPrice", "stop_price")),
        "price": _first(item, ("price",)),
        "value": _first(item, ("value",)),
        "currency": _first(item, ("currencyCode", "currency")),
        "time_validity": _first(item, ("timeInForce", "timeValidity", "time_validity")),
        "created_at": _first(item, ("creationTime", "createdAt", "dateCreated", "created_at")),
        "executed_at": _first(item, ("dateExecuted", "executedAt", "executed_at")),
    }


def _instrument_to_dict(item: Any) -> dict[str, Any]:
    return {
        "ticker": _first(item, ("ticker",)),
        "name": _first(item, ("name",)),
        "short_name": _first(item, ("shortName", "short_name")),
        "isin": _first(item, ("isin",)),
        "type": _first(item, ("type",)),
        "currency": _first(item, ("currencyCode", "currency")),
        "exchange": _first(item, ("exchange", "exchangeCode", "exchange_code")),
        "working_schedule_id": _first(item, ("workingScheduleId", "working_schedule_id")),
        "max_open_quantity": _first(item, ("maxOpenQuantity", "max_open_quantity")),
        "min_trade_quantity": _first(item, ("minTradeQuantity", "min_trade_quantity")),
        "added_on": _first(item, ("addedOn", "added_on")),
    }
