"""Zerodha Kite Connect connector SDK (read path + paper-capped orders).

Mirrors the Shoonya/Dhan connector surface so the ``india_broker`` loader can
treat Zerodha uniformly:

  get_historical_bars(symbol, *, exchange="NSE", period="1d", limit=90)
      -> {"status": "ok", "symbol": ..., "bars": [{time, open, high, low, close, volume}]}
  get_account_snapshot() / get_positions() / get_open_orders() / get_quote(symbol)
      -> Shoonya-shaped read envelopes (the ``service.py`` broker_sdk surface)

Kite specifics handled here:
  * interval map: project tokens (1m/5m/15m/30m/1h/1d) -> Kite intervals
    (minute/5minute/15minute/30minute/60minute/day). ``4h`` is rejected, not
    aliased: Kite has no 4h interval, and returning daily candles under a 4h
    period would silently mislabel data (fail closed, like Dhan).
  * Kite caps each historical request at a per-interval number of days
    (1m: 60, 5m: 100, 15m/30m: 200, 60m: 400, day: 2000); we paginate the
    [start, end] range into cap-sized windows and normalize the resulting
    index to UTC-naive (matching the loader).
  * Symbols: ``RELIANCE.NS`` uses the NSE trading symbol. On BSE, the
    trading symbol (``RELIANCE.BO``) and scrip code (``500325.BO``)
    resolve to the same Kite instrument token for historical data.

Paper guard: like Shoonya, Kite exposes no sandbox, so live order placement is
structurally refused (paper profile only).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.trading.local_orders import LocalOrders
from src.trading.connectors.zerodha.directory import search_instruments as search_instruments
from src.trading.connectors._book_reads import day_fills, numeric, order_state
from src.trading.connectors._shared import (
    build_connector_config,
    save_private_config,
)

CONFIG_FILENAME = "zerodha.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

KITE_HIST_BASE = "https://api.kite.trade"

#: India Standard Time (Kite timestamps are IST).
_IST = timezone(timedelta(hours=5, minutes=30))

_local = LocalOrders("zerodha")
simulated_orders = _local.simulated_orders

_PAPER_ONLY_ERROR = (
    "Zerodha connector is paper-only: Kite exposes no runtime paper/live "
    "discriminator (a live token reaches the real account), so live order "
    "placement is not supported. Use a zerodha-paper-* profile."
)


class ZerodhaDependencyError(RuntimeError):
    """Raised when ``kiteconnect`` is not installed."""


class ZerodhaConfigError(RuntimeError):
    """Raised when config is missing or invalid."""


@dataclass(frozen=True)
class ZerodhaConfig:
    """Zerodha connector connection settings."""

    api_key: str = field(default="", repr=False)
    api_secret: str = field(default="", repr=False)
    access_token: str = field(default="", repr=False)
    profile: str = "paper"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "ZerodhaConfig":
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise ZerodhaConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        return cls(
            api_key=str(payload.get("api_key") or "").strip(),
            api_secret=str(payload.get("api_secret") or "").strip(),
            access_token=str(payload.get("access_token") or "").strip(),
            profile=profile,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(self, **kw: Any) -> "ZerodhaConfig":
        payload = asdict(self)
        for key in ("api_key", "api_secret", "access_token", "profile"):
            if kw.get(key) is not None:
                payload[key] = kw[key]
        return ZerodhaConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        return self.environment == "paper"


_OVERRIDE_KEYS = ("api_key", "api_secret", "access_token", "profile")

#: Project interval token -> Kite interval. ``4h`` is deliberately absent:
#: Kite has no 4h interval and aliasing it to daily would return mislabeled
#: daily candles (fail closed instead).
_INTERVAL_MAP = {
    "1m": "minute",
    "5m": "5minute",
    "15m": "15minute",
    "30m": "30minute",
    "1h": "60minute",
    "1H": "60minute",
    "1d": "day",
    "1D": "day",
}

#: Kite caps each historical request at this many calendar days per interval
#: (documented API limits; a wider span raises "interval exceeds max limit").
_KITE_MAX_SPAN_DAYS: dict[str, int] = {
    "minute": 60,
    "5minute": 100,
    "15minute": 200,
    "30minute": 200,
    "60minute": 400,
    "day": 2000,
}


def config_path() -> Path:
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> ZerodhaConfig:
    path = config_path()
    if not path.exists():
        return ZerodhaConfig()
    try:
        return ZerodhaConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ZerodhaConfigError(f"invalid Zerodha config at {path}: {exc}") from exc


def save_config(config: ZerodhaConfig) -> Path:
    return save_private_config(config_path(), config)


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "ZerodhaConfig":
    return build_connector_config(
        load_config(), ZerodhaConfig.from_mapping, _OVERRIDE_KEYS, profile_config, overrides
    )


def _require_kite():
    try:
        from kiteconnect import KiteConnect  # type: ignore
    except ImportError as exc:  # optional dependency
        raise ZerodhaDependencyError(
            "Optional dependency missing: install with `pip install \"vibe-trading-ai[zerodha]\"`"
        ) from exc
    return KiteConnect


def _installed() -> bool:
    try:
        _require_kite()
    except ZerodhaDependencyError:
        return False
    return True


def zerodha_available() -> bool:
    """True only when ``kiteconnect`` is importable AND credentials exist.

    The ``india_broker`` loader treats the first available connector as *the*
    broker (``_resolve_broker`` never falls through to the next one after a
    runtime error), so an import-only check would let an unconfigured install
    shadow a configured Shoonya/Dhan account. Mirrors the loader's documented
    contract: available only when the SDK is importable AND a broker is
    configured.
    """
    if not _installed():
        return False
    cfg = load_config()
    return bool(cfg.api_key and cfg.access_token)


def _public_config(cfg: ZerodhaConfig) -> dict[str, Any]:
    return {
        "api_key_set": bool(cfg.api_key),
        "access_token_set": bool(cfg.access_token),
        "profile": cfg.profile,
    }


def _complete(section):
    """Reject partial books even when the surrounding request succeeded."""
    return (
        isinstance(section, dict)
        and str(section.get("status", "")).strip().lower() not in ("partial", "incomplete", "error", "failed", "false")
        and section.get("complete", True) is True and section.get("success", True) is True
        and not any(section.get(key) for key in (
            "error", "errors", "error_code", "error_type", "partial", "truncated",
            "has_more", "hasMore", "next", "next_cursor", "nextCursor", "next_page_token", "nextPageToken",
        ))
    )


def _guard_reads(kite):
    """Inspect the raw response before KiteConnect discards everything except data."""
    session = getattr(kite, "reqsession", None)
    request = getattr(session, "request", None)
    if not callable(request):
        raise ZerodhaConfigError("Unsupported Kite SDK session. Check the kiteconnect installation.")

    def checked(method, url, **kwargs):
        kwargs["allow_redirects"] = False
        response = request(method, url, **kwargs)
        if response.status_code != 200:
            raise ValueError("Invalid Kite HTTP response")
        if "json" in response.headers.get("Content-Type", "").lower():
            envelope = response.json()
            if not _complete(envelope) or envelope.get("status") != "success":
                raise ValueError("Incomplete Kite response")
        return response

    session.request = checked


def _login(cfg: ZerodhaConfig):
    """Return an authenticated KiteConnect client (access_token set)."""
    KiteConnect = _require_kite()
    if not cfg.api_key:
        raise ZerodhaConfigError("api_key is required")
    kite = KiteConnect(api_key=cfg.api_key)
    if cfg.access_token:
        kite.set_access_token(cfg.access_token)
    else:
        # Without a request token we cannot mint a fresh access token headlessly;
        # the user must supply either access_token or run the login helper.
        raise ZerodhaConfigError(
            "access_token is required (Kite login needs an interactive "
            "request-token exchange; supply access_token directly)"
        )
    _guard_reads(kite)
    return kite


def check_status(config: ZerodhaConfig | None = None) -> dict[str, Any]:
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "kiteconnect", "installed": _installed()},
        "configured": bool(cfg.api_key and cfg.access_token),
        "paper_guard": "simulated_locally",
        "host": KITE_HIST_BASE,
    }
    missing = []
    if not cfg.api_key:
        missing.append("api_key")
    if not cfg.access_token:
        missing.append("access_token")
    if missing:
        report["status"] = "error"
        report["error_code"] = "credentials_missing"
        report["error"] = f"Zerodha connector not configured: missing {', '.join(missing)}."
        return report
    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error_code"] = "sdk_missing"
        report["error"] = "Optional dependency missing: install with `pip install \"vibe-trading-ai[zerodha]\"`"
        return report
    report["connection_state"] = "setup_checked"
    return report


def _bar_epoch(ts: Any, *, day_bar: bool) -> int | None:
    """Epoch (UTC-naive seconds) for a Kite candle timestamp.

    Kite timestamps are IST. Intraday candles are real instants, so the UTC
    epoch is exact. Day candles are dated at midnight IST; shifting that
    instant to UTC (18:30 the *previous* day) would relabel every daily bar
    one calendar day early and make the loader's date-range clip drop the
    first day of each window — so day bars keep their IST calendar date at
    midnight UTC instead.
    """
    if not isinstance(ts, datetime):
        return None
    if ts.tzinfo is None:  # kiteconnect is tz-aware; defensive fallback
        ts = ts.replace(tzinfo=_IST)
    if day_bar:
        return int(datetime(ts.year, ts.month, ts.day, tzinfo=timezone.utc).timestamp())
    return int(ts.astimezone(timezone.utc).timestamp())


def get_historical_bars(
    symbol: str,
    *,
    config: ZerodhaConfig | None = None,
    exchange: str = "NSE",
    period: str = "1d",
    limit: int = 90,
) -> dict[str, Any]:
    """Fetch historical OHLCV bars from Kite, paginated past the per-interval cap."""
    cfg = config or load_config()
    clean = symbol.strip().upper()

    interval = _INTERVAL_MAP.get(str(period).strip())
    if interval is None:
        return {
            "status": "error",
            "error": f"unsupported period: {period!r}; supported: {sorted(_INTERVAL_MAP)}",
            "symbol": clean,
        }

    try:
        kite = _login(cfg)
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc), "symbol": clean}

    # Size the window to `limit` bars with 2x trading-day headroom, like the
    # day path. Dense intervals (1m/5m/15m/30m) stay within their per-request
    # cap: 60 days of 1m candles is already ~22k rows, and Kite's own
    # retention for these is bounded anyway. 60minute/day paginate past their
    # caps, so a 1h request is no longer truncated to 5 days.
    # Kite serializes the wall clock without a UTC offset.
    end = datetime.now(_IST).replace(microsecond=0)
    cap = _KITE_MAX_SPAN_DAYS[interval]
    window = min(limit * 2, 4000)
    if interval in ("minute", "5minute", "15minute", "30minute"):
        window = min(window, cap)
    start = end - timedelta(days=window)

    # Resolve the instrument token once (the exchange dump is cached).
    try:
        token = _symbol_to_token(kite, clean, exchange)
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc), "symbol": clean}

    bars: list[dict[str, Any]] = []
    # Paginate in per-interval chunks (Kite hard cap per request).
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=cap), end)
        try:
            rows = kite.historical_data(
                instrument_token=token,
                from_date=chunk_start,
                to_date=chunk_end,
                interval=interval,
            )
        except Exception:
            return _invalid("history", clean)
        if not isinstance(rows, list):
            return _invalid("history", clean)
        for r in rows:
            if not isinstance(r, Mapping) or not all(
                numeric(r.get(key)) for key in ("open", "high", "low", "close")
            ) or not numeric(r.get("volume"), whole=True):
                return _invalid("history", clean)
            ts_epoch = _bar_epoch(r.get("date"), day_bar=(interval == "day"))
            if ts_epoch is None:
                return _invalid("history", clean)
            bars.append({
                "time": ts_epoch,
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": int(Decimal(str(r["volume"]))),
            })
        # Inclusive bounds have second precision for intraday requests.
        chunk_start = chunk_end + (timedelta(days=1) if interval == "day" else timedelta(seconds=1))

    if not bars:
        return {"status": "ok", "symbol": clean, "exchange": exchange, "period": period, "bars": []}
    return {
        "status": "ok",
        "symbol": clean,
        "exchange": exchange,
        "period": period,
        "bars": bars[-limit:],
    }


#: Kite's full instrument list per exchange, cached per process. The dump is
#: large (tens of MB) and static within a session; re-downloading it on every
#: bar fetch would dominate the read path.
_INSTRUMENT_CACHE: dict[str, tuple[dict[str, Any], ...]] = {}


def _symbol_to_token(kite, symbol: str, exchange: str) -> int:
    """Resolve a trading symbol or BSE scrip code to a Kite instrument token.

    The instrument list is fetched once per exchange and cached for the
    process. A cache miss surfaces the real API error instead of masquerading
    as "token not found".
    """
    instruments = _INSTRUMENT_CACHE.get(exchange)
    if instruments is None:
        try:
            instruments = tuple(kite.instruments(exchange=exchange) or ())
        except Exception as exc:
            raise ZerodhaConfigError(
                f"failed to fetch {exchange} instrument list. Check access and retry."
            ) from exc
        _INSTRUMENT_CACHE[exchange] = instruments

    if exchange == "BSE" and symbol.isdigit():
        # Kite includes indices in the BSE dump. Match only cash equities
        # and reject collisions between a scrip code and a trading symbol.
        matches = [
            inst["instrument_token"]
            for inst in instruments
            if inst.get("exchange") == inst.get("segment") == "BSE"
            and inst.get("instrument_type") == "EQ"
            and not inst.get("expiry")
            and symbol in (inst.get("tradingsymbol"), str(inst.get("exchange_token")))
        ]
        if len(matches) != 1:
            raise ZerodhaConfigError(f"no unique BSE equity for {symbol}")
        return int(matches[0])

    for inst in instruments:
        if inst.get("tradingsymbol", "").upper() == symbol.upper():
            return int(inst["instrument_token"])
    raise ZerodhaConfigError(f"instrument token not found for {symbol} ({exchange})")


def get_quote(
    symbol: str,
    *,
    config: ZerodhaConfig | None = None,
    exchange: str = "NSE",
) -> dict[str, Any]:
    cfg = config or load_config()
    clean = symbol.strip().upper()
    try:
        kite = _login(cfg)
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc), "symbol": clean}
    try:
        q = kite.quote([f"{exchange}:{clean}"])
        last = q.get(f"{exchange}:{clean}")
        if not isinstance(last, dict) or not numeric(last.get("last_price")) or float(last["last_price"]) <= 0:
            return _invalid("quote", clean)
        ohlc = last.get("ohlc")
        if (not isinstance(ohlc, dict) or not all(numeric(ohlc.get(k)) for k in ("open", "high", "low", "close"))
                or not numeric(last.get("volume"), whole=True) or float(last["volume"]) < 0):
            return _invalid("quote", clean)
    except Exception:
        return _invalid("quote", clean)
    return {
        "status": "ok",
        "symbol": clean,
        "exchange": exchange,
        "quote": {
            "ltp": float(last.get("last_price", 0)),
            "open": float(last.get("ohlc", {}).get("open", 0)),
            "high": float(last.get("ohlc", {}).get("high", 0)),
            "low": float(last.get("ohlc", {}).get("low", 0)),
            "close": float(last.get("ohlc", {}).get("close", 0)),
            "volume": int(last.get("volume", 0)),
        },
    }


def _optional(value, *, whole=False):
    """Keep missing readings distinct from zero and reject malformed values."""
    if value is None or value == "":
        return None
    if not numeric(value, whole=whole):
        raise ValueError("Invalid Kite number")
    return int(float(value)) if whole else float(value)


def _invalid(book, symbol=None):
    error = {"status": "error", "error": f"Invalid Kite {book} response. Check account access and retry."}
    if symbol:
        error["symbol"] = symbol
    return error


def get_account_snapshot(config: ZerodhaConfig | None = None) -> dict[str, Any]:
    """Read fund/margin summary from Kite (equity segment)."""
    cfg = config or load_config()
    try:
        kite = _login(cfg)
        margins = kite.margins()
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:
        return _invalid("margin")
    equity = margins.get("equity", {}) if _complete(margins) else {}
    if not _complete(equity) or not numeric(equity.get("net")):
        return _invalid("margin")
    available = equity.get("available")
    utilised = equity.get("utilised", {})
    if not _complete(available) or not numeric(available.get("cash")) or not _complete(utilised):
        return _invalid("margin")
    try:
        return {
            "status": "ok",
            "profile": cfg.profile,
            "is_paper": cfg.is_paper,
            "host": KITE_HIST_BASE,
            "account": {
                "currency": "INR",
                "cash": float(available["cash"]),
                "margin_available": float(equity["net"]),
                "margin_used": _optional(utilised.get("margins")),
                "collateral": _optional(available.get("collateral")),
                "payin": _optional(available.get("intraday_payin")),
            },
        }
    except ValueError:
        return _invalid("margin")


def get_positions(config: ZerodhaConfig | None = None) -> dict[str, Any]:
    """Read open (net) positions from Kite."""
    cfg = config or load_config()
    try:
        kite = _login(cfg)
        positions = kite.positions()
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:
        return _invalid("positions")
    raw = positions.get("net") if _complete(positions) else None
    if not isinstance(raw, list):
        return _invalid("positions")
    try:
        rows = []
        for item in raw:
            if (not _complete(item) or not isinstance(item.get("tradingsymbol"), str) or not item["tradingsymbol"].strip()
                    or not numeric(item.get("quantity"), whole=True)):
                return _invalid("positions")
            multiplier = _optional(item.get("multiplier"))
            if multiplier is not None and multiplier <= 0:
                return _invalid("positions")
            rows.append({
                "symbol": item["tradingsymbol"],
                "exchange": item.get("exchange", ""),
                "product_type": item.get("product", ""),
                "quantity": int(float(item["quantity"])),
                "average_cost": _optional(item.get("average_price")),
                "ltp": _optional(item.get("last_price")),
                "unrealized_pnl": _optional(item.get("unrealised")),
                "realized_pnl": _optional(item.get("realised")),
                "overnight_quantity": _optional(item.get("overnight_quantity"), whole=True),
                "multiplier": multiplier,
            })
    except ValueError:
        return _invalid("positions")
    return {"status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper, "positions": rows}


def get_open_orders(
    config: ZerodhaConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    """Read the Kite order book; open orders, optionally executions."""
    cfg = config or load_config()
    try:
        kite = _login(cfg)
        orders = kite.orders()
    except ZerodhaConfigError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:
        return _invalid("orders")
    open_orders: list[dict[str, Any]] = []
    all_orders = []
    if not isinstance(orders, list):
        return _invalid("orders")
    seen = set()
    for item in orders:
        if (not _complete(item) or not all(isinstance(item.get(k), str) and item[k].strip()
                                           for k in ("order_id", "tradingsymbol"))
                or item["order_id"] in seen or item.get("transaction_type") not in ("BUY", "SELL")
                or not numeric(item.get("quantity"), whole=True)):
            return _invalid("orders")
        seen.add(item["order_id"])
        status = order_state(item.get("status"))
        qty = int(float(item["quantity"]))
        try:
            filled = _optional(item.get("filled_quantity"), whole=True)
            price = _optional(item.get("price"))
        except ValueError:
            return _invalid("orders")
        if (status is None or qty <= 0 or (filled is not None and not 0 <= filled <= qty)
                or (status == "filled" and filled != qty)
                or (include_executions and filled is None)):
            return _invalid("orders")
        order = {
            "order_id": item.get("order_id", ""),
            "symbol": item.get("tradingsymbol", ""),
            "exchange": item.get("exchange", ""),
            "side": "buy" if str(item.get("transaction_type", "")).upper() == "BUY" else "sell",
            "order_type": str(item.get("order_type", "")).lower(),
            "quantity": qty,
            "filled_qty": filled,
            "price": price,
            "status": item.get("status", ""),
            "product_type": item.get("product", ""),
        }
        if status == "open":
            open_orders.append(order)
        all_orders.append(order)
    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "open_orders": open_orders,
        "execution_scope": "zerodha_today",
    }
    if include_executions:
        try:
            trades = kite.trades()
        except Exception:
            return _invalid("trades")
        if not isinstance(trades, list) or any(
            not _complete(row) or row.get("transaction_type") not in ("BUY", "SELL") for row in trades
        ):
            return _invalid("trades")
        executions = day_fills(all_orders, [
            dict(order_id=row.get("order_id"), trade_id=row.get("trade_id"),
                 exchange=row.get("exchange"), symbol=row.get("tradingsymbol"),
                 side=row["transaction_type"].lower(), quantity=row.get("quantity"),
                 price=row.get("average_price"), filled_at=str(row.get("fill_timestamp") or "") or None)
            for row in trades
        ])
        if executions is None:
            return _invalid("trades")
        result["executions"] = executions
    return result


def place_order(
    config: ZerodhaConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    exchange: str = "NSE",
    product_type: str = "C",
) -> dict[str, Any]:
    """Place a PAPER-ONLY order on Zerodha (simulated locally).

    Kite exposes no sandbox, so this connector is structurally capped at paper:
    the very first check refuses any non-paper config. There is no live order
    path, by design.
    """
    cfg = config or load_config()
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

    try:
        amount = Decimal(str(quantity))
        valid_quantity = amount.is_finite() and amount >= 1 and amount == amount.to_integral_value()
    except (InvalidOperation, ValueError):
        valid_quantity = False
    if not valid_quantity:
        return {"status": "error", "error": "quantity must be a positive whole number of shares"}
    kind = str(order_type or "").strip().lower()
    return _local.place(
        cfg, symbol=clean_symbol, side=side_token.lower(), quantity=int(amount), notional=notional,
        order_type=kind, limit_price=limit_price, time_in_force=time_in_force,
        exchange=exchange, product_type=product_type,
    )


def cancel_order(
    config: ZerodhaConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel a PAPER-ONLY order (simulated locally).

    Kite exposes no sandbox, so like ``place_order`` this is structurally
    capped at paper: the very first check refuses any non-paper config, and a
    cancel is a local simulation, never a live API call.
    """
    cfg = config or load_config()
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    return _local.cancel(cfg, order_id, symbol)
