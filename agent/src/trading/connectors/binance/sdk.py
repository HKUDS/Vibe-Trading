"""Binance ccxt connector with host-separated spot profiles.

The live read-only profile may opt into ``market_type="usdm"`` for strict
Shadow Account evidence. USD-M permits only signed account and position reads
against ``fapi.binance.com``; all order and market-data surfaces are rejected.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext
from hashlib import sha256
import json
import math
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Mapping
from urllib.request import getproxies

from src.trading.order_terms import order_terms_error, write_profile_error
from src.config.paths import get_runtime_root
from src.trading.crypto_reads import valid_bars, valid_price, valid_spot_quote, valid_ticker_time
from src.trading.connectors.binance.shaping import (
    as_iter as _as_iter,
    nonzero_balances as _nonzero_balances,
    normalize_symbol,
    obj_get as _obj_get,
    ohlcv_to_dict as _ohlcv_to_dict,
    order_to_dict as _order_to_dict,
    to_float as _to_float,
    trade_to_dict as _trade_to_dict,
)
from src.trading.connectors.binance.usdm import (
    DEFAULT_OBSERVATION_ABSOLUTE_TOLERANCE,
    UsdMObservationError,
    assert_exchange_endpoints,
    read_account_observation,
)

CONFIG_FILENAME = "binance.json"

#: Profiles this connector understands and their default account environment.
PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

DEFAULT_TESTNET_HOST = "https://testnet.binance.vision"
LIVE_HOST = "https://api.binance.com"
USDM_LIVE_HOST = "https://fapi.binance.com"

class BinanceDependencyError(RuntimeError):
    """Raised when the optional ``ccxt`` package is not installed."""


class BinanceConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


@dataclass(frozen=True)
class BinanceConfig:
    """Binance connector connection settings.
    """

    api_key: str = ""
    api_secret: str = ""
    profile: str = "paper"
    market_type: str = "spot"
    observation_absolute_tolerance: float = DEFAULT_OBSERVATION_ABSOLUTE_TOLERANCE
    testnet_host: str = DEFAULT_TESTNET_HOST
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "BinanceConfig":
        """Build a config from a JSON-like mapping, normalizing the profile."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise BinanceConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        market_type = str(payload.get("market_type") or "spot").strip().lower()
        if market_type not in {"spot", "usdm"}:
            raise BinanceConfigError("market_type must be 'spot' or 'usdm'")
        if market_type == "usdm" and profile != "live-readonly":
            raise BinanceConfigError(
                "market_type 'usdm' is available only through the live-readonly profile"
            )
        raw_tolerance = payload.get("observation_absolute_tolerance")
        try:
            tolerance = float(
                raw_tolerance
                if raw_tolerance is not None
                else DEFAULT_OBSERVATION_ABSOLUTE_TOLERANCE
            )
        except (TypeError, ValueError) as exc:
            raise BinanceConfigError(
                "observation_absolute_tolerance must be non-negative and finite"
            ) from exc
        if not math.isfinite(tolerance) or tolerance < 0:
            raise BinanceConfigError(
                "observation_absolute_tolerance must be non-negative and finite"
            )
        return cls(
            api_key=str(payload.get("api_key") or "").strip(),
            api_secret=str(payload.get("api_secret") or "").strip(),
            profile=profile,
            market_type=market_type,
            observation_absolute_tolerance=tolerance,
            testnet_host=str(payload.get("testnet_host") or DEFAULT_TESTNET_HOST).strip(),
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        profile: str | None = None,
        market_type: str | None = None,
        observation_absolute_tolerance: float | None = None,
        testnet_host: str | None = None,
    ) -> "BinanceConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if api_key is not None:
            payload["api_key"] = api_key
        if api_secret is not None:
            payload["api_secret"] = api_secret
        if profile is not None:
            payload["profile"] = profile
        if market_type is not None:
            payload["market_type"] = market_type
        if observation_absolute_tolerance is not None:
            payload["observation_absolute_tolerance"] = observation_absolute_tolerance
        if testnet_host is not None:
            payload["testnet_host"] = testnet_host
        return BinanceConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_testnet(self) -> bool:
        """Return whether this profile targets the testnet host/key."""
        return self.environment == "paper"

    @property
    def host(self) -> str:
        """Return the REST host this profile connects to."""
        if self.market_type == "usdm":
            return USDM_LIVE_HOST
        return self.testnet_host if self.is_testnet else LIVE_HOST


_OVERRIDE_KEYS = (
    "api_key", "api_secret", "profile", "market_type",
    "observation_absolute_tolerance", "testnet_host",
)


def build_config(profile_config: Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> "BinanceConfig":
    """Resolve the effective config: saved file ← profile defaults ← CLI overrides.

    Credentials (``api_key`` / ``api_secret``) come from the saved
    ``~/.vibe-trading/binance.json``; the selected connector profile supplies the
    ``profile`` intent; CLI/tool overrides win last.

    """
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = BinanceConfig.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level Binance config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> BinanceConfig:
    """Load Binance settings from ``~/.vibe-trading/binance.json``."""
    path = config_path()
    if not path.exists():
        return BinanceConfig()
    try:
        return BinanceConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise BinanceConfigError(f"invalid Binance config at {path}: {exc}") from exc


def save_config(config: BinanceConfig) -> Path:
    """Persist Binance settings with owner-only permissions."""
    return save_private_config(config_path(), config)


def ccxt_available() -> bool:
    """Return whether the optional ``ccxt`` library can be imported."""
    try:
        _require_ccxt()
        return True
    except BinanceDependencyError:
        return False


def check_status(config: BinanceConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness, config completeness, and host separation.

    Returns a JSON-serializable health report. Does not place or mutate any
    broker state. The host-allowlist guard asserts that the client's resolved
    host is the testnet host for a paper profile, or ``api.binance.com`` for a
    live profile, so a key/host mismatch fails closed before any read.
    """
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "ccxt", "installed": ccxt_available()},
        "paper_guard": "host_separated",
        "host": cfg.host,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Binance connector not configured: missing {', '.join(missing)}."
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = "Optional dependency missing: install with `pip install ccxt`."
        return report

    try:
        _assert_host(cfg)
    except BinanceConfigError as exc:
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    try:
        snapshot = get_account_snapshot(cfg)
    except Exception as exc:  # noqa: BLE001 - health endpoint reports cleanly
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    account_summary = {
        "profile": cfg.profile,
        "is_testnet": cfg.is_testnet,
    }
    count_field = "positions" if cfg.market_type == "usdm" else "balances"
    account_summary[count_field] = len(snapshot.get(count_field, []))
    report["account"] = account_summary
    report["connection_state"] = "account_checked"
    return report


def _spot_balances(balance, exchange):
    """Check both CCXT's raw spot rows and its per-currency normalization."""
    if not isinstance(balance, Mapping) or not balance:
        raise BinanceConfigError("Missing Binance spot balances.")
    assets = {key: value for key, value in balance.items()
              if key not in {"info", "timestamp", "datetime", "free", "used", "total", "debt"}}
    raw = _obj_get(balance.get("info"), "balances")
    if not isinstance(raw, list) or len(raw) != len(assets):
        raise BinanceConfigError("Incomplete Binance spot balance list.")
    seen = set()
    for row in raw:
        code = _obj_get(row, "asset")
        if not isinstance(code, str) or not code.strip():
            raise BinanceConfigError("Missing Binance asset identity.")
        resolve = getattr(exchange, "safe_currency_code", None)
        asset = resolve(code) if resolve else code
        if asset in seen or asset not in assets:
            raise BinanceConfigError("Ambiguous Binance asset identity. Refresh the spot account.")
        seen.add(asset)
        for key, normalized in (("free", "free"), ("locked", "used")):
            amount = _to_float(row.get(key))
            if (isinstance(row.get(key), bool) or amount is None or not math.isfinite(amount)
                    or amount < 0 or amount != _obj_get(assets[asset], normalized)):
                raise BinanceConfigError("Binance balance differs from the original account response.")
    for asset, detail in assets.items():
        if not isinstance(asset, str) or not asset.strip() or not isinstance(detail, Mapping):
            raise BinanceConfigError("Invalid Binance spot balance.")
        amounts = [detail.get(key) for key in ("free", "used", "total")]
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
               for v in amounts) or not math.isclose(amounts[0] + amounts[1], amounts[2], rel_tol=1e-12):
            raise BinanceConfigError("Binance spot free and locked balances do not reconcile.")
    return _nonzero_balances(balance)


def _spot_identity(cfg, balance, rows):
    """Use Binance's own spot UID, scoped to the selected host."""
    info = balance.get("info")
    uid = _obj_get(info, "uid")
    if (type(uid) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(uid))
            or int(uid) >= 2**63 or _obj_get(info, "accountType") != "SPOT"):
        raise BinanceConfigError("Missing Binance spot UID. Check account access and refresh.")
    canonical = sorted((r["asset"], r["free"], r["used"]) for r in rows)
    return {
        "account_scope": sha256(f"binance:{cfg.host}:{uid}".encode()).hexdigest(),
        "uid_hint": str(uid)[-4:] if len(str(uid)) > 4 else "…",
        "can_trade": _obj_get(info, "canTrade") is True,
        "balance_digest": sha256(json.dumps(canonical).encode()).hexdigest(),
    }


def _matches_live_scope(cfg, scope, digest):
    """Recheck account, trade eligibility and asset quantities at dispatch."""
    if cfg.profile != "live" or cfg.market_type != "spot":
        return False
    try:
        result = get_account_snapshot(cfg)
        return (result["account_scope"] == scope and result["can_trade"] is True
                and result["balance_digest"] == digest)
    except Exception:
        return False


def get_account_snapshot(config: BinanceConfig | None = None) -> dict[str, Any]:
    """Fetch spot balances or a strict USD-M Shadow Account observation.

    Returns the non-zero balances (each with ``free`` / ``used`` / ``total``)
    from ccxt's unified ``fetch_balance``.
    """
    cfg = config or load_config()
    _assert_host(cfg)
    ex = _exchange(cfg)
    if cfg.market_type == "usdm":
        return _get_usdm_observation(cfg, ex)
    balance = _read_with_clock_retry(ex, ex.fetch_balance)
    rows = _spot_balances(balance, ex)
    return {
        **_spot_identity(cfg, balance, rows),
        "status": "ok",
        "profile": cfg.profile,
        "is_testnet": cfg.is_testnet,
        "host": cfg.host,
        "paper_guard": "host_separated",
        "balances": rows,
    }


def get_positions(config: BinanceConfig | None = None) -> dict[str, Any]:
    """Fetch spot holdings or strict USD-M position evidence.

    Binance spot has no positions; holdings are the non-zero balances. On live
    accounts Binance may expose Simple Earn Flexible collateral in the spot
    payload as synthetic ``LD<ASSET>`` balances. When the read-only Simple Earn
    endpoint is available, replace those wrappers with their underlying asset
    and authoritative ``totalAmount`` so portfolio valuation neither misses nor
    double-counts flexible holdings.
    """
    cfg = config or load_config()
    _assert_host(cfg)
    ex = _exchange(cfg)
    if cfg.market_type == "usdm":
        return _get_usdm_observation(cfg, ex)
    balance = _read_with_clock_retry(ex, ex.fetch_balance)
    spot_balances = _spot_balances(balance, ex)
    identity = _spot_identity(cfg, balance, spot_balances)
    earn_rows: list[dict[str, Any]] = []
    earn_wrappers: set[str] = set()
    earn_note: str | None = None
    if not cfg.is_testnet:
        try:
            payload = _read_with_clock_retry(
                ex, lambda: ex.sapi_get_simple_earn_flexible_position({"size": 100})
            )
        except Exception as exc:  # The signed spot account remains usable without Earn permission.
            earn_note = f"Simple Earn Flexible holdings unavailable: {type(exc).__name__}"
        else:
            items = payload.get("rows") if isinstance(payload, Mapping) else None
            if (not isinstance(items, list) or len(items) >= 100
                    or str(payload.get("total", len(items))) != str(len(items))):
                raise BinanceConfigError("Incomplete Binance Simple Earn Flexible book. Check the account.")
            for item in items:
                asset = str(_obj_get(item, "asset", "")).strip().upper()
                quantity = _to_float(_obj_get(item, "totalAmount"))
                if not asset or not valid_price(quantity) or f"LD{asset}" in earn_wrappers:
                    raise BinanceConfigError("Invalid or repeated Binance Simple Earn balance.")
                earn_wrappers.add(f"LD{asset}")
                earn_rows.append(
                    {
                        "symbol": asset,
                        "quantity": quantity,
                        "free": 0.0,
                        "used": quantity,
                        "source": "simple_earn_flexible",
                    }
                )

    rows = [
        {
            "symbol": _obj_get(row, "asset"),
            "quantity": _obj_get(row, "total"),
            "free": _obj_get(row, "free"),
            "used": _obj_get(row, "used"),
            "source": "spot",
        }
        for row in spot_balances
        if str(_obj_get(row, "asset", "")).upper() not in earn_wrappers
    ] + earn_rows
    result = {
        **identity,
        "status": "ok",
        "profile": cfg.profile,
        "is_testnet": cfg.is_testnet,
        "paper_guard": "host_separated",
        "positions": rows,
    }
    if earn_note:
        result["note"] = earn_note
    return result


def _check_spot_cost(row, market):
    # CCXT can derive a cost when quoteQty is missing. An execution
    # receipt needs the exchange amount, including its truncation.
    if not valid_price(row.get("quoteQty")):
        raise BinanceConfigError("Missing or invalid Binance execution quoteQty.")
    amount = Decimal(str(row["quoteQty"]))
    price = Decimal(str(row["price"]))
    size = Decimal(str(row["qty"]))
    with localcontext() as ctx:
        ctx.prec = len(price.as_tuple().digits) + len(size.as_tuple().digits)
        gross = price * size
        if gross == amount:
            return
        # Never use the number of printed decimal places as a tolerance.
        places = (market.get("info") or {}).get("quoteAssetPrecision")
        if type(places) is int and 0 <= places <= 28:
            ctx.prec = max(ctx.prec, gross.adjusted() + places + 1)
            if gross.quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN) == amount:
                return
    raise BinanceConfigError("Binance execution quoteQty disagrees with price and quantity.")


def _spot_records(raw, market, *, fills=False):
    """Validate the raw list before CCXT can normalize a missing reply to []."""
    if not isinstance(raw, list):
        raise BinanceConfigError("Missing Binance spot records. Retry the broker read.")
    seen = set()
    for row in raw:
        if not isinstance(row, Mapping):
            raise BinanceConfigError("Invalid Binance spot record.")
        symbol = row.get("symbol")
        identifier = row.get("id" if fills else "orderId")
        if (not isinstance(symbol, str) or not symbol.strip()
                or (market and symbol != market["id"])
                or not str(identifier).isdigit() or (symbol, str(identifier)) in seen):
            raise BinanceConfigError("Missing, repeated or mismatched Binance spot identity.")
        if fills:
            if not str(row.get("orderId")).isdigit() or not isinstance(row.get("isBuyer"), bool):
                raise BinanceConfigError("Missing Binance execution order or direction.")
            if (type(row.get("time")) is not int or row["time"] <= 0
                    or not valid_price(row.get("qty")) or not valid_price(row.get("price"))):
                raise BinanceConfigError("Invalid Binance execution timestamp, quantity or price.")
            _check_spot_cost(row, market)
            if "commission" in row or "commissionAsset" in row:
                currency = row.get("commissionAsset")
                try:
                    fee = Decimal(str(row.get("commission")))
                except InvalidOperation as exc:
                    raise BinanceConfigError("Invalid Binance execution fee.") from exc
                if not fee.is_finite() or fee < 0 or not isinstance(currency, str) or not currency.strip():
                    raise BinanceConfigError("Invalid Binance execution fee or currency.")
        seen.add((symbol, str(identifier)))
    return raw


def get_open_orders(
    config: BinanceConfig | None = None, *, include_executions: bool = False, symbol: str | None = None,
) -> dict[str, Any]:
    """Read all spot orders or one pair and its latest available fills.

    Args:
        config: Selected spot profile.
        include_executions: Request recent personal trades for the pair.
        symbol: Optional spot pair, required for fills.

    Returns:
        Explicitly scoped open orders and, when requested, recent trades.

    Raises:
        BinanceConfigError: Missing pair for fills or invalid broker data.
    """
    cfg = config or load_config()
    _reject_unsupported_usdm_surface(cfg)
    _assert_host(cfg)
    pair = normalize_symbol(symbol) if symbol is not None else None
    if (include_executions and not pair) or (pair is not None and not re.fullmatch(r"[^/:\s]+/[^/:\s]+", pair)):
        raise BinanceConfigError("Provide a Binance spot symbol such as BTC-USDT for executions.")
    ex = _exchange(cfg)
    ex.load_markets()
    market = ex.market(pair) if pair else None
    if pair and (not market or not market.get("spot") or market.get("symbol") != pair or not market.get("id")):
        raise BinanceConfigError("Select an exact Binance spot pair.")
    params = {"symbol": market["id"]} if market else {}
    raw = _spot_records(_read_with_clock_retry(ex, lambda: ex.privateGetOpenOrders(dict(params))), market)
    orders = ex.parse_orders(raw, market)
    if len(orders) != len(raw) or any(
        not row.get("symbol") or (pair and row["symbol"] != pair)
        or row.get("side") not in {"buy", "sell"} or not row.get("status")
        or not valid_price(row.get("amount")) for row in orders
    ):
        raise BinanceConfigError("Incomplete Binance open orders.")
    result = {
        "status": "ok", "profile": cfg.profile, "is_testnet": cfg.is_testnet,
        "paper_guard": "host_separated", "symbol": pair,
        "open_orders": [_order_to_dict(item) for item in orders],
    }
    if include_executions:
        raw = _spot_records(_read_with_clock_retry(ex, lambda: ex.privateGetMyTrades(dict(params))), market, fills=True)
        trades = ex.parse_trades(raw, market)
        if len(trades) != len(raw) or any(
            row.get("symbol") != pair or row.get("side") not in {"buy", "sell"}
            or not valid_price(row.get("price")) or not valid_price(row.get("amount"))
            for row in trades
        ):
            raise BinanceConfigError("Incomplete Binance spot executions.")
        # CCXT can sort results. Join by trade ID, never by order or position.
        sources = {str(row["id"]): row for row in raw}
        executions = []
        for trade in trades:
            source = sources.pop(str(trade.get("id")), None)
            if (source is None or str(source["orderId"]) != str(trade.get("order"))
                    or trade["side"] != ("buy" if source["isBuyer"] else "sell")
                    or source.get("time") != trade.get("timestamp")
                    or float(source["quoteQty"]) != trade.get("cost")
                    or float(source["qty"]) != trade["amount"] or float(source["price"]) != trade["price"]):
                raise BinanceConfigError("Mismatched Binance spot execution.")
            executions.append(_trade_to_dict(trade, source))
        result["executions"] = executions
    return result


def get_quote(symbol: str, *, config: BinanceConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a latest ticker snapshot for ``symbol`` (ccxt unified format)."""
    cfg = config or load_config()
    _reject_unsupported_usdm_surface(cfg)
    _assert_host(cfg)
    clean = normalize_symbol(symbol)
    ex = _public_exchange(cfg, clean)
    ticker = ex.fetch_ticker(clean)
    if _obj_get(ticker, "symbol") != clean or not valid_price(_obj_get(ticker, "last")):
        return {"status": "error", "error": "Invalid Binance ticker", "symbol": clean, "quote": {}}
    if not valid_ticker_time(_obj_get(ticker, "timestamp")):
        return {"status": "error", "symbol": clean, "quote": {},
                "error": "Binance needs a ticker timestamp within the past day. Check the clock and refresh."}
    result = {
        "status": "ok",
        "symbol": clean,
        "quote": {
            "bid": _obj_get(ticker, "bid"),
            "ask": _obj_get(ticker, "ask"),
            "last": _obj_get(ticker, "last"),
            "high": _obj_get(ticker, "high"),
            "low": _obj_get(ticker, "low"),
            "volume": _obj_get(ticker, "baseVolume"),
            "time": str(_obj_get(ticker, "timestamp", "")),
        },
    }
    if not valid_spot_quote(result["quote"]):
        return {"status": "error", "error": "Inconsistent spot ticker. Refresh the quote.", "symbol": result["symbol"], "quote": {}}
    return result


def search_instruments(
    query: str,
    *,
    config: BinanceConfig | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Resolve an exact spot pair against the selected Binance market catalog.

    Binance's exchange-info catalog has symbols and assets, but no stable
    human-readable asset names. The connector therefore resolves only explicit
    pair spellings (``ETH-USDT``, ``ETH/USDT`` or ``ETHUSDT``) and never guesses
    from prose such as ``Ethereum``.
    """
    cfg = config or load_config()
    _reject_unsupported_usdm_surface(cfg)
    _assert_host(cfg)

    requested = normalize_symbol(query)
    if not _spot_pair(requested):
        return {"status": "ok", "query": query, "instruments": []}

    try:
        bounded_limit = max(1, min(int(limit), 50))
    except (TypeError, ValueError, OverflowError):
        bounded_limit = 10

    try:
        markets = _public_exchange(cfg, requested).markets
    except BinanceDependencyError:
        raise
    except _require_ccxt().BadSymbol:
        return {"status": "ok", "query": query, "instruments": []}
    if not isinstance(markets, Mapping):
        raise BinanceConfigError("Binance load_markets returned a non-mapping payload")

    instruments: list[dict[str, Any]] = []
    for key, raw_market in markets.items():
        if not isinstance(raw_market, Mapping):
            continue
        native_symbol = normalize_symbol(str(raw_market.get("symbol") or key))
        if native_symbol != requested:
            continue
        if raw_market.get("spot") is False or raw_market.get("active") is False:
            continue
        if raw_market.get("spot") is not True or raw_market.get("active") is not True:
            raise BinanceConfigError("Binance spot listing has no confirmed activity status")
        base, quote = native_symbol.split("/", 1)
        instruments.append(
            {
                "symbol": f"{base}-{quote}",
                "native_symbol": native_symbol,
                "exchange_symbol": str(raw_market.get("id") or "").strip() or None,
                "base": base,
                "quote": quote,
                "market": "crypto",
                "type": "cryptocurrency",
                "exchange": "BINANCE",
                "active": raw_market.get("active"),
            }
        )
        if len(instruments) >= bounded_limit:
            break

    return {"status": "ok", "query": query, "instruments": instruments}


#: Project/canonical period token → ccxt unified timeframe (lowercase).
_TIMEFRAME_MAP = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "1H": "1h", "4h": "4h", "4H": "4h",
    "1d": "1d", "1D": "1d", "1w": "1w", "1W": "1w", "1M": "1M",
}


def get_historical_bars(
    symbol: str,
    *,
    config: BinanceConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical OHLCV bars for ``symbol`` (ccxt unified format)."""
    cfg = config or load_config()
    _reject_unsupported_usdm_surface(cfg)
    _assert_host(cfg)
    timeframe = _TIMEFRAME_MAP.get(period.strip())
    if not timeframe or int(limit) < 1:
        return {"status": "error", "error": "Unsupported Binance period or limit", "bars": []}
    clean = normalize_symbol(symbol)
    ex = _public_exchange(cfg, clean)
    raw = ex.fetch_ohlcv(clean, timeframe=timeframe, limit=int(limit))
    bars = [_ohlcv_to_dict(item) for item in _as_iter(raw)]
    if not valid_bars(bars, period=timeframe):
        return {"status": "error", "error": "Missing or invalid Binance candles", "bars": []}
    return {
        "status": "ok",
        "symbol": clean,
        "period": period,
        "requested_limit": int(limit), "returned_count": len(bars),
        "bars": bars,
    }


# ---------------------------------------------------------------------------
# Order placement (write path; guarded by host separation + profile readonly)
# ---------------------------------------------------------------------------

def place_order(
    config: BinanceConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Place a spot order on Binance via ccxt's unified ``create_order``.

    The configured profile's host (testnet vs live) is the authoritative
    paper/live discriminator and is asserted before anything is submitted, so a
    testnet key can never reach the live host. The connector simply executes the
    intent the caller has already authorized; mandate/limit enforcement lives in
    a higher layer.

    Either ``quantity`` (base-asset amount) or ``notional`` (quote-asset spend)
    must be given, never both. ``notional`` is only supported for market orders:
    ccxt's binance adapter forwards ``params={"quoteOrderQty": notional}`` so
    Binance sizes the order in the quote asset (e.g. spend 50 USDT of BTC).
    Limit orders require ``quantity`` and ``limit_price``.

    Args:
        config: Connector config; falls back to the saved config when ``None``.
        symbol: Trading pair in any accepted form (normalized to ``BASE/QUOTE``).
        side: ``"buy"`` or ``"sell"``.
        quantity: Base-asset amount. Mutually exclusive with ``notional``.
        notional: Quote-asset spend (market orders only). Mutually exclusive
            with ``quantity``.
        order_type: ``"market"`` or ``"limit"``.
        limit_price: Required when ``order_type`` is ``"limit"``.
        time_in_force: Explicit gtc, ioc or fok for limits.

    Returns:
        On success: ``{"status": "ok", "order_id": str, "symbol", "side",
        "profile", "order_type", "status", "filled", "amount", "price"}``. On
        any validation or execution failure: ``{"status": "error", "error":
        str}`` (fail-closed; nothing is submitted on a validation error).
    """
    cfg = config or load_config()

    if cfg.market_type == "usdm":
        return {
            "status": "error",
            "error": "Binance USD-M Shadow Account is read-only",
        }
    if refusal := write_profile_error(cfg.profile):
        return refusal

    side_clean = str(side or "").strip().lower()
    if side_clean not in ("buy", "sell"):
        return {"status": "error", "error": "side must be 'buy' or 'sell'."}

    type_clean = str(order_type or "").strip().lower()
    if type_clean not in ("market", "limit"):
        return {"status": "error", "error": "order_type must be 'market' or 'limit'."}

    qty_given = quantity is not None
    notional_given = notional is not None
    if qty_given == notional_given:
        return {"status": "error", "error": "provide exactly one of 'quantity' or 'notional'."}

    qty_value = _to_float(quantity) if qty_given else None
    notional_value = _to_float(notional) if notional_given else None
    if qty_given and not valid_price(quantity):
        return {"status": "error", "error": "quantity must be a positive number."}
    if notional_given and not valid_price(notional):
        return {"status": "error", "error": "notional must be a positive number."}

    error = order_terms_error("binance", cfg.profile, order_type, limit_price, time_in_force)
    if error:
        return {"status": "error", "error": error}

    if type_clean == "limit":
        if notional_given:
            return {"status": "error", "error": "limit orders require 'quantity', not 'notional'."}
        price_value = _to_float(limit_price)
        if not valid_price(limit_price):
            return {"status": "error", "error": "limit orders require a positive 'limit_price'."}
    else:
        price_value = None

    # The connector merely executes against whatever environment the profile
    # selects; readonly/mandate gating is enforced upstream (service + profile
    # capabilities), not inside the connector. The host separation asserted next
    # is the one structural guard that cannot be bypassed here.
    try:
        _assert_host(cfg)
    except BinanceConfigError as exc:
        return {"status": "error", "error": str(exc)}

    clean_symbol = normalize_symbol(symbol)
    if not re.fullmatch(r"[A-Z0-9]+/[A-Z0-9]+", clean_symbol):
        return {"status": "error", "error": f"could not resolve a valid trading pair from symbol '{symbol}'."}

    params: dict[str, Any] = {}
    if type_clean == "limit":
        params["timeInForce"] = time_in_force.strip().upper()
        amount: float | None = qty_value
        price: float | None = price_value
    elif notional_given:
        # ccxt's binance adapter reads ``quoteOrderQty`` from params and sizes the
        # order in the quote asset; ``amount`` carries the same notional so callers
        # that inspect the unified amount see a sensible value.
        params["quoteOrderQty"] = notional_value
        amount = notional_value
        price = None
    else:
        amount = qty_value
        price = None

    try:
        ex = _exchange(cfg)
        order = ex.create_order(clean_symbol, type_clean, side_clean, amount, price, params)
    except BinanceConfigError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:  # CCXT errors can carry signed requests or private response data.
        return {"status": "error", "error": "Binance request unconfirmed. Check the order book before retrying."}

    if (not isinstance(order, Mapping) or not re.fullmatch(r"[0-9]+", str(order.get("id")))
            or order.get("symbol") != clean_symbol or order.get("side") != side_clean
            or order.get("status") not in ("open", "closed")):
        return {"status": "error", "error": "Unconfirmed Binance response. Check broker orders before retrying."}
    return {
        "status": "ok",
        "order_id": str(_obj_get(order, "id", "")),
        "symbol": _obj_get(order, "symbol", clean_symbol),
        "side": str(_obj_get(order, "side", side_clean)),
        "profile": cfg.profile,
        "is_testnet": cfg.is_testnet,
        "paper_guard": "host_separated",
        "time_in_force": time_in_force.strip().lower() if type_clean == "limit" else None,
        "order_type": str(_obj_get(order, "type", type_clean)),
        "order_status": str(_obj_get(order, "status", "")),
        "filled": _obj_get(order, "filled"),
        "amount": _obj_get(order, "amount"),
        "price": _obj_get(order, "price"),
    }


def cancel_order(
    config: BinanceConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel an open order by id. Binance REQUIRES the order's symbol.

    Args:
        config: Connector config; falls back to the saved config when ``None``.
        order_id: The exchange order id to cancel.
        symbol: The order's trading pair. Binance cannot cancel without it.

    Returns:
        On success: ``{"status": "ok", "order_id", "symbol", "side", "profile",
        "order_status"}``. On any validation or execution failure:
        ``{"status": "error", "error": str}`` (fail-closed).
    """
    cfg = config or load_config()

    if cfg.market_type == "usdm":
        return {
            "status": "error",
            "error": "Binance USD-M Shadow Account is read-only",
        }
    if refusal := write_profile_error(cfg.profile):
        return refusal

    order_id_clean = str(order_id or "").strip()
    if not re.fullmatch(r"[0-9]+", order_id_clean):
        return {"status": "error", "error": "A numeric Binance spot order_id is required to cancel an order."}
    if symbol is None or not str(symbol).strip():
        return {"status": "error", "error": "Binance cancel requires symbol."}

    try:
        _assert_host(cfg)
    except BinanceConfigError as exc:
        return {"status": "error", "error": str(exc)}

    clean_symbol = normalize_symbol(symbol)
    if not re.fullmatch(r"[A-Z0-9]+/[A-Z0-9]+", clean_symbol):
        return {"status": "error", "error": f"could not resolve a valid trading pair from symbol '{symbol}'."}

    try:
        ex = _exchange(cfg)
        order = ex.cancel_order(order_id_clean, clean_symbol)
    except BinanceConfigError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:  # CCXT errors can carry signed requests or private response data.
        return {"status": "error", "cancel_state": "unknown",
                "error": "Binance request unconfirmed. Check the order book before retrying."}

    if (not isinstance(order, Mapping) or order.get("symbol") != clean_symbol
            or str(order.get("id")) != order_id_clean
            or order.get("status") != "canceled"):
        return {"status": "error", "cancel_state": "unknown",
                "error": "Cancellation unconfirmed. Check the Binance order book."}
    return {
        "status": "ok",
        "cancel_state": "confirmed",
        "cancellation_confirmed": True,
        "order_id": str(_obj_get(order, "id", order_id_clean)),
        "symbol": _obj_get(order, "symbol", clean_symbol),
        "side": str(_obj_get(order, "side", "")),
        "profile": cfg.profile,
        "is_testnet": cfg.is_testnet,
        "paper_guard": "host_separated",
        "order_status": str(_obj_get(order, "status", "")),
    }


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_ccxt() -> ModuleType:
    try:
        import ccxt  # type: ignore
    except ModuleNotFoundError as exc:
        raise BinanceDependencyError("ccxt is not installed; run `pip install ccxt`.") from exc
    return ccxt


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _reject_unsupported_usdm_surface(cfg: BinanceConfig) -> None:
    if cfg.market_type == "usdm":
        raise BinanceConfigError(
            "Binance USD-M Shadow Account exposes account and position reads only"
        )


def _get_usdm_observation(cfg: BinanceConfig, exchange: Any) -> dict[str, Any]:
    try:
        return read_account_observation(
            exchange,
            source_profile="binance-live-sdk-readonly",
            host=cfg.host,
            now=_utc_now,
            absolute_tolerance=cfg.observation_absolute_tolerance,
        )
    except UsdMObservationError as exc:
        raise BinanceConfigError(str(exc)) from None


def _read_with_clock_retry(exchange: Any, read: Callable[[], Any]) -> Any:
    """Retry one rejected signed read after refreshing Binance's clock offset.

    Binance rejects timestamps more than one second ahead regardless of the
    configured recvWindow. CCXT calibrates on market loading, but a sleeping
    laptop or inconsistent network timing can still invalidate a later read.
    The extra one-second cushion applies only after that specific rejection.
    """
    try:
        return read()
    except Exception as exc:
        message = str(exc)
        if not (
            re.search(r'["\']?code["\']?\s*:\s*-1021\b', message)
            and "ahead of the server" in message.lower()
        ):
            raise
        exchange.load_time_difference()
        exchange.options["timeDifference"] += 1_000
        return read()


def _spot_pair(pair: str) -> bool:
    base, _, quote = pair.partition("/")
    return base.isalnum() and quote.isalnum()


def _public_exchange(cfg: BinanceConfig, pair: str):
    """Use the selected Binance host without credentials for public market data.

    CCXT otherwise loads Binance currencies through a signed SAPI request when
    market loading sees an API key, even for an ordinary public ticker.
    """
    if not _spot_pair(pair):
        raise BinanceConfigError("Use an exact Binance spot pair such as BTC-USDT.")
    ex = _exchange(replace(cfg, api_key="", api_secret=""))
    # CCXT reuses the loaded markets on this single-request client. Fetch
    # only this listing rather than parsing the entire spot directory.
    ex.options["adjustForTimeDifference"] = False
    ex.load_markets(params={"symbol": pair.replace("/", "")})
    return ex


def _exchange(cfg: BinanceConfig):
    """Build a ccxt Binance client bound to the configured market/environment."""
    _assert_host(cfg)
    ccxt = _require_ccxt()
    client_config: dict[str, Any] = {
        "apiKey": cfg.api_key,
        "secret": cfg.api_secret,
        "enableRateLimit": True,
        "timeout": int(cfg.timeout * 1000),
        # Signed Binance requests have a narrow timestamp window. Let ccxt
        # measure the exchange clock before the first private request so a
        # sleeping laptop or an imperfect system clock does not force users to
        # reconnect or recreate an otherwise valid read-only API key.
        "options": {
            "adjustForTimeDifference": True,
            "recvWindow": 10_000,
        },
    }
    if cfg.market_type == "spot":
        # This read deliberately lists every symbol. Acknowledge CCXT's
        # client-side weight warning; its rate limiter remains enabled and
        # real exchange/auth/network failures still propagate to the caller.
        client_config["options"]["fetchMarkets"] = {"types": ["spot"]}
        client_config["options"]["fetchOpenOrders"] = {"warnWithoutSymbol": False}
    # ``requests``/ccxt does not consistently inherit the macOS System Proxy.
    # urllib resolves both conventional proxy environment variables and the
    # active macOS network proxy, so local desktop connectors follow the same
    # route as the user's browser without persisting proxy details or secrets.
    system_proxies = getproxies()
    proxies = {
        scheme: str(system_proxies[scheme]).strip()
        for scheme in ("http", "https")
        if str(system_proxies.get(scheme) or "").strip()
    }
    if proxies:
        client_config["proxies"] = proxies
    exchange_class = ccxt.binanceusdm if cfg.market_type == "usdm" else ccxt.binance
    ex = exchange_class(client_config)
    ex.set_sandbox_mode(cfg.is_testnet)
    if cfg.market_type == "usdm":
        try:
            assert_exchange_endpoints(ex)
        except UsdMObservationError as exc:
            raise BinanceConfigError(str(exc)) from None
    else:
        _bind_spot_endpoints(ex, cfg)
    return ex


def _assert_host(cfg: BinanceConfig) -> None:
    """Check fixed broker origins independently of user configuration."""
    if cfg.profile not in PROFILE_ENVIRONMENTS or cfg.market_type not in {"spot", "usdm"}:
        raise BinanceConfigError("Unknown Binance profile or market type.")
    if cfg.market_type == "usdm":
        if cfg.profile != "live-readonly" or cfg.host != USDM_LIVE_HOST:
            raise BinanceConfigError("Binance USD-M requires the live-readonly profile.")
    elif cfg.is_testnet:
        if cfg.host not in (DEFAULT_TESTNET_HOST, DEFAULT_TESTNET_HOST + "/"):
            raise BinanceConfigError("Remove the Binance testnet_host override to use the Spot Test Network.")
    elif cfg.host != LIVE_HOST:
        raise BinanceConfigError("Binance spot requires the live API host.")


def _bind_spot_endpoints(exchange: Any, cfg: BinanceConfig) -> None:
    """Constrain the actual post-sandbox CCXT routes before any broker I/O."""
    urls = getattr(exchange, "urls", None)
    api = urls.get("api") if isinstance(urls, dict) else None
    if not isinstance(api, dict) or not {"public", "private"} <= api.keys():
        raise BinanceConfigError("Missing Binance spot routes. Check the installed CCXT version.")
    origin = DEFAULT_TESTNET_HOST if cfg.is_testnet else LIVE_HOST
    # Never carry futures, options or margin-only API families into a spot client.
    spot = {}
    for name, url in api.items():
        if name in {"public", "private", "v1"}:
            family = "api"
        elif not cfg.is_testnet and name in {"sapi", "sapiV2", "sapiV3", "sapiV4"}:
            family = "sapi"
        else:
            continue
        if not isinstance(url, str) or not re.fullmatch(re.escape(origin) + f"/{family}/v[0-9]+", url):
            raise BinanceConfigError("Unexpected Binance spot endpoint. Check CCXT and the selected environment.")
        spot[name] = url
    urls["api"] = spot


def _missing_fields(cfg: BinanceConfig) -> list[str]:
    missing = []
    if not cfg.api_key:
        missing.append("api_key")
    if not cfg.api_secret:
        missing.append("api_secret")
    return missing


def _public_config(cfg: BinanceConfig) -> dict[str, Any]:
    """Config snapshot with secrets redacted."""
    data = asdict(cfg)
    if data.get("api_secret"):
        data["api_secret"] = "***redacted***"
    if data.get("api_key"):
        data["api_key"] = data["api_key"][:4] + "***"
    data["host"] = cfg.host
    return data
