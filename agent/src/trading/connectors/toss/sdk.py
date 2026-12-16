"""Read-only Toss Securities (토스증권) connector via the public REST API.

Wraps the Toss Invest Open API's account, holdings, order-history, price, and
candle endpoints. No third-party SDK is required — ``requests`` only.

Paper-vs-live identity guard: none is verifiable. Toss Securities' Open API
(https://developers.tossinvest.com) requires a live brokerage account to
apply for API access and documents no sandbox environment, so — following the
Trading 212 precedent — the configured ``profile`` is operator-declared and
recorded in every payload as
``paper_guard="read_only_no_runtime_discriminator"``. Order placement and
cancellation are disabled for every profile until Toss offers a structural
paper/demo safety boundary this connector can verify.

Caveat: this connector was authored and endpoint paths verified against the
published OpenAPI spec (https://openapi.tossinvest.com/openapi-docs/latest/
openapi.json) without a live Toss account to test against. Every response is
wrapped as ``{"result": ...}`` (see :func:`_unwrap`); field names inside that
envelope for less-common responses may still need adjustment against a real
account.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
from hashlib import sha256
import math
import os
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

import requests

from src.config.paths import get_runtime_root

CONFIG_FILENAME = "toss.json"
DEFAULT_BASE_URL = "https://openapi.tossinvest.com"
PAPER_GUARD = "read_only_no_runtime_discriminator"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

#: Safety margin subtracted from the token's reported TTL before it is
#: treated as expired.
_TOKEN_REFRESH_MARGIN_SECONDS = 120


class TossConfigError(RuntimeError):
    """Raised when the Toss connector configuration is missing or invalid."""


class TossAPIError(RuntimeError):
    """Raised when Toss returns an auth, HTTP, network, or JSON error."""


@dataclass(frozen=True)
class TossConfig:
    """Toss Securities connector connection settings.

    Args:
        client_id: Toss Invest Open API client ID.
        client_secret: Toss Invest Open API client secret.
        account_seq: The ``accountSeq`` identifying which brokerage account to
            read (from ``GET /api/v1/accounts``); required for account-scoped
            calls via the ``X-Tossinvest-Account`` header.
        profile: ``paper``, ``live-readonly`` or ``live``. Operator-declared;
            Toss responses do not prove the account environment.
        base_url: Public API base URL.
        timeout: Network timeout in seconds.
        readonly: Always true for built-in profiles; order methods refuse all
            requests regardless of this flag.
    """

    client_id: str = ""
    client_secret: str = ""
    account_seq: str = ""
    profile: str = "live-readonly"
    base_url: str = DEFAULT_BASE_URL
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "TossConfig":
        """Build a config from a JSON-like mapping, normalizing profile/URL."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "live-readonly").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise TossConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        base_url = str(payload.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
        if base_url != DEFAULT_BASE_URL:
            raise TossConfigError("Use the official Toss Open API endpoint.")
        return cls(
            client_id=str(payload.get("client_id") or "").strip(),
            client_secret=str(payload.get("client_secret") or "").strip(),
            account_seq=str(payload.get("account_seq") or "").strip(),
            profile=profile,
            base_url=base_url,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        account_seq: str | None = None,
        profile: str | None = None,
        base_url: str | None = None,
    ) -> "TossConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if client_id is not None:
            payload["client_id"] = client_id
        if client_secret is not None:
            payload["client_secret"] = client_secret
        if account_seq is not None:
            payload["account_seq"] = account_seq
        if profile is not None:
            payload["profile"] = profile
        if base_url is not None:
            payload["base_url"] = base_url
        return TossConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for the operator-declared profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "live")


_OVERRIDE_KEYS = ("client_id", "client_secret", "account_seq", "profile", "base_url")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> TossConfig:
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = TossConfig.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level Toss config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> TossConfig:
    """Load Toss settings from ``~/.vibe-trading/toss.json``."""
    path = config_path()
    if not path.exists():
        return TossConfig()
    try:
        return TossConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise TossConfigError(f"invalid Toss config at {path}: {exc}") from exc


def save_config(config: TossConfig) -> Path:
    """Persist Toss settings with owner-only permissions."""
    return save_private_config(config_path(), config)


def check_status(config: TossConfig | None = None) -> dict[str, Any]:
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
        report["error"] = f"Toss connector not configured: missing {', '.join(missing)}."
        return report

    try:
        get_account_snapshot(cfg)
    except (TossConfigError, TossAPIError) as exc:
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    report["account"] = {"profile": cfg.profile, "account_seq": cfg.account_seq}
    report["connection_state"] = "account_checked"
    return report


def _scope(cfg):
    """Bind local account selection without returning client or account identifiers."""
    if not cfg.account_seq.strip() or not cfg.client_id.strip():
        return None
    return sha256(json.dumps([cfg.base_url, cfg.client_id, cfg.account_seq]).encode()).hexdigest()


def _book_binding(cfg, result):
    # Match both reads even if the service returns the same holdings in a different order.
    rows = sorted(json.dumps(row, sort_keys=True) for row in result["items"])
    amounts = _nested(result, "marketValue", "amount")
    digest = sha256(json.dumps([rows, amounts], sort_keys=True).encode()).hexdigest()
    return {"account_scope": _scope(cfg), "balance_digest": digest}


def get_account_snapshot(config: TossConfig | None = None) -> dict[str, Any]:
    """Fetch holdings summary totals for the configured account.

    Per-total values (``market_value``, ``profit_loss``) are passed through as
    the API's own ``{"krw": ..., "usd": ...}``-wrapped objects rather than
    flattened into one number, since flattening would mean guessing which
    currency the caller wants.
    """
    cfg = config or load_config()
    payload = _get(cfg, "/api/v1/holdings", authed=True, account_scoped=True)
    result = _holdings(payload)
    amounts = _nested(result, "marketValue", "amount")
    values = [amounts[k] for k in ("krw", "usd") if amounts.get(k) is not None] if isinstance(amounts, Mapping) else []
    if not values or not all(_finite_number(value) for value in values):
        raise TossAPIError("Toss holdings value is missing. Check account access and retry.")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        **_book_binding(cfg, result),
        "account": {
            "total_purchase_amount": result.get("totalPurchaseAmount"),
            "market_value": result.get("marketValue"),
            "profit_loss": result.get("profitLoss"),
            "daily_profit_loss": result.get("dailyProfitLoss"),
        },
    }


def _finite_number(value: Any) -> bool:
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _holdings(payload: Any) -> Mapping:
    """Reject incomplete holdings envelopes instead of reporting an empty account."""
    result = _unwrap(payload)
    items = result.get("items") if isinstance(result, Mapping) else None
    if not isinstance(items, list):
        raise TossAPIError("Missing Toss holdings list. Check the account and retry.")
    for item in items:
        symbol = _first(item, ("symbol", "productCode"))
        if not isinstance(symbol, str) or not symbol.strip() or not _finite_number(_first(item, ("quantity", "qty"))):
            raise TossAPIError("Incomplete Toss holding. Check the account and retry.")
    return result


def get_positions(config: TossConfig | None = None) -> dict[str, Any]:
    """Fetch current KR/US equity holdings."""
    cfg = config or load_config()
    payload = _get(cfg, "/api/v1/holdings", authed=True, account_scoped=True)
    result = _holdings(payload)
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": PAPER_GUARD,
        **_book_binding(cfg, result),
        "positions": [_position_to_dict(item) for item in result["items"]],
    }


#: Safety cap on the CLOSED order-history pagination loop. Reaching it raises
#: rather than returning a shorter list -- a truncated history that looks
#: complete is the failure this cap exists to avoid.
_MAX_ORDER_HISTORY_PAGES = 20

#: Per-page size for CLOSED (max the API allows; OPEN ignores this entirely).
_ORDER_HISTORY_PAGE_SIZE = 100


def _amount(value: Any) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", value) or len(value) > 30:
        raise TossAPIError("Invalid Toss amount. Check the original response and refresh.")
    return Decimal(value)


def _timestamp(value: Any) -> datetime:
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is not None:
            return instant
    except (ValueError, TypeError):
        pass
    raise TossAPIError("Missing or invalid Toss timestamp. Refresh the data.")


_ORDER_STATES = {
    "OPEN": {"PENDING", "PARTIAL_FILLED", "PENDING_CANCEL", "PENDING_REPLACE"},
    "CLOSED": {"FILLED", "CANCELED", "REJECTED", "REPLACED", "CANCEL_REJECTED", "REPLACE_REJECTED",
               "PARTIAL_FILLED"},
}


def _orders(cfg: TossConfig, group: str, seen: set[str]) -> list[dict]:
    """Read one entire order group without accepting an incomplete or overlapping page."""
    rows = []
    params = {"status": group}
    if group == "CLOSED":
        params["limit"] = _ORDER_HISTORY_PAGE_SIZE
    cursors = set()
    for _ in range(_MAX_ORDER_HISTORY_PAGES):
        payload = _get(cfg, "/api/v1/orders", authed=True, account_scoped=True, params=dict(params))
        page = payload.get("result") if isinstance(payload, Mapping) else None
        if (not isinstance(page, Mapping) or not isinstance(page.get("orders"), list)
                or type(page.get("hasNext")) is not bool or "nextCursor" not in page):
            raise TossAPIError("Incomplete Toss order page. Refresh order history.")
        cursor = page["nextCursor"]
        if page["hasNext"]:
            if group == "OPEN" or not isinstance(cursor, str) or not cursor.strip() or cursor in cursors:
                raise TossAPIError("Invalid Toss nextCursor. Refresh order history.")
            cursors.add(cursor)
            params["cursor"] = cursor
        elif cursor is not None:
            raise TossAPIError("Conflicting Toss nextCursor. Refresh order history.")
        for item in page["orders"]:
            if (not isinstance(item, Mapping) or any(not isinstance(item.get(k), str) or not item[k].strip()
                    for k in ("orderId", "symbol", "side", "orderType", "timeInForce", "status", "orderedAt"))
                    or item["status"] not in _ORDER_STATES[group] or item["side"] not in ("BUY", "SELL")
                    or item["orderId"] in seen or item.get("currency") not in ("KRW", "USD")):
                raise TossAPIError("Incomplete or duplicate Toss order. Refresh both order groups.")
            _timestamp(item["orderedAt"])
            seen.add(item["orderId"])
            quantity = _amount(item.get("quantity"))
            filled = _amount(_nested(item, "execution", "filledQuantity"))
            if (quantity <= 0 or filled > quantity or (item["status"] == "FILLED" and filled != quantity)
                    or (item["status"] == "PARTIAL_FILLED" and not 0 < filled < quantity)
                    or (filled and _amount(_nested(item, "execution", "averageFilledPrice")) <= 0)):
                raise TossAPIError("Inconsistent Toss execution. Compare the original broker record.")
            rows.append(item)
        if not page["hasNext"]:
            return rows
    raise TossAPIError("Toss order history exceeds the page limit. Review the broker records.")


def get_open_orders(
    config: TossConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    """Fetch open Toss orders, optionally with the full closed-order history.

    ``status`` is a required query parameter on ``/api/v1/orders`` -- it is
    not something to derive client-side from each row, so open and closed are
    two separate calls. ``CLOSED`` is paginated by the API; see
    :func:`_orders`. Executions are per-order summaries, including open partial fills.
    """
    cfg = config or load_config()
    seen = set()
    try:
        opened = _orders(cfg, "OPEN", seen)
        result = {"status": "ok", "profile": cfg.profile, "paper_guard": PAPER_GUARD,
                  "open_orders": [_order_to_dict(item) for item in opened]}
        if include_executions:
            closed = _orders(cfg, "CLOSED", seen)
            result["closed_orders"] = [_order_to_dict(item) for item in closed]
            result["execution_scope"] = "toss_order_totals"
            result["execution_unit"] = "cumulative_per_order"
            result["executions"] = [
                {"order_id": item["orderId"], "symbol": item["symbol"], "side": item["side"],
                 "currency": item["currency"], "filled_quantity": item["execution"]["filledQuantity"],
                 "average_filled_price": item["execution"]["averageFilledPrice"],
                 "filled_at": item["execution"].get("filledAt"), "commission": item["execution"].get("commission"),
                 "tax": item["execution"].get("tax"), "filled_amount": item["execution"].get("filledAmount")}
                for item in (*opened, *closed) if _amount(item["execution"]["filledQuantity"]) > 0
            ]
        return result
    except TossAPIError as exc:
        return {"status": "error", "error": str(exc), "profile": cfg.profile, "paper_guard": PAPER_GUARD}


def _symbol(symbol):
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", symbol):
        raise TossAPIError("Provide a single Toss symbol, for example 005930 or AAPL.")
    return symbol


def get_quote(symbol: str, *, config: TossConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch the current price for a symbol (KR 6-digit code or US ticker)."""
    cfg = config or load_config()
    clean = str(symbol or "").strip().upper()
    try:
        payload = _get(cfg, "/api/v1/prices", authed=True, account_scoped=False, params={"symbols": _symbol(clean)})
        rows = payload.get("result") if isinstance(payload, Mapping) else None
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping)
                or rows[0].get("symbol") != clean or rows[0].get("currency") not in ("KRW", "USD")
                or _amount(rows[0].get("lastPrice")) <= 0):
            raise TossAPIError("Cannot verify this Toss quote. Check the symbol, price and currency.")
        row = rows[0]
        if row.get("timestamp") is not None:
            _timestamp(row["timestamp"])
        return {"status": "ok", "symbol": clean, "quote": {
            "last": row["lastPrice"], "currency": row["currency"], "timestamp": row.get("timestamp"),
        }}
    except TossAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": clean}


def get_historical_bars(
    symbol: str,
    *,
    config: TossConfig | None = None,
    period: str = "1d",
    limit: int = 200,
) -> dict[str, Any]:
    """Fetch OHLCV candles for a symbol.

    ``period`` tokens: ``1m`` → 1-minute candles, ``1d``/``1D`` → daily
    candles (per the documented ``/api/v1/candles`` granularities). Other
    periods fail closed instead of silently substituting a different bar size.
    """
    cfg = config or load_config()
    clean = str(symbol or "").strip().upper()
    token = period.strip()
    interval = {"1m": "1m", "1d": "1d", "1D": "1d"}.get(token)
    if interval is None:
        return {
            "status": "error",
            "error": f"unsupported period: {period!r}; supported: ['1m', '1d']",
            "symbol": clean,
        }

    if type(limit) is not int or limit < 1:
        return {"status": "error", "error": "Provide a positive candle count.", "symbol": clean}
    capped_limit = min(limit, 200)
    try:
        payload = _get(cfg, "/api/v1/candles", authed=True, account_scoped=False,
                       params={"symbol": _symbol(clean), "interval": interval, "count": capped_limit})
        page = payload.get("result") if isinstance(payload, Mapping) else None
        candles = page.get("candles") if isinstance(page, Mapping) else None
        if not isinstance(candles, list) or not 0 < len(candles) <= capped_limit:
            raise TossAPIError("No usable Toss candles. Check the ticker and requested interval.")
        previous = currency = None
        bars = []
        for item in candles:
            if not isinstance(item, Mapping) or item.get("currency") not in ("KRW", "USD"):
                raise TossAPIError("Missing Toss candle currency. Refresh the series.")
            instant = _timestamp(item.get("timestamp"))
            opening, high, low, close = (_amount(item.get(k)) for k in
                                         ("openPrice", "highPrice", "lowPrice", "closePrice"))
            _amount(item.get("volume"))
            if (not 0 < low <= min(opening, close) <= max(opening, close) <= high
                    or previous is not None and (instant >= previous or currency != item["currency"])):
                raise TossAPIError("Inconsistent Toss candles. Check the time order, currency and OHLC prices.")
            previous, currency = instant, item["currency"]
            bars.append(_bar_to_dict(item))
        return {"status": "ok", "symbol": clean, "period": period, "currency": currency, "bars": bars}
    except TossAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": clean}


_ORDER_DISABLED_ERROR = (
    "Toss Securities connector is read-only: order placement and cancellation "
    "are disabled until a structural paper/demo safety boundary is available."
)

_LIVE_ORDER_ERROR = (
    "Toss Securities order placement is not supported for live/read-only "
    "profiles (no runtime paper/live discriminator is available)."
)


def place_order(
    config: TossConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Refuse Toss order placement before any REST client is touched."""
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
    config: TossConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Refuse Toss order cancellation before any REST client is touched."""
    cfg = config or load_config()
    # ---- HARD GUARD: no verified live safety boundary (must run first) ----
    if cfg.environment != "paper":
        return _order_refused(cfg, _LIVE_ORDER_ERROR, order_id=order_id, symbol=symbol)
    return _order_refused(cfg, _ORDER_DISABLED_ERROR, order_id=order_id, symbol=symbol)


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _token_cache_path(cfg: TossConfig) -> Path:
    return get_runtime_root() / "toss-token.json"


def _access_token(cfg: TossConfig) -> str:
    """Return a cached or freshly issued OAuth2 client-credentials token."""
    if cfg.base_url != DEFAULT_BASE_URL:
        raise TossConfigError("Use the official Toss Open API endpoint.")
    path = _token_cache_path(cfg)
    now = time.time()
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(cached, dict) and cached.get("scope") and cached["scope"] == _scope(cfg)
                    and isinstance(cached.get("access_token"), str) and cached["access_token"].strip()
                    and _finite_number(cached.get("expires_at")) and float(cached["expires_at"]) > now):
                return str(cached["access_token"])
        except (OSError, ValueError, json.JSONDecodeError, KeyError):
            pass

    try:
        response = requests.post(
            f"{cfg.base_url}/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": cfg.client_id,
                "client_secret": cfg.client_secret,
            },
            timeout=cfg.timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise TossAPIError(f"Toss token request failed ({type(exc).__name__}). Check connectivity.") from exc
    if response.status_code != 200:
        raise TossAPIError(f"Toss token issuance returned HTTP {response.status_code}: {_error_message(response)}")

    try:
        body = response.json()
    except ValueError as exc:
        raise TossAPIError("Toss token issuance returned invalid JSON.") from exc
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token.strip():
        # Never echo the response body here: it is the token endpoint, and a
        # future field could be another secret rather than diagnostic text.
        raise TossAPIError("Toss token issuance returned no access_token.")
    if not _finite_number(body.get("expires_in")):
        return token
    expires_in = float(body["expires_in"])

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "scope": _scope(cfg),
        "access_token": token,
        "expires_at": now + max(expires_in - _TOKEN_REFRESH_MARGIN_SECONDS, 0),
    })
    # Create with owner-only permissions from the start -- chmod-ing after
    # write leaves a brief window where the token is world-readable.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
    except OSError:
        pass
    return token


def _get(
    cfg: TossConfig,
    path: str,
    *,
    authed: bool,
    account_scoped: bool,
    params: Mapping[str, Any] | None = None,
) -> Any:
    if cfg.base_url != DEFAULT_BASE_URL:
        raise TossConfigError("Use the official Toss Open API endpoint.")
    missing = _missing_fields(cfg, account_scoped=account_scoped)
    if missing:
        raise TossConfigError(f"Toss connector not configured: missing {', '.join(missing)}.")

    headers = {"Accept": "application/json"}
    if authed:
        headers["Authorization"] = f"Bearer {_access_token(cfg)}"
    if account_scoped:
        headers["X-Tossinvest-Account"] = cfg.account_seq

    try:
        response = requests.get(
            f"{cfg.base_url}{path}",
            headers=headers,
            params=dict(params or {}),
            timeout=cfg.timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise TossAPIError(f"Toss request failed ({type(exc).__name__}). Check connectivity.") from exc

    if response.status_code in (401, 403):
        raise TossAPIError("Toss API authentication failed: check client_id/client_secret/account_seq.")
    if response.status_code != 200:
        raise TossAPIError(f"Toss API returned HTTP {response.status_code}: {_error_message(response)}")
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise TossAPIError("Toss API returned invalid JSON.") from exc


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip() or response.reason or "request failed"
    if isinstance(payload, Mapping):
        for key in ("message", "error", "error_description", "detail"):
            value = payload.get(key)
            if value:
                return str(value)
    return str(payload)


def _missing_fields(cfg: TossConfig, *, account_scoped: bool = True) -> list[str]:
    missing = []
    if not cfg.client_id:
        missing.append("client_id")
    if not cfg.client_secret:
        missing.append("client_secret")
    if account_scoped and not cfg.account_seq:
        missing.append("account_seq")
    return missing


def _public_config(cfg: TossConfig) -> dict[str, Any]:
    data = asdict(cfg)
    if data.get("client_id"):
        data["client_id"] = data["client_id"][:4] + "***"
    if data.get("client_secret"):
        data["client_secret"] = "***redacted***"
    return data


def _order_refused(config: TossConfig, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "error": message,
        "profile": config.profile,
        "paper_guard": PAPER_GUARD,
    }
    payload.update({key: value for key, value in extra.items() if value is not None})
    return payload


def _unwrap(payload: Any) -> Any:
    """Unwrap the Toss API's ``{"result": ...}`` envelope, present on every response."""
    if isinstance(payload, Mapping) and "result" in payload:
        return payload["result"]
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


def _nested(obj: Any, key: str, subkey: str, default: Any = None) -> Any:
    """Read ``obj[key][subkey]``, e.g. an order's ``execution.filledQuantity``."""
    value = _obj_get(obj, key)
    if isinstance(value, Mapping):
        return value.get(subkey, default)
    return default


def _position_to_dict(item: Any) -> dict[str, Any]:
    return {
        "symbol": _first(item, ("symbol", "productCode")),
        "name": _first(item, ("name", "productName")),
        "quantity": _first(item, ("quantity", "qty")),
        "average_price": _first(item, ("averagePurchasePrice", "averagePrice", "avgPrice")),
        "current_price": _first(item, ("lastPrice", "currentPrice", "price")),
        "market_value": _nested(item, "marketValue", "amount"),
        "pnl": _nested(item, "profitLoss", "amount"),
        "currency": _first(item, ("currency",)),
        "market": _first(item, ("marketCountry", "market", "exchange")),
    }


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": str(_first(item, ("orderId", "id"), "")),
        "symbol": _first(item, ("symbol", "productCode")),
        "side": str(_first(item, ("side",), "")),
        "order_type": str(_first(item, ("orderType", "type"), "")),
        "status": str(_first(item, ("status",), "")),
        "quantity": _first(item, ("quantity", "qty")),
        "filled_quantity": _nested(item, "execution", "filledQuantity"),
        "price": _first(item, ("price", "limitPrice")),
        "currency": _first(item, ("currency",)),
        "time_in_force": _first(item, ("timeInForce",)),
        "created_at": _first(item, ("orderedAt", "createdAt")),
    }


def _bar_to_dict(item: Any) -> dict[str, Any]:
    return {
        "time": _first(item, ("timestamp", "time")),
        "open": _first(item, ("openPrice", "open")),
        "high": _first(item, ("highPrice", "high")),
        "low": _first(item, ("lowPrice", "low")),
        "close": _first(item, ("closePrice", "close")),
        "volume": _first(item, ("volume",)),
    }
