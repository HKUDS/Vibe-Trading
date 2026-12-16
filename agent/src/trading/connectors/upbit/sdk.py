"""Read-only + locally-simulated-paper Upbit connector via the public REST API.

Wraps Upbit's JWT-authenticated Exchange API (accounts, orders) and the public
Quotation API (pairs, ticker, candles) for read operations plus paper order
simulation. No third-party SDK is required — requests + PyJWT only.

Paper-vs-live: Upbit has no sandbox environment and no runtime paper/live
discriminator (a single Access/Secret Key pair reads the same account
regardless of the declared profile). Following the Dhan/Longbridge precedent,
this connector is therefore structurally capped at paper: order placement is
simulated locally against a live ticker price and never reaches Upbit.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import hashlib
import json
import re
import time
import uuid
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping
from urllib.parse import urlencode

import requests

from src.config.paths import get_runtime_root
from src.trading.crypto_reads import valid_bars, valid_price, valid_spot_quote, valid_ticker_time

CONFIG_FILENAME = "upbit.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
}

UPBIT_API_URL = "https://api.upbit.com/v1"

#: Prefix of every order id the local paper simulator issues. ``cancel_order``
#: refuses any other id, because only these orders exist in the simulation —
#: reads (``get_open_orders``) hit the real account, so a real order's id
#: could otherwise reach here and be acknowledged as cancelled without ever
#: calling Upbit.
_PAPER_ORDER_PREFIX = "PAPER-"

#: Returned by order methods when a non-paper config reaches them. Upbit
#: exposes no runtime paper/live discriminator (same key pair reads the same
#: account), so — following the Dhan/Longbridge precedent — the connector is
#: structurally capped at paper and never opens a live order path.
_PAPER_ONLY_ERROR = (
    "Upbit connector is paper-only: it exposes no runtime paper/live "
    "discriminator, so live order placement is not supported. Use an "
    "upbit-paper-* profile."
)


class UpbitDependencyError(RuntimeError):
    """Raised when the optional ``PyJWT`` package is not installed."""


class UpbitConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


class UpbitAPIError(RuntimeError):
    """Raised when Upbit returns an auth, HTTP, network, or JSON error."""


@dataclass(frozen=True)
class UpbitConfig:
    """Upbit connector connection settings.

    Args:
        access_key: Upbit Open API access key.
        secret_key: Upbit Open API secret key.
        profile: ``paper`` or ``live-readonly``.
        timeout: Network timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    access_key: str = ""
    secret_key: str = ""
    profile: str = "paper"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "UpbitConfig":
        """Build a config from a JSON-like mapping."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise UpbitConfigError("profile must be 'paper' or 'live-readonly'")
        return cls(
            access_key=str(payload.get("access_key") or "").strip(),
            secret_key=str(payload.get("secret_key") or "").strip(),
            profile=profile,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        access_key: str | None = None,
        secret_key: str | None = None,
        profile: str | None = None,
    ) -> "UpbitConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if access_key is not None:
            payload["access_key"] = access_key
        if secret_key is not None:
            payload["secret_key"] = secret_key
        if profile is not None:
            payload["profile"] = profile
        return UpbitConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        return self.environment == "paper"


_OVERRIDE_KEYS = ("access_key", "secret_key", "profile")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "UpbitConfig":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = UpbitConfig.from_mapping(base)
    clean = {
        k: v
        for k, v in dict(overrides or {}).items()
        if k in _OVERRIDE_KEYS and v not in (None, "")
    }
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> UpbitConfig:
    path = config_path()
    if not path.exists():
        return UpbitConfig()
    try:
        return UpbitConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise UpbitConfigError(f"invalid Upbit config at {path}: {exc}") from exc


def save_config(config: UpbitConfig) -> Path:
    return save_private_config(config_path(), config)


def upbit_jwt_available() -> bool:
    try:
        _require_jwt()
        return True
    except UpbitDependencyError:
        return False


# ---------------------------------------------------------------------------
# Five read operations + order placement
# ---------------------------------------------------------------------------


def check_status(config: UpbitConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness and config completeness."""
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "PyJWT", "installed": upbit_jwt_available()},
        "paper_guard": "simulated_locally",
        "host": UPBIT_API_URL,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Upbit connector not configured: missing {', '.join(missing)}."
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = "Optional dependency missing: install with `pip install \"vibe-trading-ai[upbit]\"`."
        return report

    try:
        get_account_snapshot(cfg)  # connectivity probe; result unused
    except (UpbitConfigError, UpbitAPIError) as exc:
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    report["account"] = {"profile": cfg.profile, "is_paper": cfg.is_paper}
    report["connection_state"] = "account_checked"
    return report


def _balance_amount(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise UpbitAPIError("Invalid Upbit balance. Check the account response.") from None
    if not amount.is_finite() or amount < 0 or amount >= 10**18 or amount != amount.quantize(Decimal("1e-8")):
        raise UpbitAPIError("Unsupported Upbit balance or precision. Check the account response.")
    if Decimal(str(float(amount))) != amount:
        raise UpbitAPIError("Upbit balance exceeds supported precision.")
    return amount


def _book(cfg: UpbitConfig):
    rows = _accounts(cfg)
    if not isinstance(rows, list) or not rows:
        raise UpbitAPIError("Missing Upbit balances. Check asset read permission.")
    balances = {}
    for row in rows:
        code = row.get("currency") if isinstance(row, Mapping) else None
        if not isinstance(code, str) or not re.fullmatch("[A-Z0-9]+", code) or code in balances:
            raise UpbitAPIError("Missing or duplicate Upbit asset. Refresh the account.")
        free = _balance_amount(row.get("balance"))
        locked = _balance_amount(row.get("locked"))
        quantity = _balance_amount(free + locked)
        balances[code] = (free, locked, quantity, row)

    # The API key scopes a pocket. A different key starts a fresh series.
    scope = hashlib.sha256(cfg.access_key.encode()).hexdigest()
    amounts = [(code, str(free.normalize()), str(locked.normalize()))
               for code, (free, locked, _, _) in sorted(balances.items())]
    return balances, {
        "status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper,
        "account_scope": scope, "balance_digest": hashlib.sha256(json.dumps(amounts).encode()).hexdigest(),
    }


def get_account_snapshot(config: UpbitConfig | None = None) -> dict[str, Any]:
    """Read available and locked KRW for one pocket.

    Args:
        config: Selected Upbit connection.

    Returns:
        Cash including locked funds and a digest for comparing position reads.

    Raises:
        UpbitAPIError: If balances cannot be established.
    """
    balances, metadata = _book(config or load_config())
    if "KRW" not in balances:
        raise UpbitAPIError("No explicit Upbit KRW balance. Check the selected pocket.")
    free, locked, cash, _ = balances["KRW"]
    return {**metadata, "host": UPBIT_API_URL, "account": {
        "currency": "KRW", "balance": float(free), "locked": float(locked), "cash": float(cash),
    }}


def get_positions(config: UpbitConfig | None = None) -> dict[str, Any]:
    """Read all nonzero coin balances including locked units.

    Args:
        config: Selected Upbit connection.

    Returns:
        Positions with costs in the reported unit currency.

    Raises:
        UpbitAPIError: If balances or cost currency are ambiguous.
    """
    balances, metadata = _book(config or load_config())
    rows = []
    for currency, (free, locked, quantity, item) in balances.items():
        if currency == "KRW" or not quantity:
            continue
        unit = item.get("unit_currency")
        if not isinstance(unit, str) or not re.fullmatch("[A-Z0-9]+", unit):
            raise UpbitAPIError("Missing Upbit cost currency. Check the selected pocket.")
        cost = item.get("avg_buy_price")
        rows.append({
            "symbol": currency, "asset_type": "crypto", "currency": unit,
            "quantity": float(quantity), "available": float(free), "locked": float(locked),
            "average_cost": float(_balance_amount(cost)) if cost is not None else None,
        })
    return {**metadata, "positions": rows}


_OPEN_LIMIT = 100
_CLOSED_LIMIT = 1000
_MAX_ORDER_REQUESTS = 100


def _order_page(cfg, path, params):
    raw = _request(cfg, "GET", path, params=params)
    if not isinstance(raw, list) or len(raw) > params["limit"] or not all(isinstance(row, dict) for row in raw):
        raise UpbitAPIError("Malformed Upbit orders page. Retry the entire inquiry.")
    return raw


def _closed_orders(cfg, start, end):
    # The closed endpoint has no page parameter. Split saturated creation
    # windows to millisecond boundaries, never infer that a full page is final.
    pending = [(start, end)]
    for _ in range(_MAX_ORDER_REQUESTS):
        left, right = pending.pop()
        rows = _order_page(cfg, "/orders/closed", {
            "start_time": left, "end_time": right, "limit": _CLOSED_LIMIT, "order_by": "desc",
        })
        if len(rows) < _CLOSED_LIMIT:
            yield from rows
        else:
            if right <= left:
                break
            middle = (left + right) // 2
            pending.extend([(left, middle), (middle + 1, right)])
        if not pending:
            return
    raise UpbitAPIError("Upbit closed orders exceeded the read limit. Check the exchange export.")


def get_open_orders(
    config: UpbitConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    """Read waiting and reserved orders with optional cumulative execution totals.

    Args:
        config: Upbit connection for this pocket.
        include_executions: Include positive fills on open orders and orders
            closed with creation times in the trailing seven days.

    Returns:
        Order rows with cumulative executed units, never individual trades.

    Raises:
        UpbitAPIError: If the inquiry is malformed, inconsistent or truncated.
    """
    cfg = config or load_config()
    seen = set()
    orders = []
    executions = []

    def collect(item, states):
        row = _order_to_dict(item)
        if row["status"] not in states or row["order_id"] in seen:
            raise UpbitAPIError("Upbit orders changed during pagination. Retry the entire inquiry.")
        seen.add(row["order_id"])
        if row["status"] in ("wait", "watch"):
            orders.append(row)
        if include_executions and row["executed_quantity"] > 0:
            executions.append(row)

    for state in ("wait", "watch"):
        for page in range(1, _MAX_ORDER_REQUESTS + 1):
            rows = _order_page(cfg, "/orders/open", {
                "state": state, "page": page, "limit": _OPEN_LIMIT, "order_by": "asc",
            })
            for item in rows:
                collect(item, (state,))
            if len(rows) < _OPEN_LIMIT:
                break
        else:
            raise UpbitAPIError("Upbit open order pagination exceeded the limit. Retry the entire inquiry.")

    result = {"status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper, "open_orders": orders}
    if include_executions:
        end = time.time_ns() // 1_000_000
        start = end - 7 * 86_400_000
        for item in _closed_orders(cfg, start, end):
            collect(item, ("done", "cancel"))
        result.update(execution_scope="upbit_order_totals", execution_unit="cumulative_per_order",
                      includes_open_partial_fills=True, closed_created_from_ms=start,
                      closed_created_to_ms=end, executions=executions)
    return result


def search_instruments(query: str, *, limit: int = 10) -> dict[str, Any]:
    """Look up one exact KRW market in the public Korean pair directory.

    Args:
        query: Upbit quote-first market, such as KRW-BTC.
        limit: Positive result cap. Exact lookup returns at most one row.

    Returns:
        Public listing metadata or a bounded error. A listing cannot establish
        account eligibility, trading status or order permissions.
    """
    market = _normalize_market(query)
    if not re.fullmatch(r"KRW-[A-Z0-9]{1,20}", market) or type(limit) is not int or limit < 1:
        return {"status": "error", "error": "Use a KRW pair such as KRW-BTC and a positive limit.", "instruments": []}
    try:
        rows = _request(UpbitConfig(), "GET", "/market/all", params={"is_details": "true"}, authed=False)
        if not isinstance(rows, list) or not rows:
            raise ValueError
        matches = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("market"), str) or not row["market"].strip():
                raise ValueError
            if row["market"] != market:
                continue
            event = row.get("market_event")
            if not isinstance(event, dict) or type(event.get("warning")) is not bool:
                raise ValueError
            caution = event.get("caution")
            if (not isinstance(caution, dict) or not caution
                    or any(type(flag) is not bool for flag in caution.values())):
                raise ValueError
            matches.append({
                "symbol": market, "native_symbol": market, "market": "crypto", "exchange": "UPBIT",
                "base_currency": market[4:], "quote_currency": "KRW",
                "warning": event["warning"], "caution": any(caution.values()),
            })
        if len(matches) > 1:
            raise ValueError
    except (UpbitAPIError, ValueError):
        return {"status": "error", "error": "Cannot verify the public Upbit pair directory. Retry later.", "instruments": []}
    return {"status": "ok", "query": market, "instruments": matches}


def get_quote(symbol: str, *, config: UpbitConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch the current ticker for a market (e.g. ``KRW-BTC``)."""
    cfg = config or load_config()
    market = _normalize_market(symbol)

    try:
        rows = _request(cfg, "GET", "/ticker", params={"markets": market}, authed=False)
    except UpbitAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": symbol}

    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        return {"status": "error", "error": "Missing Upbit ticker", "symbol": market, "quote": {}}
    row = rows[0]
    last = row.get("trade_price")
    if row.get("market") != market or not valid_price(last):
        return {"status": "error", "error": "Invalid Upbit ticker", "symbol": market, "quote": {}}
    # Use the last trade, not the server response time, as in the public probe.
    stamp = row.get("trade_timestamp")
    if not valid_ticker_time(stamp):
        return {"status": "error", "symbol": market, "quote": {},
                "error": "Upbit needs a trade timestamp within the past day. Check the clock and refresh the ticker."}
    result = {
        "status": "ok",
        "symbol": market,
        "quote": {
            "last": row.get("trade_price"),
            "time": str(stamp),
            "open": row.get("opening_price"),
            "high": row.get("high_price"),
            "low": row.get("low_price"),
            "prev_close": row.get("prev_closing_price"),
            "change_rate": row.get("signed_change_rate"),
            "volume_24h": row.get("acc_trade_volume_24h"),
        },
    }
    if not valid_spot_quote(result["quote"]):
        return {"status": "error", "error": "Inconsistent spot ticker. Refresh the quote.", "symbol": result["symbol"], "quote": {}}
    return result


#: Minute candle units Upbit serves without remapping to a different bar size.
_MINUTE_UNITS = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "240m": 240}


def get_historical_bars(
    symbol: str,
    *,
    config: UpbitConfig | None = None,
    period: str = "1d",
    limit: int = 200,
) -> dict[str, Any]:
    """Fetch historical OHLCV candles.

    ``period`` tokens: ``1m``/``3m``/``5m``/``15m``/``30m``/``60m``/``240m`` →
    minute candles; ``1d``/``1D`` → day candles; ``1w`` → week candles;
    ``1M`` → month candles. Unsupported periods fail closed instead of
    silently substituting a different bar size.
    """
    cfg = config or load_config()
    market = _normalize_market(symbol)
    token = period.strip()
    if int(limit) < 1:
        return {"status": "error", "error": "Invalid Upbit bar limit", "bars": []}
    capped_limit = min(int(limit), 200)  # Upbit caps a single call at 200 candles.

    if token in _MINUTE_UNITS:
        path = f"/candles/minutes/{_MINUTE_UNITS[token]}"
    elif token in ("1d", "1D"):
        path = "/candles/days"
    elif token == "1w":
        path = "/candles/weeks"
    elif token == "1M":
        path = "/candles/months"
    else:
        return {
            "status": "error",
            "error": (
                f"unsupported period: {period!r}; "
                f"supported: {sorted(_MINUTE_UNITS)} + ['1d', '1w', '1M']"
            ),
            "symbol": market,
        }

    try:
        rows = _request(
            cfg, "GET", path, params={"market": market, "count": capped_limit}, authed=False
        )
    except UpbitAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": market}

    if not isinstance(rows, list) or any(not isinstance(item, Mapping) or item.get("market") != market for item in rows):
        return {"status": "error", "error": "Invalid Upbit candle market", "bars": []}
    unit = _MINUTE_UNITS.get(token)
    if any(
        (type(item.get("unit")) is not int or item["unit"] != unit) if unit else "unit" in item
        for item in rows
    ):
        return {"status": "error", "error": "Unexpected Upbit candle period or UTC open. Retry the query.", "bars": []}
    bars = [_candle_to_dict(item) for item in reversed(rows)]
    if not valid_bars(bars, period=token, utc_strings=True):
        return {"status": "error", "error": "Missing or invalid Upbit candles", "bars": []}
    return {
        "status": "ok", "symbol": market, "period": period,
        "requested_limit": int(limit), "returned_count": len(bars),
        "bars": bars,
    }


def place_order(
    config: UpbitConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Place a PAPER-ONLY order on Upbit (simulated locally against a live quote).

    Upbit exposes no runtime paper/live discriminator, so this connector is
    structurally capped at paper: the very first check refuses any config whose
    ``environment`` is not ``paper``. There is therefore no live order path
    here, by design.

    Every order looks up the current live price and refuses if none is
    available. A market order fills at that price. A limit order fills only
    if it is immediately marketable against it -- a buy at ``min(limit,
    last)``, a sell at ``max(limit, last)`` -- and is refused otherwise, since
    this simulator has no order book to rest a non-marketable order on.

    Args:
        symbol: Market code, e.g. ``KRW-BTC``.
        side: ``buy`` or ``sell``.
        quantity: Base-currency quantity (e.g. BTC amount). Mutually exclusive
            with ``notional``, which is the more natural unit for Upbit market
            buys (KRW amount to spend).
        order_type: ``market`` or ``limit``.
        limit_price: Required for limit orders.
    """
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    market = _normalize_market(symbol)
    if not market:
        return {"status": "error", "error": "symbol is required"}

    side_token = str(side or "").strip().lower()
    if side_token not in ("buy", "sell"):
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}

    type_token = str(order_type or "").strip().lower()
    if type_token not in ("market", "limit"):
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}

    has_qty = quantity is not None
    has_notional = notional is not None
    if has_qty == has_notional:
        return {"status": "error", "error": "provide exactly one of quantity or notional"}
    if has_qty and float(quantity) <= 0:  # type: ignore[arg-type]
        return {"status": "error", "error": "quantity must be positive"}
    if has_notional and float(notional) <= 0:  # type: ignore[arg-type]
        return {"status": "error", "error": "notional must be positive"}

    if type_token == "limit" and limit_price is None:
        return {"status": "error", "error": "limit order requires limit_price"}

    # Paper-only: simulate locally against a live quote (Upbit has no
    # sandbox). Every order looks up the current price and refuses when none
    # is available -- a simulated fill with no price is not a fill; any
    # position or P&L built on it would be invented.
    quote = get_quote(market, config=cfg)
    last = _as_float(quote.get("quote", {}).get("last")) if quote.get("status") == "ok" else None
    if not last:
        return {
            "status": "error",
            "error": f"could not resolve a live quote for {market!r}; Upbit may not recognize this market",
            "symbol": market,
        }

    if type_token == "limit":
        limit = float(limit_price)  # type: ignore[arg-type]
        if side_token == "buy":
            if limit < last:
                return {
                    "status": "error",
                    "error": (
                        f"limit price {limit} would not fill against the current price {last}; "
                        "this simulator only fills orders that are immediately marketable"
                    ),
                    "symbol": market,
                }
            fill_price = min(limit, last)
        else:
            if limit > last:
                return {
                    "status": "error",
                    "error": (
                        f"limit price {limit} would not fill against the current price {last}; "
                        "this simulator only fills orders that are immediately marketable"
                    ),
                    "symbol": market,
                }
            fill_price = max(limit, last)
    else:
        fill_price = last

    filled_qty = float(notional) / fill_price if has_notional else float(quantity)  # type: ignore[arg-type]

    return {
        "status": "ok",
        "order_id": f"{_PAPER_ORDER_PREFIX}{market}-{side_token}-{uuid.uuid4().hex[:8]}",
        "symbol": market,
        "side": side_token,
        "profile": cfg.profile,
        "is_paper": True,
        "paper_guard": "simulated_locally",
        "order_type": type_token,
        "quantity": filled_qty,
        "limit_price": float(limit_price) if type_token == "limit" else None,  # type: ignore[arg-type]
        "fill_price": fill_price,
        "order_status": "simulated_fill",
    }


def cancel_order(
    config: UpbitConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Refuse cancellation because Upbit simulation has no pending orders.

    Like :func:`place_order`, the first check refuses any non-paper config —
    this connector never reaches a live order, so it never cancels one.
    """
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    clean_id = str(order_id or "").strip()
    if not clean_id:
        return {"status": "error", "error": "order_id is required"}
    if not clean_id.startswith(_PAPER_ORDER_PREFIX):
        # get_open_orders reads the real account, so a real order's id can
        # arrive here; acknowledging it would report a cancel that never
        # happened while the real order keeps working.
        return {
            "status": "error",
            "error": (
                f"order {clean_id!r} was not issued by this paper simulator, so it "
                "cannot be cancelled here; cancel a real order on Upbit directly"
            ),
        }

    return {"status": "error", "error_code": "no_pending_order",
            "error": "Upbit paper orders fill immediately or are refused. No pending order can be cancelled."}


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_jwt() -> ModuleType:
    try:
        import jwt  # type: ignore
    except ModuleNotFoundError as exc:
        raise UpbitDependencyError(
            "PyJWT is not installed; run `pip install \"vibe-trading-ai[upbit]\"`."
        ) from exc
    return jwt


def _accounts(cfg: UpbitConfig) -> list[Any]:
    return _request(cfg, "GET", "/accounts")


def _auth_headers(cfg: UpbitConfig, params: Mapping[str, Any] | None) -> dict[str, str]:
    jwt = _require_jwt()
    if not cfg.access_key or not cfg.secret_key:
        raise UpbitConfigError(
            "Upbit connector not configured: set access_key and secret_key "
            "in ~/.vibe-trading/upbit.json or via environment."
        )
    payload: dict[str, Any] = {"access_key": cfg.access_key, "nonce": str(uuid.uuid4())}
    if params:
        query_string = urlencode(list(params.items()), doseq=True)
        payload["query_hash"] = hashlib.sha512(query_string.encode("utf-8")).hexdigest()
        payload["query_hash_alg"] = "SHA512"
    token = jwt.encode(payload, cfg.secret_key, algorithm="HS512")
    if isinstance(token, bytes):  # PyJWT < 2.0 returned bytes
        token = token.decode("utf-8")
    return {"Authorization": f"Bearer {token}"}


def _request(
    cfg: UpbitConfig,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    authed: bool = True,
) -> Any:
    """Run an HTTP request and normalize Upbit failure modes."""
    if authed:
        missing = _missing_fields(cfg)
        if missing:
            raise UpbitConfigError(f"Upbit connector not configured: missing {', '.join(missing)}.")
    headers = {"Accept": "application/json"}
    if authed:
        headers.update(_auth_headers(cfg, params))

    try:
        response = requests.request(
            method.upper(),
            f"{UPBIT_API_URL}{path}",
            headers=headers,
            params=dict(params or {}),
            timeout=cfg.timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise UpbitAPIError(f"Upbit request failed ({type(exc).__name__}). Check connectivity.") from None

    if 300 <= response.status_code < 400:
        raise UpbitAPIError("Upbit redirect refused. Check the configured endpoint.")
    if response.status_code in (401, 403):
        raise UpbitAPIError("Upbit API authentication failed: check access_key/secret_key.")
    if response.status_code >= 400:
        raise UpbitAPIError(f"Upbit API returned HTTP {response.status_code}: {_error_message(response)}")
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise UpbitAPIError("Upbit API returned invalid JSON.") from exc


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip() or response.reason or "request failed"
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            return str(error.get("message") or error.get("name") or payload)
    return str(payload)


def _missing_fields(cfg: UpbitConfig) -> list[str]:
    missing = []
    if not cfg.access_key:
        missing.append("access_key")
    if not cfg.secret_key:
        missing.append("secret_key")
    return missing


def _public_config(cfg: UpbitConfig) -> dict[str, Any]:
    data = asdict(cfg)
    if data.get("access_key"):
        data["access_key"] = data["access_key"][:8] + "***"
    if data.get("secret_key"):
        data["secret_key"] = "***redacted***"
    return data


def _normalize_market(symbol: str | None) -> str:
    """Normalize a market code: uppercase, ``/`` → ``-`` (Upbit uses ``QUOTE-BASE``)."""
    return str(symbol or "").strip().upper().replace("/", "-")


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _order_to_dict(item: dict[str, Any]) -> dict[str, Any]:
    identifier, market = item.get("uuid"), item.get("market")
    side, kind = item.get("side"), item.get("ord_type")
    if (not isinstance(identifier, str) or not identifier.strip()
            or not isinstance(market, str) or not re.fullmatch("[A-Z0-9]+-[A-Z0-9]+", market)
            or side not in ("bid", "ask") or kind not in ("limit", "market", "price", "best")
            or (kind == "price" and side != "bid") or (kind == "market" and side != "ask")):
        raise UpbitAPIError("Invalid Upbit order identity or type. Check the broker response.")

    def amount(key, required=False):
        if item.get(key) is None and not required:
            return None
        try:
            value = Decimal(str(item.get(key)))
        except InvalidOperation:
            raise UpbitAPIError(f"Missing or invalid Upbit {key}. Retry the inquiry.") from None
        if not value.is_finite() or value < 0 or Decimal(str(float(value))) != value:
            raise UpbitAPIError(f"Invalid Upbit {key}. Check the order precision.")
        return value

    # A market or best bid specifies funds to spend, not a unit price.
    spend = side == "bid" and kind in ("price", "best")
    quantity = amount("volume", required=not spend)
    remaining = amount("remaining_volume")
    filled = amount("executed_volume", required=True)
    price = amount("price", required=spend or kind == "limit")
    funds = amount("executed_funds")
    fee = amount("paid_fee")
    if (quantity is not None and (quantity <= 0 or filled + (remaining or 0) > quantity)
            or price is not None and price <= 0
            or item.get("state") == "done" and (not filled or (remaining or 0) > 0)
            or funds is not None and bool(funds) != bool(filled)):
        raise UpbitAPIError("Inconsistent Upbit order quantities or price. Retry the inquiry.")
    return {
        "order_id": identifier.strip(), "symbol": market, "side": side, "order_type": kind,
        "price": float(price) if kind == "limit" else None,
        "limit_price": float(price) if kind == "limit" else None,
        "requested_funds": float(price) if spend else None,
        "currency": market.split("-")[0],
        "quantity": float(quantity) if quantity is not None else None,
        "remaining_quantity": float(remaining) if remaining is not None else None,
        "executed_quantity": float(filled),
        "executed_funds": float(funds) if funds is not None else None,
        "fee": float(fee) if fee is not None else None,
        "status": item.get("state"), "created_at": item.get("created_at"),
    }


def _candle_to_dict(item: Any) -> dict[str, Any]:
    return {
        "time": item.get("candle_date_time_utc"),
        "open": item.get("opening_price"),
        "high": item.get("high_price"),
        "low": item.get("low_price"),
        "close": item.get("trade_price"),
        "volume": item.get("candle_acc_trade_volume"),
    }
