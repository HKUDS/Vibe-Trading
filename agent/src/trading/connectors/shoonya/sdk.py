"""Read-only + order Shoonya (Finvasia) connector via ``NorenRestApiPy`` SDK.

Wraps the Shoonya/NorenApi client for account, positions, orders, quotes, and
historical data. Supports NSE/BSE equities and F&O (NIFTY/BANKNIFTY options).

Authentication: Shoonya uses a TOTP-based login flow. The user must provide:
- user_id: Shoonya login ID
- password: Login password
- vendor_code: API vendor code (from Shoonya dashboard)
- api_secret: API secret key
- totp_secret: TOTP secret for 2FA (base32 encoded)

Paper-vs-live: Shoonya has no sandbox. Paper mode uses the same API for market
data reads but simulates orders locally.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
from importlib.util import module_from_spec
from types import SimpleNamespace
from hashlib import sha256
from threading import Lock
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.trading.local_orders import LocalOrders
from src.trading.connectors.shoonya.directory import (
    resolve_equities as resolve_equities,
    search_instruments as search_instruments,
)
from src.trading.connectors._book_reads import day_fills, numeric, order_state

CONFIG_FILENAME = "shoonya.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

SHOONYA_API_URL = "https://api.shoonya.com/NorenWClientTP"

#: Returned by order methods when a non-paper config reaches them. Shoonya
#: exposes no runtime paper/live discriminator (TOTP login reaches the same real
#: account), so — following the Longbridge precedent — the connector is
#: structurally capped at paper and never opens a live order path.
_local = LocalOrders("shoonya")
simulated_orders = _local.simulated_orders

_PAPER_ONLY_ERROR = (
    "Shoonya connector is paper-only: it exposes no runtime paper/live "
    "discriminator, so live order placement is not supported. Use a "
    "shoonya-paper-* profile."
)


class ShoonyaDependencyError(RuntimeError):
    """Raised when ``NorenRestApiPy`` is not installed."""


class ShoonyaConfigError(RuntimeError):
    """Raised when config is missing or invalid."""


# ---------------------------------------------------------------------------
# NSE exchange codes for Shoonya
# ---------------------------------------------------------------------------

class ShoonyaExchange:
    NSE = "NSE"
    NFO = "NFO"      # NSE F&O
    BSE = "BSE"
    BFO = "BFO"      # BSE F&O
    CDS = "CDS"      # Currency
    MCX = "MCX"      # Commodity


@dataclass(frozen=True)
class ShoonyaConfig:
    """Shoonya connector connection settings."""

    user_id: str = ""
    password: str = ""
    vendor_code: str = ""
    api_secret: str = ""
    totp_secret: str = ""
    profile: str = "paper"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "ShoonyaConfig":
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise ShoonyaConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        return cls(
            user_id=str(payload.get("user_id") or "").strip(),
            password=str(payload.get("password") or "").strip(),
            vendor_code=str(payload.get("vendor_code") or "").strip(),
            api_secret=str(payload.get("api_secret") or "").strip(),
            totp_secret=str(payload.get("totp_secret") or "").strip(),
            profile=profile,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(self, **kw: Any) -> "ShoonyaConfig":
        payload = asdict(self)
        for key in ("user_id", "password", "vendor_code", "api_secret", "totp_secret", "profile"):
            if kw.get(key) is not None:
                payload[key] = kw[key]
        return ShoonyaConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        return self.environment == "paper"


_OVERRIDE_KEYS = ("user_id", "password", "vendor_code", "api_secret", "totp_secret", "profile")

#: Canonical period token → Noren interval (minutes as str, or ``D`` for daily).
#: ``1H``/``4H``/``1D`` alias the lowercase forms; ``1w``/``1M`` are unsupported.
_INTERVAL_MAP = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "1H": "60",
    "4h": "240",
    "4H": "240",
    "1d": "D",
    "1D": "D",
}


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "ShoonyaConfig":
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = ShoonyaConfig.from_mapping(base)
    clean = {
        k: v for k, v in dict(overrides or {}).items()
        if k in _OVERRIDE_KEYS and v not in (None, "")
    }
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> ShoonyaConfig:
    path = config_path()
    if not path.exists():
        return ShoonyaConfig()
    try:
        return ShoonyaConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ShoonyaConfigError(f"invalid Shoonya config at {path}: {exc}") from exc


def save_config(config: ShoonyaConfig) -> Path:
    return save_private_config(config_path(), config)


def shoonya_available() -> bool:
    """Check the loader's SDK and saved account configuration.

    Returns:
        Whether the required imports and local credential fields exist.
    """
    return _installed() and not _missing_fields(load_config())


def _installed() -> bool:
    try:
        _require_shoonya()
        return True
    except ShoonyaDependencyError:
        return False


# ---------------------------------------------------------------------------
# Five read operations + order placement
# ---------------------------------------------------------------------------


def check_status(config: ShoonyaConfig | None = None) -> dict[str, Any]:
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "NorenRestApiPy", "installed": _installed()},
        "paper_guard": "simulated_locally",
        "host": SHOONYA_API_URL,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Shoonya connector not configured: missing {', '.join(missing)}."
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = (
            "Optional dependency missing: install with "
            "`pip install NorenRestApiPy==0.0.22 pyotp websocket-client` or from "
            "https://github.com/Shoonya-Dev/ShoonyaApi-py"
        )
        return report

    report["connection_state"] = "setup_checked"
    return report


def get_account_snapshot(config: ShoonyaConfig | None = None) -> dict[str, Any]:
    cfg = config or load_config()
    api = _login(cfg)
    try:
        limits = api.get_limits()
    except Exception:
        return _invalid(cfg, api, "fund limits")

    if not _matches(limits, cfg) or not numeric(limits.get("cash")):
        return _invalid(cfg, api, "fund limits")

    account = {"currency": "INR", "cash": limits["cash"]}
    for field, key in (("margin_available", "marginavailable"), ("margin_used", "marginused"),
                       ("collateral", "collateral"), ("payin", "payin")):
        value = limits.get(key)
        if value not in (None, "") and not numeric(value):
            return _invalid(cfg, api, "fund limits")
        account[field] = None if value == "" else value
    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "host": SHOONYA_API_URL,
        "account": account,
    }


def get_positions(config: ShoonyaConfig | None = None) -> dict[str, Any]:
    cfg = config or load_config()
    api = _login(cfg)
    try:
        positions = api.get_positions()
    except Exception:
        return _invalid(cfg, api, "positions")

    rows = []
    if not isinstance(positions, list):
        return _invalid(cfg, api, "positions")
    try:
        for item in positions:
            if (not _matches(item, cfg) or not isinstance(item.get("tsym"), str) or not item["tsym"].strip()
                    or not numeric(item.get("netqty"), whole=True)):
                return _invalid(cfg, api, "positions")
            rows.append({
                "symbol": item["tsym"],
                "exchange": item.get("exch", ""),
                "product_type": item.get("prd", ""),
                "quantity": int(float(item["netqty"])),
                "average_cost": _optional(item, "netavgprc"),
                "ltp": _optional(item, "lp"),
                "unrealized_pnl": _optional(item, "urmtom"),
                "realized_pnl": _optional(item, "rpnl"),
                "day_buy_qty": _optional(item, "daybuyqty", whole=True),
                "day_sell_qty": _optional(item, "daysellqty", whole=True),
            })
    except ValueError:
        return _invalid(cfg, api, "positions")

    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "positions": rows,
    }


def get_open_orders(
    config: ShoonyaConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    cfg = config or load_config()
    api = _login(cfg)
    try:
        orders = api.get_order_book()
    except Exception:
        return _invalid(cfg, api, "orders")

    open_orders = []
    all_orders = []
    if not isinstance(orders, list):
        return _invalid(cfg, api, "orders")
    seen = set()
    for item in orders:
        if (not _matches(item, cfg) or not all(isinstance(item.get(k), str) and item[k].strip()
                                               for k in ("norenordno", "tsym"))
                or item["norenordno"] in seen or item.get("trantype") not in ("B", "S")
                or not numeric(item.get("qty"), whole=True)):
            return _invalid(cfg, api, "orders")
        seen.add(item["norenordno"])
        status = order_state(item.get("status"))
        try:
            order_dict = _order_to_dict(item)
        except ValueError:
            return _invalid(cfg, api, "orders")
        qty, filled = order_dict["quantity"], order_dict["filled_qty"]
        if (status is None or qty <= 0 or (filled is not None and not 0 <= filled <= qty)
                or (status == "filled" and filled != qty) or (include_executions and filled is None)):
            return _invalid(cfg, api, "orders")
        if status == "open":
            open_orders.append(order_dict)
        all_orders.append(order_dict)
    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "open_orders": open_orders,
        "execution_scope": "shoonya_today",
    }
    if include_executions:
        try:
            trades = api.get_trade_book()
        except Exception:
            return _invalid(cfg, api, "trades")
        if not isinstance(trades, list) or any(
            not _matches(row, cfg) or row.get("trantype") not in ("B", "S") for row in trades
        ):
            return _invalid(cfg, api, "trades")
        executions = day_fills(all_orders, [
            dict(order_id=row.get("norenordno"), trade_id=row.get("flid"),
                 exchange=row.get("exch"), symbol=row.get("tsym"),
                 side="buy" if row["trantype"] == "B" else "sell",
                 quantity=row.get("flqty"), price=row.get("flprc"), filled_at=row.get("fltm"))
            for row in trades
        ])
        if executions is None:
            return _invalid(cfg, api, "trades")
        result["executions"] = executions
    return result


def get_quote(
    symbol: str,
    *,
    config: ShoonyaConfig | None = None,
    exchange: str = "NSE",
) -> dict[str, Any]:
    """Fetch quote for a symbol.

    Supply the instrument token for the selected exchange.
    """
    cfg = config or load_config()
    api = _login(cfg)

    clean = symbol.strip().upper()
    try:
        quote = api.get_quotes(exchange=exchange, token=clean)
    except Exception:
        return {**_invalid(cfg, api, "quote"), "symbol": clean}

    try:
        if (not _matches(quote, cfg) or str(quote.get("token", clean)) != clean
                or quote.get("exch", exchange) != exchange or not numeric(quote.get("lp"))
                or float(quote["lp"]) <= 0):
            raise ValueError
        fields = {
            "ltp": float(quote["lp"]),
            "open": _optional(quote, "o"),
            "high": _optional(quote, "h"),
            "low": _optional(quote, "l"),
            "close": _optional(quote, "c"),
            "volume": _optional(quote, "v", whole=True),
            "bid": _optional(quote, "bp1"),
            "ask": _optional(quote, "sp1"),
        }
        if any(value is not None and value < 0 for value in fields.values()):
            raise ValueError
    except ValueError:
        return {**_invalid(cfg, api, "quote"), "symbol": clean}
    return {"status": "ok", "symbol": clean, "exchange": exchange, "quote": fields}


def _bar_time(value):
    """Normalize Noren's exchange-local wall clock or epoch seconds for ordering."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    if numeric(value, whole=True) and 0 < float(value) < 10**10:
        return int(float(value))
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y", "%d-%b-%Y",
                "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            stamp = datetime.strptime(str(value), fmt)
        except ValueError:
            continue
        return int(stamp.replace(tzinfo=ZoneInfo("Asia/Kolkata")).timestamp())
    raise ValueError("Unknown Shoonya bar time")


def get_historical_bars(
    symbol: str,
    *,
    config: ShoonyaConfig | None = None,
    exchange: str = "NSE",
    period: str = "1d",
    limit: int = 90,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Fetch historical OHLCV bars.

    Args:
        symbol: Native daily trading symbol or intraday exchange token.
        config: Optional connection settings.
        exchange: Selected exchange.
        period: Bar interval.
        limit: Maximum returned bars.
        start_date: Optional first exchange date, paired with end_date.
        end_date: Optional inclusive last exchange date.

    Returns:
        A history envelope or a read error.

    Raises:
        ShoonyaConfigError: Login failed.
    """
    cfg = config or load_config()

    clean = symbol.strip().upper()
    from datetime import datetime, timedelta, timezone

    end = datetime.now(timezone.utc)
    if start_date is not None or end_date is not None:
        from zoneinfo import ZoneInfo

        zone = ZoneInfo("Asia/Kolkata")
        try:
            start = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=zone)
            end = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=zone) + timedelta(days=1, seconds=-1)
            if end < start:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "Provide ordered YYYY-MM-DD dates.", "symbol": clean}
    elif period in ("1m", "5m", "15m", "30m"):
        start = end - timedelta(days=5)
    else:
        start = end - timedelta(days=min(limit * 2, 365))

    # Noren TP series minutes: 1/3/5/10/15/30/60/120/240; daily via get_daily_price_series.
    # Reject unknown (incl. 1w/1M) instead of silently substituting daily bars.
    interval = _INTERVAL_MAP.get(period.strip())
    if interval is None:
        return {
            "status": "error",
            "error": (
                f"unsupported period: {period!r}; "
                f"supported: {sorted(_INTERVAL_MAP)}"
            ),
            "symbol": clean,
        }

    api = _login(cfg)
    try:
        if interval == "D":
            data = api.get_daily_price_series(
                exchange=exchange,
                tradingsymbol=clean,
                startdate=int(start.timestamp()),
                enddate=int(end.timestamp()),
            )
        else:
            data = api.get_time_price_series(
                exchange=exchange,
                token=clean,
                starttime=int(start.timestamp()),
                endtime=int(end.timestamp()),
                interval=interval,
            )
    except Exception:
        return {**_invalid(cfg, api, "history"), "symbol": clean}

    bars = {}
    try:
        if not isinstance(data, list):
            raise ValueError
        for item in data:
            if interval == "D" and isinstance(item, str):
                item = json.loads(item)
            if not _matches(item, cfg):
                raise ValueError
            stamp = _bar_time(item.get("ssboe") or item.get("time"))
            if stamp in bars:
                raise ValueError
            values = [item.get("int" + k, item.get(k)) for k in "ohlc"]
            # TPSeries v is cumulative. Only intv belongs to this interval.
            values.append(item.get("intv", item.get("v") if interval == "D" else None))
            if not all(numeric(v) for v in values) or not numeric(values[-1], whole=True):
                raise ValueError
            opening, high, low, close, volume = map(float, values)
            if interval != "D" and opening == high == low == close == volume == 0:
                continue
            if not (0 < low <= min(opening, close) <= max(opening, close) <= high and volume >= 0):
                raise ValueError
            bars[stamp] = {
                "time": stamp, "open": opening, "high": high, "low": low,
                "close": close, "volume": int(volume),
            }
    except (ValueError, OverflowError, OSError):
        return {**_invalid(cfg, api, "history"), "symbol": clean}

    return {
        "status": "ok",
        "symbol": clean,
        "exchange": exchange,
        "period": period,
        "bars": [bars[t] for t in sorted(bars)[-limit:]],
    }


def place_order(
    config: ShoonyaConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    exchange: str = "NSE",
    product_type: str = "I",
) -> dict[str, Any]:
    """Place a PAPER-ONLY order on Shoonya (simulated locally).

    Shoonya exposes no runtime paper/live discriminator, so this connector is
    structurally capped at paper: the very first check refuses any config whose
    ``environment`` is not ``paper``. There is therefore no live order path
    here, by design. Paper orders are simulated locally — Shoonya has no sandbox.

    Args:
        symbol: Trading symbol.
        side: ``buy`` or ``sell``.
        quantity: Number of shares/lots.
        order_type: ``market`` or ``limit``.
        exchange: NSE, NFO, BSE, BFO, MCX, CDS.
        product_type: I (intraday), C (delivery/CNC), M (margin).
    """
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return {"status": "error", "error": "symbol is required"}

    side_token = str(side or "").strip().upper()
    side_map = {"BUY": "B", "SELL": "S", "B": "B", "S": "S"}
    if side_token not in side_map:
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}
    side_token = "BUY" if side_map[side_token] == "B" else "SELL"

    type_map = {"MARKET": "MKT", "LIMIT": "LMT", "MKT": "MKT", "LMT": "LMT"}
    type_token = str(order_type or "").strip().upper()
    if type_token not in type_map:
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}
    price_type = type_map[type_token]

    try:
        amount = Decimal(str(quantity))
        valid_quantity = amount.is_finite() and amount >= 1 and amount == amount.to_integral_value()
    except (InvalidOperation, ValueError):
        valid_quantity = False
    if not valid_quantity:
        return {"status": "error", "error": "quantity must be a positive whole number of shares"}

    kind = "limit" if price_type == "LMT" else "market"
    return _local.place(
        cfg, symbol=clean_symbol, side=side_token.lower(), quantity=int(amount), notional=notional,
        order_type=kind, limit_price=limit_price, time_in_force=time_in_force,
        exchange=exchange, product_type=product_type,
    )


def cancel_order(
    config: ShoonyaConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    return _local.cancel(cfg, order_id, symbol)


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------

# Keep only the latest authenticated identity per user and profile.
_api_cache: dict[tuple[str, str], tuple[bytes, Any]] = {}
_cache_lock = Lock()


def _matches(row, cfg):
    return (
        isinstance(row, dict) and row.get("stat", "Ok") == "Ok"
        and all(row[key] == cfg.user_id for key in ("uid", "actid") if key in row)
        and row.get("success", True) is True and row.get("complete", True) is True
        and str(row.get("status", "")).strip().lower() not in ("partial", "incomplete", "failed", "error", "false")
        and not any(row.get(k) for k in (
            "error", "errors", "error_code", "emsg", "partial", "truncated", "has_more", "hasMore",
            "next", "next_cursor", "nextCursor", "nextPageToken", "next_page_token",
        ))
    )


def _optional(row, key, *, whole=False):
    """Preserve unset fields as null and reject corrupt numeric values."""
    value = row.get(key)
    if value in (None, ""):
        return None
    if not numeric(value, whole=whole):
        raise ValueError("Invalid Shoonya number")
    return int(float(value)) if whole else float(value)


def _invalid(cfg, api, book):
    key = (cfg.user_id, cfg.profile)
    with _cache_lock:
        cached = _api_cache.get(key)
        if cached and cached[1] is api:
            del _api_cache[key]
    return {"status": "error", "error": f"Invalid Shoonya {book} response. Check account access and retry."}


def _require_shoonya() -> ModuleType:
    try:
        import NorenRestApiPy.NorenApi as NorenApi  # type: ignore
        import pyotp  # noqa: F401
    except ModuleNotFoundError as exc:
        raise ShoonyaDependencyError(
            "NorenRestApiPy or pyotp is missing; run "
            "`pip install NorenRestApiPy==0.0.22 pyotp websocket-client` or install from "
            "https://github.com/Shoonya-Dev/ShoonyaApi-py"
        ) from exc
    return NorenApi


def _read_client(timeout):
    """Isolate Noren's module-level transport, shared host and debug callback."""
    import requests

    spec = _require_shoonya().__spec__
    if spec is None or spec.loader is None:
        raise ShoonyaDependencyError("Reinstall NorenRestApiPy to enable isolated reads.")
    # The SDK has no per-client session. Leave other clients' globals untouched.
    sdk = module_from_spec(spec)
    spec.loader.exec_module(sdk)
    endpoints = {f"{SHOONYA_API_URL}/{route}" for route in (
        "QuickAuth", "Limits", "PositionBook", "OrderBook", "TradeBook", "GetQuotes", "TPSeries", "EODChartData",
    )}

    def post(url, *, data, headers=None):
        if url not in endpoints:
            raise ValueError("Unexpected Shoonya read endpoint")
        response = requests.post(url, data=data, headers=headers, timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("Invalid Shoonya HTTP response")
        return response

    sdk.requests = SimpleNamespace(post=post)
    sdk.reportmsg = lambda *_: None  # SDK debug output includes credentials and replies.
    return sdk.NorenApi(host=SHOONYA_API_URL, websocket="wss://api.shoonya.com/NorenWSTP/")


def _login(cfg: ShoonyaConfig):
    """Login to Shoonya API with TOTP authentication.

    Reuse requires the same user, profile and credential material.
    """
    missing = _missing_fields(cfg)
    if missing:
        raise ShoonyaConfigError(
            f"Shoonya connector not configured: missing {', '.join(missing)}. "
            "Set them in ~/.vibe-trading/shoonya.json"
        )

    key = (cfg.user_id, cfg.profile)
    fingerprint = sha256(json.dumps([cfg.password, cfg.vendor_code, cfg.api_secret, cfg.totp_secret]).encode()).digest()
    with _cache_lock:
        cached = _api_cache.get(key)
        if cached and cached[0] == fingerprint:
            return cached[1]
        _api_cache.pop(key, None)

    api = _read_client(cfg.timeout)
    import pyotp

    try:
        totp = pyotp.TOTP(cfg.totp_secret).now()

        ret = api.login(
            userid=cfg.user_id,
            password=cfg.password,
            twoFA=totp,
            vendor_code=cfg.vendor_code,
            api_secret=cfg.api_secret,
            imei="vibe-trading",
        )
    except Exception:
        raise ShoonyaConfigError("Shoonya login failed. Check TOTP settings and connectivity.") from None

    if (not _matches(ret, cfg) or ret.get("stat") != "Ok" or ret.get("uid") != cfg.user_id
            or not isinstance(ret.get("susertoken"), str) or not ret["susertoken"].strip()):
        raise ShoonyaConfigError("Shoonya login failed. Check the selected account and credentials.")

    with _cache_lock:
        _api_cache[key] = (fingerprint, api)
    return api


def _missing_fields(cfg: ShoonyaConfig) -> list[str]:
    missing = []
    for field in ("user_id", "password", "vendor_code", "api_secret", "totp_secret"):
        if not getattr(cfg, field):
            missing.append(field)
    return missing


def _public_config(cfg: ShoonyaConfig) -> dict[str, Any]:
    data = asdict(cfg)
    for secret in ("password", "api_secret", "totp_secret"):
        if data.get(secret):
            data[secret] = "***redacted***"
    if data.get("user_id"):
        data["user_id"] = data["user_id"][:2] + "***"
    return data


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": str(item.get("norenordno", "")),
        "symbol": item.get("tsym", ""),
        "exchange": item.get("exch", ""),
        "side": "buy" if item.get("trantype") == "B" else "sell",
        "order_type": str(item.get("prctyp") or "").lower(),
        "quantity": _optional(item, "qty", whole=True),
        "filled_qty": _optional(item, "fillshares", whole=True),
        "price": _optional(item, "prc"),
        "status": item.get("status", ""),
        "product_type": item.get("prd", ""),
    }
