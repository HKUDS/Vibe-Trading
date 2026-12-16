"""OKX connector via the optional python-okx SDK.

Market reads, private account reads and order responses are validated separately.
The SDK flag selects demo or live. Account and position reads verify the current UID
and apply any configured UID pin. The flag is not a broker identity receipt.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import math
import re
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.trading.order_terms import order_terms_error, write_profile_error
from src.config.paths import get_runtime_root
from src.trading.crypto_reads import valid_bars, valid_price, valid_spot_quote, valid_ticker_time

CONFIG_FILENAME = "okx.json"

#: Profiles this connector understands and their default account environment.
PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

DEFAULT_HOST = "https://www.okx.com"

#: SDK ``flag`` per environment: ``"1"`` demo/paper, ``"0"`` live.
_ENVIRONMENT_FLAGS = {"paper": "1", "live": "0"}


class OKXDependencyError(RuntimeError):
    """Raised when the optional ``python-okx`` package is not installed."""


class OKXConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


@dataclass(frozen=True)
class OKXConfig:
    """OKX connector connection settings.

    Args:
        api_key: OKX API key (demo and live use different keys).
        api_secret: OKX API secret key.
        passphrase: OKX API passphrase set at key creation.
        profile: ``paper``, ``live-readonly`` or ``live``.
        host: REST host (default ``https://www.okx.com``).
        expected_uid: Optional account UID pin for account and position reads.
        timeout: Network timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    api_key: str = ""
    api_secret: str = ""
    passphrase: str = ""
    profile: str = "paper"
    host: str = DEFAULT_HOST
    expected_uid: str = ""
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "OKXConfig":
        """Build a config from a JSON-like mapping, normalizing the profile."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise OKXConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        return cls(
            api_key=str(payload.get("api_key") or "").strip(),
            api_secret=str(payload.get("api_secret") or "").strip(),
            passphrase=str(payload.get("passphrase") or "").strip(),
            profile=profile,
            host=str(payload.get("host") or DEFAULT_HOST).strip(),
            expected_uid=str(payload.get("expected_uid") or "").strip(),
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        passphrase: str | None = None,
        profile: str | None = None,
        host: str | None = None,
        expected_uid: str | None = None,
    ) -> "OKXConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if api_key is not None:
            payload["api_key"] = api_key
        if api_secret is not None:
            payload["api_secret"] = api_secret
        if passphrase is not None:
            payload["passphrase"] = passphrase
        if profile is not None:
            payload["profile"] = profile
        if host is not None:
            payload["host"] = host
        if expected_uid is not None:
            payload["expected_uid"] = expected_uid
        return OKXConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def flag(self) -> str:
        """Return the OKX SDK flag (``"1"`` demo/paper, ``"0"`` live)."""
        return _ENVIRONMENT_FLAGS.get(self.environment, "1")

    @property
    def is_demo(self) -> bool:
        """Return whether this profile targets the OKX demo (paper) environment."""
        return self.flag == "1"


# A read or order argument must never redirect a configured account.
_OVERRIDE_KEYS = ("api_key", "api_secret", "passphrase", "profile", "expected_uid")


def build_config(profile_config: Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> "OKXConfig":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = OKXConfig.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    if cfg.expected_uid and clean.get("expected_uid", cfg.expected_uid) != cfg.expected_uid:
        raise OKXConfigError("Account selection differs from the saved OKX UID. Check the connection.")
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level OKX config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> OKXConfig:
    """Load OKX settings from ``~/.vibe-trading/okx.json``."""
    path = config_path()
    if not path.exists():
        return OKXConfig()
    try:
        return OKXConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise OKXConfigError(f"invalid OKX config at {path}: {exc}") from exc


def save_config(config: OKXConfig) -> Path:
    """Persist OKX settings with owner-only permissions."""
    return save_private_config(config_path(), config)


def okx_available() -> bool:
    """Return whether the optional ``python-okx`` SDK can be imported."""
    try:
        _require_okx()
        return True
    except OKXDependencyError:
        return False


def check_status(config: OKXConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness, config completeness, and account identity.

    Returns a JSON-serializable health report. Does not place or mutate any
    broker state. When ``expected_uid`` is set, the account config endpoint is
    queried and a missing or mismatched UID is reported as an error.
    """
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "python-okx", "installed": okx_available()},
        "paper_guard": "header_flag",
        "flag": cfg.flag,
    }

    if cfg.flag not in ("0", "1"):
        report["status"] = "error"
        report["error"] = f"invalid OKX flag {cfg.flag!r}; expected '0' (live) or '1' (demo)."
        return report

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"OKX connector not configured: missing {', '.join(missing)}."
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = "Optional dependency missing: install with `pip install python-okx`."
        return report

    try:
        snapshot = get_account_snapshot(cfg)
    except Exception:  # SDK errors may carry raw account identifiers.
        report["status"] = "error"
        report["error"] = "OKX account read failed. Check credentials and network access."
        return report

    if snapshot.get("status") != "ok":
        report.update(status="error", error="OKX account balance unavailable. Check access and retry.")
        return report
    if cfg.expected_uid:
        report["uid_check"] = {"ok": True}

    report["account"] = {
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "total_equity": snapshot.get("account", {}).get("total_equity"),
    }
    report["connection_state"] = "account_checked"
    return report


def _identity(cfg: OKXConfig, account: Any) -> dict[str, Any] | None:
    """Bind the request UID, never its parent, to the SDK environment and origin."""
    try:
        response = account.get_account_config()
        if _business_error(response) or len(response["data"]) != 1:
            return None
        row = response["data"][0]
        uid = row.get("uid")
        if (not isinstance(uid, str) or not uid or not uid.isascii() or not uid.isdecimal()
                or not uid.strip("0") or (cfg.expected_uid and cfg.expected_uid != uid)):
            return None
        scope = sha256(f"okx:{cfg.host}:{cfg.environment}:{uid}".encode()).hexdigest()
        return {"account_scope": scope, "uid_hint": uid[-4:] if len(uid) > 4 else "…",
                "spot_mode": row.get("acctLv") == "1"}
    except Exception:
        return None


def _matches_live_scope(cfg: OKXConfig, scope: str) -> bool:
    """Re-read the spot account identity immediately before dispatch."""
    try:
        identity = _identity(cfg, _account_client(cfg))
    except Exception:
        return False
    return bool(cfg.profile == "live" and identity and identity["spot_mode"] and identity["account_scope"] == scope)


def _pin_matches(cfg: OKXConfig) -> bool:
    """Apply a configured UID pin to other private requests."""
    if not cfg.expected_uid:
        return True
    try:
        return _identity(cfg, _account_client(cfg)) is not None
    except Exception:
        return False


def get_account_snapshot(config: OKXConfig | None = None) -> dict[str, Any]:
    """Fetch account balance for the configured account."""
    cfg = config or load_config()
    account = _account_client(cfg)
    resp = _safe_call(account, "get_account_balance")
    error = _business_error(resp)
    if error is not None:
        return {
            "status": "error",
            "error": f"okx get_account_balance failed: {error}",
            "account": {},
        }
    rows = _extract_data(resp)
    if (len(rows) != 1 or not _finite(rows[0].get("totalEq"))
            or not isinstance(rows[0].get("details"), list)
            or any(not isinstance(item, Mapping) or not item.get("ccy") for item in rows[0]["details"])):
        return {"status": "error", "error": "Invalid OKX balance response", "account": {}}
    summary = rows[0]
    identity = _identity(cfg, account)
    if identity is None:
        return {"status": "error", "error": "Check the OKX account UID and read permissions.", "account": {}}
    return {
        **identity,
        "status": "ok",
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "account": {
            "total_equity": _first(summary, ("totalEq",)),
            "details": [_balance_detail_to_dict(item) for item in _as_iter(_obj_get(summary, "details"))],
        },
    }


def get_positions(config: OKXConfig | None = None) -> dict[str, Any]:
    """Fetch current positions for the configured account."""
    cfg = config or load_config()
    account = _account_client(cfg)
    resp = _safe_call(account, "get_positions")
    error = _business_error(resp)
    if error is not None:
        return {
            "status": "error",
            "error": f"okx get_positions failed: {error}",
            "positions": [],
        }
    rows = [_position_to_dict(item) for item in _extract_data(resp)]
    if any(not row["symbol"] or not _finite(row["quantity"]) for row in rows):
        return {"status": "error", "error": "Invalid OKX position response", "positions": []}
    identity = _identity(cfg, account)
    if identity is None:
        return {"status": "error", "error": "Check the OKX account UID and read permissions.", "positions": []}
    return {
        **identity,
        "status": "ok",
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "positions": rows,
    }


def get_open_orders(config: OKXConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Fetch open orders and, optionally, recent fills."""
    cfg = config or load_config()
    try:
        identity = _identity(cfg, _account_client(cfg))
    except Exception:
        identity = None
    if not identity:
        return _order_error(cfg, "Verify the configured OKX UID before reading orders.", open_orders=[])
    trade = _trade_client(cfg)
    orders = []
    seen = set()
    cursor = {}
    # OKX orders-pending defaults to 100 rows. A full page needs another
    # request. Bound the walk in case the broker keeps returning new pages.
    for _ in range(100):
        resp = _safe_call(trade, "get_order_list", **cursor)
        error = _business_error(resp)
        if error or len(resp["data"]) > 100:
            return _order_error(cfg, error or "Invalid OKX order page", open_orders=[])
        for item in resp["data"]:
            order_id = item.get("ordId")
            if (not isinstance(order_id, str) or not order_id.strip() or order_id in seen
                    or not isinstance(item.get("instId"), str) or not item["instId"].strip()):
                return _order_error(cfg, "Invalid or repeated OKX order. Refresh the account.", open_orders=[])
            seen.add(order_id)
            orders.append(_order_to_dict(item))
        if len(resp["data"]) < 100:
            break
        cursor = {"after": orders[-1]["order_id"]}
    else:
        return _order_error(cfg, "Incomplete OKX order book. Check outstanding orders.", open_orders=[])
    result: dict[str, Any] = {
        **identity,
        "status": "ok",
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "open_orders": orders,
    }
    if include_executions:
        try:
            executions = _recent_fills(trade)
        except Exception:
            return _order_error(cfg, "Incomplete OKX fills. Retry or check the broker statement.",
                                open_orders=[], executions=[])
        result.update(executions=executions, execution_scope="okx_recent_fills",
                      execution_window_days=3, execution_unit="individual_fill")
    return result


def _recent_fills(trade: Any) -> list[dict[str, Any]]:
    """Walk the rolling three-day fills feed. Only a short page ends the read."""
    rows = []
    seen = set()
    cursor = {}
    for _ in range(100):
        page = _safe_call(trade, "get_fills", **cursor)
        if _business_error(page) or len(page["data"]) > 100:
            raise ValueError("Invalid OKX fills page")
        for item in page["data"]:
            bill = item.get("billId")
            if (not isinstance(bill, str) or not re.fullmatch(r"[0-9]+", bill) or bill in seen
                    or any(not isinstance(item.get(k), str) or not item[k].strip()
                           for k in ("instId", "tradeId", "ordId", "instType"))
                    or item.get("side") not in ("buy", "sell")
                    or any(not _finite(item.get(k)) or float(item[k]) <= 0 for k in ("fillPx", "fillSz"))
                    or not isinstance(item.get("fillTime"), str) or not re.fullmatch(r"[1-9][0-9]{12}", item["fillTime"])
                    or (item.get("fee") not in (None, "") and
                        (not _finite(item["fee"]) or not isinstance(item.get("feeCcy"), str) or not item["feeCcy"].strip()))):
                raise ValueError("Invalid or duplicate OKX fill")
            seen.add(bill)
            rows.append(_fill_to_dict(item))
        if len(page["data"]) < 100:
            return sorted(rows, key=lambda row: row["time"], reverse=True)
        cursor = {"after": page["data"][-1]["billId"]}
    raise ValueError("Incomplete OKX fills")


def _directory_client(cfg):
    _require_okx()
    from okx.PublicData import PublicAPI

    return _bound_client(PublicAPI(flag=cfg.flag, domain=cfg.host), cfg, public=True)


def search_instruments(query: str, *, config: OKXConfig, limit: int = 10) -> dict[str, Any]:
    """Check one exact spot pair through the public instruments endpoint.

    Args:
        query: Explicit base and quote, e.g. BTC-USDT.
        config: Read-only profile chosen by the service.
        limit: Positive result limit. An exact pair returns at most one row.

    Returns:
        An active spot listing, an empty match or a sanitized directory error.
    """
    pair = query.strip().upper()
    failure = {"status": "error", "query": pair, "instruments": [],
               "error": "Check the OKX spot pair and retry the public directory."}
    if (not re.fullmatch(r"[A-Z0-9]{1,20}-[A-Z0-9]{1,20}", pair)
            or config.profile not in ("paper", "live-readonly") or config.host != DEFAULT_HOST
            or type(limit) is not int or limit < 1):
        return failure
    base, quote = pair.split("-")
    with _directory_client(config) as client:
        response = _safe_call(client, "get_instruments", instType="SPOT", instId=pair)
    if _business_error(response):
        return failure
    rows = response["data"]
    result = {"status": "ok", "query": pair, "instruments": []}
    if not rows:
        return result
    if len(rows) != 1 or not isinstance(rows[0], Mapping):
        return failure
    row = rows[0]
    if (row.get("instType"), row.get("instId"), row.get("baseCcy"), row.get("quoteCcy")) != (
            "SPOT", pair, base, quote):
        return failure
    if row.get("state") in ("suspend", "preopen", "test"):
        return result
    if row.get("state") != "live":
        return failure
    result["instruments"].append({
        "symbol": pair, "native_symbol": pair, "exchange_symbol": pair, "exchange": "OKX",
        "base": base, "quote": quote, "type": "cryptocurrency", "market": "crypto", "active": True,
    })
    return result


def get_quote(symbol: str, *, config: OKXConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a top-of-book ticker snapshot for ``symbol``."""
    cfg = config or load_config()
    market = _market_client(cfg)
    clean = symbol.strip().upper()
    resp = _safe_call(market, "get_ticker", instId=clean)
    rows = _extract_data(resp)
    error = _business_error(resp)
    if (error or len(rows) != 1 or rows[0].get("instId") != clean
            or not valid_price(rows[0].get("last"))):
        return {"status": "error", "error": error or "Invalid OKX ticker", "symbol": clean, "quote": {}}
    if not valid_ticker_time(rows[0].get("ts")):
        return {"status": "error", "symbol": clean, "quote": {},
                "error": "OKX needs a ticker timestamp within the past day. Check the clock and refresh."}
    payload = _quote_to_dict(rows[0])
    if not valid_spot_quote(payload):
        return {"status": "error", "error": "Inconsistent OKX ticker. Refresh the quote.", "symbol": clean, "quote": {}}
    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "symbol": clean,
        "quote": payload,
    }


#: Canonical period token → OKX ``bar`` parameter.
_BAR_MAP = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1H", "1H": "1H", "4h": "4H", "4H": "4H",
    "1d": "1D", "1D": "1D", "1w": "1W", "1W": "1W", "1M": "1M",
}


def get_historical_bars(
    symbol: str,
    *,
    config: OKXConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical OHLCV candlesticks for ``symbol`` (``period`` canonical)."""
    cfg = config or load_config()
    clean = symbol.strip().upper()
    bar = _BAR_MAP.get(period.strip())
    if not bar or int(limit) < 1:
        return {"status": "error", "error": "Unsupported OKX period or limit", "bars": []}
    market = _market_client(cfg)
    resp = _safe_call(market, "get_candlesticks", instId=clean, bar=bar, limit=str(int(limit)))
    if not isinstance(resp, Mapping) or str(resp.get("code")) != "0" or not isinstance(resp.get("data"), list):
        return {"status": "error", "error": "Check the OKX candle response and retry.", "bars": []}
    try:
        bars = [_candle_to_dict(item) for item in resp["data"]]
        bars.sort(key=lambda row: int(row["time"]))
    except (ValueError, InvalidOperation):
        return {"status": "error", "error": "Invalid OKX candle fields. Refresh the history.", "bars": []}
    if not valid_bars(bars, period=bar, offset_hours=8):
        return {"status": "error", "error": "Missing or invalid OKX candles", "bars": []}
    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "symbol": clean,
        "period": period,
        "bar": bar,
        "requested_limit": int(limit), "returned_count": len(bars),
        "bars": bars,
    }


# ---------------------------------------------------------------------------
# Order placement
# ---------------------------------------------------------------------------


def place_order(
    config: OKXConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | str | None = None,
    notional: float | str | None = None,
    order_type: str = "market",
    limit_price: float | str | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Place a spot order on the configured OKX account.

    The demo-vs-live target is selected entirely by the configured profile flag
    (``"1"`` demo, ``"0"`` live); this connector merely executes against whatever
    environment the flag selects.

    Args:
        config: Resolved connector config; loaded from disk when ``None``.
        symbol: Instrument id, e.g. ``"BTC-USDT"`` (uppercased before sending).
        side: ``"buy"`` or ``"sell"``.
        quantity: Base-currency size. Exactly one of ``quantity``/``notional``.
        notional: Quote-currency amount (market orders only). Exactly one of
            ``quantity``/``notional``.
        order_type: ``"market"`` or ``"limit"``. Limit orders require
            ``limit_price`` and must be sized with ``quantity``.
        limit_price: Limit price (required and only used for limit orders).
        time_in_force: Explicit gtc, ioc or fok mapped through ordType for limits.

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "side", "profile",
        ...}``. On any validation or broker error a fail-closed
        ``{"status": "error", "error": ...}`` payload (no order is sent unless
        every precondition passes).
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    clean_side = str(side or "").strip().lower()
    if clean_side not in ("buy", "sell"):
        return _order_error(cfg, "side must be 'buy' or 'sell'", symbol=symbol, side=side)

    clean_type = str(order_type or "").strip().lower()
    if clean_type not in ("market", "limit"):
        return _order_error(cfg, "order_type must be 'market' or 'limit'", symbol=symbol, side=clean_side)

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return _order_error(cfg, "symbol is required", symbol=symbol, side=clean_side)

    has_qty = quantity is not None
    has_notional = notional is not None
    if has_qty == has_notional:
        return _order_error(
            cfg, "exactly one of quantity or notional is required", symbol=clean_symbol, side=clean_side
        )

    error = order_terms_error("okx", "paper" if cfg.is_demo else "live", order_type, limit_price, time_in_force)
    if error:
        return _order_error(cfg, error, symbol=symbol, side=clean_side)

    if not valid_price(quantity if has_qty else notional):
        return _order_error(cfg, "Provide a positive finite size")

    # Limit orders are priced and always sized in base currency.
    if clean_type == "limit":
        if limit_price is None:
            return _order_error(cfg, "limit order requires limit_price", symbol=clean_symbol, side=clean_side)
        if not has_qty:
            return _order_error(
                cfg, "limit order must be sized with quantity (base size)", symbol=clean_symbol, side=clean_side
            )

    missing = _missing_fields(cfg)
    if missing:
        return _order_error(
            cfg, f"OKX connector not configured: missing {', '.join(missing)}.", symbol=clean_symbol, side=clean_side
        )

    if cfg.is_demo and not _pin_matches(cfg):
        return _order_error(cfg, "Check the configured OKX demo UID before submitting.")
    # Build the OKX request. Spot trading uses tdMode="cash".
    params: dict[str, Any] = {
        "instId": clean_symbol,
        "tdMode": "cash",
        "side": clean_side,
        "ordType": clean_type,
    }
    if has_qty:
        params["sz"] = str(quantity)
        if clean_type == "market":
            params["tgtCcy"] = "base_ccy"
    else:
        # Market order sized by quote-currency notional: OKX expects the quote
        # amount in ``sz`` plus ``tgtCcy="quote_ccy"`` so it is not mistaken for
        # a base-currency size. (notional is only reachable for market orders
        # here: limit orders reject above unless quantity is supplied.)
        params["sz"] = str(notional)
        params["tgtCcy"] = "quote_ccy"
    if clean_type == "limit":
        tif = time_in_force.strip().lower()
        params["ordType"] = "limit" if tif == "gtc" else tif
        params["px"] = str(limit_price)

    try:
        trade = _trade_client(cfg)
        # Call the SDK directly (NOT via _safe_call): a write must fail closed on
        # any signature drift, never silently re-invoke with stripped arguments.
        resp = trade.place_order(**params)
    except OKXDependencyError as exc:
        return _order_error(cfg, str(exc), symbol=clean_symbol, side=clean_side)
    except Exception as exc:  # noqa: BLE001 - broker/network failures fail closed
        return _order_error(cfg, str(exc), symbol=clean_symbol, side=clean_side)

    return _order_result(
        cfg,
        resp,
        symbol=clean_symbol,
        side=clean_side,
        order_type=clean_type,
        time_in_force=tif if clean_type == "limit" else None,
    )


def cancel_order(
    config: OKXConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel a resting order on the configured OKX account.

    Args:
        config: Resolved connector config; loaded from disk when ``None``.
        order_id: OKX order id (``ordId``) to cancel.
        symbol: Instrument id of the order. OKX requires ``instId`` to cancel,
            so this is mandatory; ``None`` fails closed.

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "profile", ...}``.
        On any validation or broker error a fail-closed
        ``{"status": "error", "error": ...}`` payload.
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    clean_id = str(order_id or "").strip()
    if not clean_id:
        return _order_error(cfg, "OKX cancel requires order_id", symbol=symbol)

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return _order_error(cfg, "OKX cancel requires symbol", order_id=clean_id)

    missing = _missing_fields(cfg)
    if missing:
        return _order_error(
            cfg, f"OKX connector not configured: missing {', '.join(missing)}.", symbol=clean_symbol, order_id=clean_id
        )

    if not _pin_matches(cfg):
        return _order_error(cfg, "Verify the configured OKX UID before cancelling.")
    try:
        trade = _trade_client(cfg)
        # Direct SDK call (not _safe_call): writes must fail closed, not retry stripped.
        resp = trade.cancel_order(instId=clean_symbol, ordId=clean_id)
    except OKXDependencyError as exc:
        return _order_error(cfg, str(exc), symbol=clean_symbol, order_id=clean_id)
    except Exception:
        return _order_error(cfg, "Check the OKX order before retrying.", symbol=clean_symbol,
                            order_id=clean_id, cancel_state="unknown")

    result = _order_result(cfg, resp, symbol=clean_symbol, action="cancel", requested_order_id=clean_id)
    if result["status"] == "ok":
        return {**result, "cancel_state": "requested", "cancellation_confirmed": False}
    return {**result, "cancel_state": "unknown"}


def _order_error(cfg: OKXConfig, message: str, **extra: Any) -> dict[str, Any]:
    """Build a fail-closed error payload carrying profile/guard context."""
    payload: dict[str, Any] = {
        "status": "error",
        "error": message,
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
    }
    for key, value in extra.items():
        if value is not None:
            payload[key] = value
    return payload


def _order_result(cfg: OKXConfig, resp: Any, *, symbol: str, **extra: Any) -> dict[str, Any]:
    """Interpret an OKX order/cancel response, failing closed on any non-zero code.

    Success requires both the outer ``code == "0"`` and the first data row's
    ``sCode == "0"``; otherwise the row's ``sMsg`` (or a generic message) is
    surfaced as an error.
    """
    rows = _extract_data(resp)
    if _business_error(resp) or len(rows) != 1:
        message = _resp_message(resp) or "OKX returned no unique order result. Check open orders."
        return _order_error(cfg, message, symbol=symbol, **extra)

    row = rows[0]
    s_code = str(_first(row, ("sCode",)) or "")
    if s_code != "0":
        message = str(_first(row, ("sMsg",)) or _resp_message(resp) or f"OKX rejected order (sCode={s_code or '?'})")
        return _order_error(cfg, message, symbol=symbol, **extra)

    order_id = row.get("ordId")
    if (not isinstance(order_id, str) or not order_id.strip()
            or (extra.get("requested_order_id") and order_id != extra["requested_order_id"])):
        return _order_error(cfg, "Missing or mismatched OKX order ID. Check open orders.", symbol=symbol, **extra)
    result: dict[str, Any] = {
        "status": "ok",
        "order_id": order_id,
        "symbol": symbol,
        "profile": cfg.profile,
        "is_demo": cfg.is_demo,
        "paper_guard": "header_flag",
        "client_order_id": _first(row, ("clOrdId",)),
    }
    for key, value in extra.items():
        result[key] = value
    return result


def _resp_message(resp: Any) -> str:
    """Pull a top-level OKX error message (``msg``) when present."""
    if isinstance(resp, Mapping):
        return str(resp.get("msg") or "")
    return ""


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_okx() -> ModuleType:
    try:
        import okx  # type: ignore
    except ModuleNotFoundError as exc:
        raise OKXDependencyError("python-okx is not installed; run `pip install python-okx`.") from exc
    return okx


def _bound_client(client, cfg: OKXConfig, *, public: bool = False):
    """Check the final SDK request before HTTPX hands it to the transport."""
    import httpx

    origin = httpx.URL(cfg.host)
    if (cfg.profile not in PROFILE_ENVIRONMENTS or origin.scheme != "https" or not origin.host
            or origin.userinfo or origin.path != "/" or origin.query or origin.fragment):
        raise OKXConfigError("Check the OKX profile and configured HTTPS origin.")

    def check(request):
        url = request.url
        if (url.scheme != origin.scheme or url.netloc != origin.netloc or url.userinfo
                or request.headers.get("x-simulated-trading") != cfg.flag):
            raise OKXConfigError("OKX environment mismatch. Check the profile and SDK version.")
        if public and any(name.startswith("ok-access-") for name in request.headers):
            raise OKXConfigError("OKX public market requests must be unsigned. Check the SDK version.")

    client.event_hooks["request"].append(check)
    return client


def _account_client(cfg: OKXConfig):
    _require_okx()
    from okx.Account import AccountAPI  # type: ignore

    return _bound_client(AccountAPI(cfg.api_key, cfg.api_secret, cfg.passphrase, flag=cfg.flag, domain=cfg.host), cfg)


def _trade_client(cfg: OKXConfig):
    _require_okx()
    from okx.Trade import TradeAPI  # type: ignore

    return _bound_client(TradeAPI(cfg.api_key, cfg.api_secret, cfg.passphrase, flag=cfg.flag, domain=cfg.host), cfg)


def _market_client(cfg: OKXConfig):
    _require_okx()
    from okx.MarketData import MarketAPI  # type: ignore

    return _bound_client(MarketAPI(flag=cfg.flag, domain=cfg.host), cfg, public=True)


def _missing_fields(cfg: OKXConfig) -> list[str]:
    missing = []
    if not cfg.api_key:
        missing.append("api_key")
    if not cfg.api_secret:
        missing.append("api_secret")
    if not cfg.passphrase:
        missing.append("passphrase")
    return missing


def _public_config(cfg: OKXConfig) -> dict[str, Any]:
    """Config snapshot with secrets redacted."""
    data = asdict(cfg)
    data.pop("expected_uid", None)
    if data.get("api_secret"):
        data["api_secret"] = "***redacted***"
    if data.get("passphrase"):
        data["passphrase"] = "***redacted***"
    if data.get("api_key"):
        data["api_key"] = "***redacted***"
    data["flag"] = cfg.flag
    data["is_demo"] = cfg.is_demo
    return data


# ---------------------------------------------------------------------------
# Defensive field extraction (python-okx returns ``{"code":"0","data":[...]}``)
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


def _finite(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _business_error(resp: Any) -> str | None:
    """Return the OKX business error string, or None when the call succeeded.

    The mandate gate fails closed only on an explicit error, so a non-zero
    business code must never be flattened into an empty data list on the
    position/balance reads (#1207 Phase 0).
    """
    if not isinstance(resp, Mapping):
        return "Missing OKX response"
    if str(resp.get("code")) != "0":
        return f"code={resp.get('code')}"
    if not isinstance(resp.get("data"), list) or any(not isinstance(item, Mapping) for item in resp["data"]):
        return "Malformed OKX response"
    return None


def _extract_data(resp: Any) -> list[Any]:
    """Return the ``data`` list from an OKX response, or ``[]`` defensively.

    python-okx returns a dict shaped ``{"code": "0", "data": [...]}`` on success.
    Anything else (a non-zero code, a non-dict, a missing/non-list ``data``) is
    treated as empty rather than raising, matching the reference connectors'
    defensive extraction posture.
    """
    if isinstance(resp, Mapping):
        if str(resp.get("code")) != "0":
            return []
        data = resp.get("data")
        return list(data) if isinstance(data, (list, tuple)) else []
    return _as_iter(resp)


def _balance_detail_to_dict(item: Any) -> dict[str, Any]:
    return {
        "currency": _first(item, ("ccy",)),
        "equity": _first(item, ("eq",)),
        "equity_usd": _first(item, ("eqUsd",)),
        "available": _first(item, ("availBal",)),
        "cash_balance": _first(item, ("cashBal",)),
        "frozen": _first(item, ("frozenBal",)),
    }


def _position_to_dict(item: Any) -> dict[str, Any]:
    return {
        "symbol": _first(item, ("instId",)),
        "side": str(_first(item, ("posSide",)) or ""),
        "quantity": _first(item, ("pos",)),
        "average_cost": _first(item, ("avgPx",)),
        "unrealized_pnl": _first(item, ("upl",)),
        "margin_mode": _first(item, ("mgnMode",)),
        "leverage": _first(item, ("lever",)),
    }


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "symbol": _first(item, ("instId",)),
        "order_id": str(_first(item, ("ordId",)) or ""),
        "client_order_id": _first(item, ("clOrdId",)),
        "price": _first(item, ("px",)),
        "quantity": _first(item, ("sz",)),
        "order_type": _first(item, ("ordType",)),
        "instrument_type": item.get("instType"),
        "trade_mode": item.get("tdMode"),
        "side": str(_first(item, ("side",)) or ""),
        "status": str(_first(item, ("state",)) or ""),
        "filled_qty": _first(item, ("fillSz",)),
        "avg_fill_price": _first(item, ("avgPx",)),
        "acc_filled_qty": _first(item, ("accFillSz",)),
    }


def _fill_to_dict(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "symbol": item["instId"], "instrument_type": item["instType"],
        "order_id": item["ordId"], "trade_id": item["tradeId"], "bill_id": item["billId"],
        "fill_price": item["fillPx"], "fill_qty": item["fillSz"], "side": item["side"],
        "fee": item.get("fee"), "fee_currency": item.get("feeCcy"),
        "time": item["fillTime"], "record_time": item.get("ts"),
    }


def _quote_to_dict(item: Any) -> dict[str, Any]:
    return {
        "last": _first(item, ("last",)),
        "ask": _first(item, ("askPx",)),
        "ask_size": _first(item, ("askSz",)),
        "bid": _first(item, ("bidPx",)),
        "bid_size": _first(item, ("bidSz",)),
        "open_24h": _first(item, ("open24h",)),
        "high_24h": _first(item, ("high24h",)),
        "low_24h": _first(item, ("low24h",)),
        "volume_24h": _first(item, ("vol24h",)),
        "time": str(_first(item, ("ts",)) or ""),
    }


def _candle_to_dict(item: Any) -> dict[str, Any]:
    """Read OHLCV without guessing settlement from a truncated volume field."""
    if not isinstance(item, (list, tuple)) or not 6 <= len(item) <= 9:
        raise ValueError("Unexpected OKX candle size")
    complete = len(item) == 9
    if complete:
        if item[8] not in ("0", "1"):
            raise ValueError("Invalid OKX confirmation flag")
        for amount in item[6:8]:
            if not isinstance(amount, str) or not math.isfinite(float(amount)) or Decimal(amount) < 0:
                raise ValueError("Invalid OKX currency volume")
    return {
        "time": str(item[0]),
        "open": item[1],
        "high": item[2],
        "low": item[3],
        "close": item[4],
        "volume": item[5],
        "volume_ccy": item[6] if complete else None,
        "confirm": item[8] if complete else None,
    }


def _safe_call(obj: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    """Keep read filters intact when the SDK method is absent or incompatible."""
    fn = getattr(obj, name, None)
    if not callable(fn):
        return None
    try:
        return fn(*args, **kwargs)
    except TypeError:
        return None
