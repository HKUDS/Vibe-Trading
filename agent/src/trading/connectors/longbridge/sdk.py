"""Read-only Longbridge (LongPort OpenAPI) connector via the official SDK.

Wraps ``TradeContext`` / ``QuoteContext`` for the five read operations the
trading layer exposes (account / positions / orders / quote / history). Order submission and
cancellation operate only on local simulated receipts.

Auth is static-key (App Key + App Secret + Access Token). The SDK was renamed
from ``longport`` to ``longbridge``; this module imports whichever is installed.

Paper-vs-live identity guard: **none is possible from the API** — Longbridge
exposes no response field, account prefix, or host that distinguishes paper from
live (they differ only by the loaded Access Token). The configured ``profile``
label is therefore trust-based and recorded in every payload as
``paper_guard="config_declared"`` so callers never mistake it for a verified
environment.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import math
from datetime import datetime, timezone
from decimal import Decimal
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.trading.local_orders import LocalOrders
from src.trading.connectors._book_reads import numeric
from src.trading.connectors.longbridge.credentials import (
    LongbridgeCredentialError,
    resolve_longbridge_credentials,
)

CONFIG_FILENAME = "longbridge.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

#: Region → HTTP host (used only for display/diagnostics; the SDK selects the
#: host from the same region setting). Paper and live share these hosts.
REGION_HOSTS = {
    "global": "openapi.longbridge.com",
    "cn": "openapi.longbridge.cn",
}


class LongbridgeDependencyError(RuntimeError):
    """Raised when neither ``longbridge`` nor ``longport`` SDK is installed."""


class LongbridgeConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


@dataclass(frozen=True)
class LongbridgeConfig:
    """Longbridge connector connection settings.

    Args:
        app_key: LongPort App Key.
        app_secret: LongPort App Secret.
        access_token: LongPort Access Token (selects paper vs live account).
        profile: ``paper``, ``live-readonly`` or ``live`` (operator-declared).
        region: ``global`` or ``cn`` (host region; not a paper/live signal).
        timeout: Network timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    app_key: str = field(default="", repr=False)
    app_secret: str = field(default="", repr=False)
    access_token: str = field(default="", repr=False)
    profile: str = "paper"
    region: str = "global"
    timeout: float = 15.0
    readonly: bool = True
    _credential_source: str | None = field(default=None, repr=False, compare=False)
    _credential_error: LongbridgeCredentialError | None = field(
        default=None, repr=False, compare=False
    )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "LongbridgeConfig":
        """Build a config from a JSON-like mapping, normalizing the profile."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise LongbridgeConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        region = str(payload.get("region") or "global").strip().lower()
        if region not in REGION_HOSTS:
            raise LongbridgeConfigError("region must be 'global' or 'cn'")
        return cls(
            app_key=str(payload.get("app_key") or "").strip(),
            app_secret=str(payload.get("app_secret") or "").strip(),
            access_token=str(payload.get("access_token") or "").strip(),
            profile=profile,
            region=region,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
            _credential_source=payload.get("_credential_source"),
            _credential_error=payload.get("_credential_error"),
        )

    def with_overrides(
        self,
        *,
        app_key: str | None = None,
        app_secret: str | None = None,
        access_token: str | None = None,
        profile: str | None = None,
        region: str | None = None,
    ) -> "LongbridgeConfig":
        """Return a copy with safe profile/region overlays applied.

        Credential arguments remain in the public signature for compatibility,
        but are ignored so callers cannot bypass atomic source resolution.
        """
        del app_key, app_secret, access_token
        payload = {
            "app_key": self.app_key,
            "app_secret": self.app_secret,
            "access_token": self.access_token,
            "profile": profile if profile is not None else self.profile,
            "region": region if region is not None else self.region,
            "timeout": self.timeout,
            "readonly": self.readonly,
            "_credential_source": self._credential_source,
            "_credential_error": self._credential_error,
        }
        return LongbridgeConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")


_OVERLAY_KEYS = ("profile", "region")


def build_config(profile_config: Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> "LongbridgeConfig":
    """Resolve credentials atomically, then apply profile and region overlays.

    The public return type and call signature are unchanged. Credential source
    and field-only resolution errors are tracked internally for ``check_status``.
    Credential-like profile/override values are ignored so callers cannot mix
    or bypass the shared resolver. Safety-critical profile identity comes only
    from the selected built-in profile/per-call overlay, never a credential file.
    """
    resolution_error: LongbridgeCredentialError | None = None
    try:
        resolution = resolve_longbridge_credentials()
    except LongbridgeCredentialError as exc:
        resolution = None
        resolution_error = exc

    base: dict[str, Any] = {}
    if resolution is not None and resolution.credentials is not None:
        base.update(asdict(resolution.credentials))
    for payload in (profile_config, overrides):
        for key, value in dict(payload or {}).items():
            if key in _OVERLAY_KEYS and value not in (None, ""):
                base[key] = value

    base["_credential_source"] = resolution.source if resolution is not None else None
    base["_credential_error"] = (
        _credential_error(resolution) if resolution is not None else resolution_error
    )
    return LongbridgeConfig.from_mapping(base)


def config_path() -> Path:
    """Return the user-level Longbridge config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> LongbridgeConfig:
    """Load the legacy runtime-file settings without exposing parse details."""
    path = config_path()
    if not path.exists():
        return LongbridgeConfig()
    try:
        return LongbridgeConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise LongbridgeConfigError("invalid Longbridge runtime config") from exc


def save_config(config: LongbridgeConfig) -> Path:
    """Persist public Longbridge settings with owner-only permissions."""
    payload = {
        "app_key": config.app_key,
        "app_secret": config.app_secret,
        "access_token": config.access_token,
        "profile": config.profile,
        "region": config.region,
        "timeout": config.timeout,
        "readonly": config.readonly,
    }
    return save_private_config(config_path(), payload)


def longbridge_available() -> bool:
    """Return whether the optional Longbridge SDK can be imported."""
    try:
        _require_openapi()
        return True
    except LongbridgeDependencyError:
        return False


def check_status(config: LongbridgeConfig | None = None) -> dict[str, Any]:
    """Check read-only readiness with stable, redaction-safe diagnostics."""
    cfg = config or build_config()
    credential_error = cfg._credential_error
    credential_source = cfg._credential_source
    configured = credential_error is None and not _missing_fields(cfg)
    installed = longbridge_available()
    report: dict[str, Any] = {
        "status": "ok",
        "configured": configured,
        "credential_source": credential_source,
        "connection_state": "connected",
        "error_code": None,
        "error": None,
        "config": _public_config(cfg),
        "sdk": {"package": "longbridge", "installed": installed},
        "paper_guard": "config_declared",
    }

    if credential_error is None and not configured:
        credential_error = LongbridgeCredentialError(
            "credentials_missing", tuple(_missing_fields(cfg))
        )
    if credential_error is not None:
        return _status_error(
            report,
            credential_error.code,
            _credential_error_message(credential_error),
        )

    if not installed:
        return _status_error(
            report,
            "sdk_missing",
            "Optional dependency missing: install with `pip install longbridge`.",
        )

    try:
        snapshot = get_account_snapshot(cfg)
    except Exception as exc:  # noqa: BLE001 - health endpoint reports safe codes
        code = _connection_error_code(exc)
        return _status_error(report, code, _connection_error_message(code))

    report["account"] = {
        "profile": cfg.profile,
        "region": cfg.region,
        "balances_currency": [row.get("currency") for row in snapshot.get("balances", [])],
    }
    report["last_checked_at"] = datetime.now(timezone.utc).isoformat()
    return report


def _credential_error(resolution: Any) -> LongbridgeCredentialError | None:
    if resolution.credentials is not None:
        return None
    if resolution.conflict_fields:
        return LongbridgeCredentialError(
            "credentials_conflict", resolution.conflict_fields
        )
    code = "credentials_missing" if resolution.source is None else "credentials_partial"
    return LongbridgeCredentialError(code, resolution.missing_fields)


def _credential_error_message(error: LongbridgeCredentialError) -> str:
    fields = ", ".join(error.fields)
    if error.code == "credentials_conflict":
        return f"Longbridge credential sources conflict for fields: {fields}."
    if error.code == "credentials_partial":
        return f"Longbridge credentials are partial; missing fields: {fields}."
    return f"Longbridge connector not configured: missing {fields}."


def _status_error(report: dict[str, Any], code: str, message: str) -> dict[str, Any]:
    report.update(
        status="error",
        connection_state=(
            "not_configured" if code == "credentials_missing" else "error"
        ),
        error_code=code,
        error=message,
    )
    return report


def _connection_error_code(exc: Exception) -> str:
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "network_unreachable"
    text = type(exc).__name__.lower() + " " + str(exc).lower()
    if any(token in text for token in ("auth", "token", "permission", "unauthorized")):
        return "authentication_failed"
    return "broker_error"


def _connection_error_message(code: str) -> str:
    return {
        "authentication_failed": "Longbridge authentication failed.",
        "network_unreachable": "Longbridge network is unreachable.",
        "broker_error": "Longbridge broker request failed.",
    }[code]


def get_account_snapshot(config: LongbridgeConfig | None = None) -> dict[str, Any]:
    """Fetch account balances for the configured account."""
    cfg = config or build_config()
    trade = _trade_context(cfg)
    rows = _read_balances(trade)
    return {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": "config_declared",
        "balances": rows,
    }


def get_positions(config: LongbridgeConfig | None = None) -> dict[str, Any]:
    """Fetch stock and fund positions for the configured account."""
    cfg = config or build_config()
    trade = _trade_context(cfg)
    rows = _read_positions(trade)
    return {"status": "ok", "profile": cfg.profile, "paper_guard": "config_declared", "positions": rows}


def get_account_and_positions(config: LongbridgeConfig | None = None) -> dict[str, Any]:
    """Fetch account balances and positions through one native trade context."""
    cfg = config or build_config()
    trade = _trade_context(cfg)
    balances = _read_balances(trade)
    positions = _read_positions(trade)
    common = {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": "config_declared",
    }
    return {
        "account": {**common, "balances": balances},
        "positions": {**common, "positions": positions},
    }


#: Longbridge OrderStatus values that mean the order is no longer live (bare
#: member names). Used to filter ``today_orders`` (which returns ALL of today's
#: orders) down to the genuinely-open ones, so ``open_orders`` matches the other
#: connectors' meaning. Matching is normalized so it works whether the SDK
#: stringifies a status as ``Filled``, ``FilledStatus`` or ``OrderStatus.Filled``.
#: ``PartialFilled`` is deliberately NOT terminal (still open).
_TERMINAL_ORDER_STATUSES = frozenset(
    {"filled", "canceled", "cancelled", "rejected", "expired", "partialwithdrawal"}
)


def _normalize_status(value: Any) -> str:
    """Normalize a status to a bare lower-case member name for comparison."""
    text = str(value or "").strip().lower()
    text = text.rsplit(".", 1)[-1]          # drop an ``orderstatus.`` prefix
    if text.endswith("status"):
        text = text[: -len("status")]        # drop a ``...Status`` suffix
    return text


def _is_open_order(row: dict[str, Any]) -> bool:
    """Return whether a mapped order row is still live (not in a terminal state)."""
    return _normalize_status(row.get("status")) not in _TERMINAL_ORDER_STATUSES


def _today_rows(trade, *, executions=False):
    method = "today_executions" if executions else "today_orders"
    try:
        rows = _call(trade, method)
    except Exception:
        raise LongbridgeConfigError(f"Longbridge {method} failed. Check SDK access and retry.") from None
    error = f"Invalid Longbridge {method} response. Check SDK version and retry."
    if not isinstance(rows, (list, tuple)):
        raise LongbridgeConfigError(error)
    seen = set()
    result = []
    for raw in rows:
        row = _execution_to_dict(raw) if executions else _order_to_dict(raw)
        key = row["trade_id" if executions else "order_id"]
        required = (key, row["symbol"], row["order_id"], row["side"] if executions else row["status"])
        if (not all(isinstance(field, str) and field.strip() for field in required)
                or key in seen or not numeric(row["quantity"]) or float(row["quantity"]) <= 0):
            raise LongbridgeConfigError(error)
        seen.add(key)
        if executions:
            if row["side"] not in ("Buy", "Sell") or not numeric(row["price"]) or float(row["price"]) <= 0:
                raise LongbridgeConfigError(error)
            try:
                datetime.fromisoformat(row["trade_done_at"])
            except ValueError:
                raise LongbridgeConfigError(error) from None
        elif (_normalize_status(row["status"]) in {"", "unknown"}
              or isinstance(_obj_get(raw, "status"), (int, float, list, dict))
              or any(row[k] is not None and not numeric(row[k]) for k in ("price", "executed_price", "executed_quantity"))):
            raise LongbridgeConfigError(error)
        result.append(row)
    return result


def get_open_orders(config: LongbridgeConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Fetch today's still-open orders and, optionally, today's executions.

    Longbridge's ``today_orders`` returns ALL of today's orders (including
    filled/cancelled). We filter to non-terminal statuses so ``open_orders``
    means the same thing here as in the other connectors.
    """
    cfg = config or build_config()
    trade = _trade_context(cfg)
    mapped = _today_rows(trade)
    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "paper_guard": "config_declared",
        "execution_scope": "longbridge_today",
        "open_orders": [row for row in mapped if _is_open_order(row)],
    }
    if include_executions:
        result["executions"] = _today_rows(trade, executions=True)
    return result


def get_quote(symbol: str, *, config: LongbridgeConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a quote snapshot for ``symbol`` (top-of-book bid/ask via depth)."""
    cfg = config or build_config()
    quote_ctx = _quote_context(cfg)
    clean = symbol.strip().upper()
    quotes = _call(quote_ctx, "quote", [clean])
    rows = [_quote_to_dict(item) for item in _as_iter(quotes)]
    payload = rows[0] if rows else {}
    depth = _safe_call(quote_ctx, "depth", clean)
    bid, ask = _top_of_book(depth)
    if bid is not None:
        payload["bid"] = bid
    if ask is not None:
        payload["ask"] = ask
    return {"status": "ok", "symbol": clean, "quote": payload}


def get_quotes(symbols: list[str], *, config: LongbridgeConfig | None = None) -> dict[str, Any]:
    """Fetch last-price snapshots for several symbols using one SDK context."""
    cfg = config or build_config()
    clean = list(dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip()))
    if not clean:
        return {"status": "ok", "quotes": []}
    quote_ctx = _quote_context(cfg)
    quotes = _call(quote_ctx, "quote", clean)
    return {"status": "ok", "quotes": [_quote_to_dict(item) for item in _as_iter(quotes)]}


def get_historical_bars(
    symbol: str,
    *,
    config: LongbridgeConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical OHLCV candlesticks for ``symbol`` (``period`` canonical)."""
    period_enum, adjust_enum = _candlestick_enums(period)
    cfg = config or build_config()
    quote_ctx = _quote_context(cfg)
    clean = symbol.strip().upper()
    bars = _call(quote_ctx, "candlesticks", clean, period_enum, int(limit), adjust_enum)
    return {
        "status": "ok",
        "symbol": clean,
        "period": period,
        "bars": [_bar_to_dict(item) for item in _as_iter(bars)],
    }


# ---------------------------------------------------------------------------
# Order placement — PAPER ONLY (no runtime paper/live discriminator exists)
# ---------------------------------------------------------------------------

_PAPER_ONLY_ERROR = "Longbridge orders are paper-only local simulations. Broker writes are disabled."


_local = LocalOrders("longbridge")
simulated_orders = _local.simulated_orders


def place_order(
    config: LongbridgeConfig,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Record a local pending order. Never submit it through TradeContext.

    Args:
        config: Resolved :class:`LongbridgeConfig`. Must be a paper profile.
        symbol: Longbridge symbol, e.g. ``700.HK`` or ``AAPL.US`` (passed
            through uppercased).
        side: ``buy`` or ``sell`` (case-insensitive).
        quantity: Order size in shares. Longbridge requires an explicit share
            quantity; provide this (not ``notional``).
        notional: Unsupported — Longbridge has no notional order path, so a
            notional-only request fails closed with a clear error.
        order_type: ``market`` or ``limit`` (a ``limit`` order requires
            ``limit_price``).
        limit_price: Limit price; required for and only used by limit orders.
        time_in_force: Only ``day`` is supported.

    Returns:
        ``{"status": "ok", "order_id": str, "symbol", "side", "profile", ...}``
        on success, otherwise ``{"status": "error", "error": str}``. Never
        raises: every failure mode is reported in the envelope.
    """
    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if config.environment != "paper":
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    # ---- input validation (fail closed before touching the SDK) ----
    side_key = str(side or "").strip().lower()
    if side_key not in {"buy", "sell"}:
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}

    if (quantity is None) == (notional is None):
        return {"status": "error", "error": "provide exactly one of quantity or notional"}
    if notional is not None:
        return {"status": "error", "error": "Longbridge requires quantity (shares), not notional"}

    try:
        qty = float(quantity)
    except (TypeError, ValueError):
        return {"status": "error", "error": "quantity must be a number"}
    if not math.isfinite(qty) or qty <= 0:
        return {"status": "error", "error": "quantity must be positive"}

    type_key = str(order_type or "").strip().lower()
    if type_key not in {"market", "limit"}:
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}

    px: float | None = None
    if type_key == "market" and limit_price is not None:
        return {"status": "error", "error": "market order cannot specify limit_price"}
    if type_key == "limit":
        if limit_price is None:
            return {"status": "error", "error": "limit order requires limit_price"}
        try:
            px = float(limit_price)
        except (TypeError, ValueError):
            return {"status": "error", "error": "limit_price must be a number"}
        if not math.isfinite(px) or px <= 0:
            return {"status": "error", "error": "limit_price must be positive"}

    tif_key = str(time_in_force or "").strip().lower()
    if tif_key != "day":
        return {"status": "error", "error": "time_in_force must be 'day'"}

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return {"status": "error", "error": "symbol is required"}

    return _local.place(config, notional=notional, symbol=clean_symbol, side=side_key,
                        quantity=qty, order_type=type_key, limit_price=px, time_in_force=tif_key)


def cancel_order(config: LongbridgeConfig, order_id: Any, *, symbol: str | None = None) -> dict[str, Any]:
    """Cancel exactly one outstanding simulation receipt.

    Args:
        config: Selected paper configuration.
        order_id: Locally issued receipt.
        symbol: Optional listing to match in addition to the receipt.

    Returns:
        Local cancellation result. Never acknowledges broker orders.
    """
    if config.environment != "paper":
        return {"status": "error", "error": _PAPER_ONLY_ERROR}
    return _local.cancel(config, order_id, symbol)


# ---------------------------------------------------------------------------
# SDK plumbing — import either the renamed ``longbridge`` or legacy ``longport``
# ---------------------------------------------------------------------------


def _require_openapi() -> ModuleType:
    """Return the ``openapi`` submodule from whichever SDK package is installed."""
    for package in ("longbridge", "longport"):
        try:
            module = __import__(f"{package}.openapi", fromlist=["openapi"])
            return module
        except ModuleNotFoundError:
            continue
    raise LongbridgeDependencyError(
        "Longbridge SDK is not installed; run `pip install longbridge`."
    )


def build_sdk_config(
    openapi: Any, app_key: str, app_secret: str, access_token: str
) -> Any:
    """Build the SDK ``Config`` on any SDK in the supported range.

    From 4.0 the SDK refuses direct ``Config(...)`` construction and only offers
    ``Config.from_apikey``; 0.2.x has no ``from_apikey``. ``longbridge>=0.2.5``
    admits both, so pick by capability rather than by version number.

    Args:
        openapi: The SDK ``openapi`` module.
        app_key: Longbridge OpenAPI app key.
        app_secret: Longbridge OpenAPI app secret.
        access_token: Longbridge OpenAPI access token.

    Returns:
        The SDK ``Config`` instance.
    """
    config_cls = openapi.Config
    if hasattr(config_cls, "from_apikey"):
        return config_cls.from_apikey(app_key, app_secret, access_token)
    return config_cls(app_key, app_secret, access_token)


def _require_resolved_config(cfg: LongbridgeConfig) -> None:
    error = cfg._credential_error
    if error is not None:
        raise LongbridgeConfigError(_credential_error_message(error)) from error
    missing = _missing_fields(cfg)
    if missing:
        raise LongbridgeConfigError(
            _credential_error_message(
                LongbridgeCredentialError("credentials_missing", tuple(missing))
            )
        )


def _trade_context(cfg: LongbridgeConfig):
    _require_resolved_config(cfg)
    openapi = _require_openapi()
    return getattr(openapi, "TradeContext")(
        build_sdk_config(openapi, cfg.app_key, cfg.app_secret, cfg.access_token)
    )


def _quote_context(cfg: LongbridgeConfig):
    _require_resolved_config(cfg)
    openapi = _require_openapi()
    return getattr(openapi, "QuoteContext")(
        build_sdk_config(openapi, cfg.app_key, cfg.app_secret, cfg.access_token)
    )


#: Canonical period token → Longbridge ``Period`` attribute name.
#: ``1H``/``4H``/``1D``/``1W`` alias lowercase; ``1m`` vs ``1M`` stays case-sensitive.
_PERIOD_MAP = {
    "1m": "Min_1",
    "5m": "Min_5",
    "15m": "Min_15",
    "30m": "Min_30",
    "1h": "Min_60",
    "1H": "Min_60",
    "4h": "Min_240",
    "4H": "Min_240",
    "1d": "Day",
    "1D": "Day",
    "1w": "Week",
    "1W": "Week",
    "1M": "Month",
}


def _candlestick_enums(period: str):
    """Map a period string to the SDK ``Period`` and ``AdjustType`` enums."""
    attr = _PERIOD_MAP.get(str(period).strip())
    if not attr:
        raise LongbridgeConfigError(f"Unsupported Longbridge period. Choose from {', '.join(_PERIOD_MAP)}")
    openapi = _require_openapi()
    period_enum = getattr(openapi.Period, attr, None)
    if period_enum is None:
        raise LongbridgeConfigError(f"Installed Longbridge SDK lacks Period.{attr}. Update the SDK.")
    adjust_enum = getattr(openapi.AdjustType, "NoAdjust", None)
    if adjust_enum is None:
        raise LongbridgeConfigError("Installed Longbridge SDK lacks AdjustType.NoAdjust. Update the SDK.")
    return period_enum, adjust_enum


def _missing_fields(cfg: LongbridgeConfig) -> list[str]:
    missing = []
    if not cfg.app_key:
        missing.append("app_key")
    if not cfg.app_secret:
        missing.append("app_secret")
    if not cfg.access_token:
        missing.append("access_token")
    return missing


def _public_config(cfg: LongbridgeConfig) -> dict[str, Any]:
    """Config snapshot with secrets redacted."""
    data = {
        "app_key": cfg.app_key,
        "app_secret": cfg.app_secret,
        "access_token": cfg.access_token,
        "profile": cfg.profile,
        "region": cfg.region,
        "timeout": cfg.timeout,
        "readonly": cfg.readonly,
    }
    for secret in ("app_secret", "access_token"):
        if data.get(secret):
            data[secret] = "***redacted***"
    if data.get("app_key"):
        data["app_key"] = data["app_key"][:4] + "***"
    data["host"] = REGION_HOSTS.get(cfg.region)
    return data


# ---------------------------------------------------------------------------
# Defensive field extraction
# ---------------------------------------------------------------------------


def _as_iter(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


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


def _float_or_none(value: Any) -> float | None:
    """Convert a Longbridge SDK numeric value (Decimal/int) to float for JSON serialization."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return value


def _iter_positions(response: Any) -> list[Any]:
    """Flatten explicit SDK channels without treating missing lists as empty."""
    channels = _obj_get(response, "channels")
    if not isinstance(channels, (list, tuple)):
        raise LongbridgeConfigError("Check Longbridge position channels and SDK version.")
    rows: list[Any] = []
    for channel in channels:
        positions = _obj_get(channel, "positions")
        if not isinstance(positions, (list, tuple)):
            raise LongbridgeConfigError("Incomplete Longbridge positions. Check account permissions.")
        rows.extend(positions)
    return rows


def _read_balances(trade):
    balances = _call(trade, "account_balance")
    if not isinstance(balances, (list, tuple)) or not balances:
        raise LongbridgeConfigError("No Longbridge balance. Check HK or SG account access.")
    rows = [_balance_to_dict(item) for item in balances]
    seen = set()
    for row in rows:
        currency = str(row["currency"] or "").strip().upper()
        if (not currency or currency in seen or not numeric(row["net_assets"])
                or not numeric(row["total_cash"])):
            raise LongbridgeConfigError("Check Longbridge balance currencies, cash and net assets.")
        seen.add(currency)
    return rows


def _read_positions(trade):
    rows = [_position_to_dict(item) for item in _iter_positions(_call(trade, "stock_positions"))]
    for item in _iter_positions(_call(trade, "fund_positions")):
        nav = _obj_get(item, "current_net_asset_value")
        day = _obj_get(item, "net_asset_value_day")
        if not numeric(nav) or float(nav) < 0 or not isinstance(day, datetime):
            raise LongbridgeConfigError("Check Longbridge fund NAV and valuation date.")
        rows.append({
            "symbol": _obj_get(item, "counter_id"),
            "symbol_name": _obj_get(item, "symbol_name"),
            "asset_type": "fund",
            "market": "FUND",
            "quantity": _float_or_none(_obj_get(item, "holding_units")),
            "currency": _obj_get(item, "currency"),
            "cost_price": _float_or_none(_obj_get(item, "cost_net_asset_value")),
            "market_price": float(nav) if float(nav) > 0 else None,
            "price_as_of": day.astimezone(timezone.utc).isoformat() if float(nav) > 0 else None,
        })
    for row in rows:
        if (not str(row["symbol"] or "").strip() or not str(row["currency"] or "").strip()
                or not numeric(row["quantity"]) or not numeric(row["cost_price"])):
            raise LongbridgeConfigError("Check Longbridge position symbols, currencies, units and costs.")
    return rows


def _top_of_book(depth: Any) -> tuple[Any, Any]:
    """Extract best bid/ask price from a depth response."""
    if depth is None:
        return None, None
    asks = _as_iter(_obj_get(depth, "asks") or _obj_get(depth, "ask"))
    bids = _as_iter(_obj_get(depth, "bids") or _obj_get(depth, "bid"))
    bid = _float_or_none(_first(bids[0], ("price",))) if bids else None
    ask = _float_or_none(_first(asks[0], ("price",))) if asks else None
    return bid, ask


def _balance_to_dict(item: Any) -> dict[str, Any]:
    return {
        "currency": _first(item, ("currency",)),
        "total_cash": _float_or_none(_first(item, ("total_cash",))),
        "net_assets": _float_or_none(_first(item, ("net_assets",))),
        "buy_power": _float_or_none(_first(item, ("buy_power",))),
        "init_margin": _float_or_none(_first(item, ("init_margin",))),
        "maintenance_margin": _float_or_none(_first(item, ("maintenance_margin",))),
        "max_finance_amount": _float_or_none(_first(item, ("max_finance_amount",))),
        "remaining_finance_amount": _float_or_none(
            _first(item, ("remaining_finance_amount",))
        ),
        # total_cash nets every currency into one figure; a negative leg
        # (borrowing) only shows here.
        "cash_infos": [
            _cash_info_to_dict(info) for info in _as_iter(_first(item, ("cash_infos",)))
        ],
    }


def _cash_info_to_dict(item: Any) -> dict[str, Any]:
    return {
        "currency": _first(item, ("currency",)),
        "available_cash": _float_or_none(_first(item, ("available_cash",))),
        "withdraw_cash": _float_or_none(_first(item, ("withdraw_cash",))),
        "frozen_cash": _float_or_none(_first(item, ("frozen_cash",))),
        "settling_cash": _float_or_none(_first(item, ("settling_cash",))),
    }


def _position_to_dict(item: Any) -> dict[str, Any]:
    return {
        "symbol": _first(item, ("symbol",)),
        "symbol_name": _first(item, ("symbol_name",)),
        "quantity": _float_or_none(_first(item, ("quantity",))),
        "available_quantity": _float_or_none(_first(item, ("available_quantity",))),
        "cost_price": _float_or_none(_first(item, ("cost_price",))),
        "currency": _first(item, ("currency",)),
        "market": str(_first(item, ("market",), "")).removeprefix("Market."),
    }


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": _first(item, ("order_id",)),
        "symbol": _first(item, ("symbol",)),
        "stock_name": _first(item, ("stock_name",)),
        "side": str(_first(item, ("side",), "")),
        "order_type": str(_first(item, ("order_type",), "")),
        "quantity": _float_or_none(_first(item, ("quantity",))),
        "executed_quantity": _float_or_none(_first(item, ("executed_quantity",))),
        "price": _float_or_none(_first(item, ("price",))),
        "executed_price": _float_or_none(_first(item, ("executed_price",))),
        "status": str(_first(item, ("status",), "")),
        "currency": _first(item, ("currency",)),
        "submitted_at": str(_first(item, ("submitted_at",), "")),
    }


def _execution_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": _first(item, ("order_id",)),
        "trade_id": _first(item, ("trade_id",)),
        "side": str(_obj_get(item, "side", "")).removeprefix("OrderSide."),
        "symbol": _first(item, ("symbol",)),
        "quantity": _float_or_none(_first(item, ("quantity",))),
        "price": _float_or_none(_first(item, ("price",))),
        "trade_done_at": str(_first(item, ("trade_done_at",), "")),
    }


def _quote_to_dict(item: Any) -> dict[str, Any]:
    return {
        "symbol": _first(item, ("symbol",)),
        "last": _float_or_none(_first(item, ("last_done",))),
        "open": _float_or_none(_first(item, ("open",))),
        "high": _float_or_none(_first(item, ("high",))),
        "low": _float_or_none(_first(item, ("low",))),
        "prev_close": _float_or_none(_first(item, ("prev_close",))),
        "volume": _float_or_none(_first(item, ("volume",))),
        "turnover": _float_or_none(_first(item, ("turnover",))),
        "time": str(_first(item, ("timestamp",), "")),
    }


def _bar_to_dict(item: Any) -> dict[str, Any]:
    return {
        "time": str(_first(item, ("timestamp",), "")),
        "open": _float_or_none(_first(item, ("open",))),
        "high": _float_or_none(_first(item, ("high",))),
        "low": _float_or_none(_first(item, ("low",))),
        "close": _float_or_none(_first(item, ("close",))),
        "volume": _float_or_none(_first(item, ("volume",))),
        "turnover": _float_or_none(_first(item, ("turnover",))),
    }


def _call(obj: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    fn = getattr(obj, name, None)
    if fn is None:
        raise LongbridgeConfigError(f"Longbridge SDK has no method '{name}'")
    return fn(*args, **kwargs)


def _safe_call(obj: Any, name: str, *args: Any) -> Any:
    fn = getattr(obj, name, None)
    if fn is None:
        return None
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - optional read, degrade quietly
        return None
