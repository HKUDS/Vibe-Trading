"""Read-only + order Dhan connector via the official ``dhanhq`` SDK.

Wraps ``DhanHQ`` client for account, positions, orders, quotes, and historical
data. Directory lookups resolve NSE and BSE equities. Shared quote and
history calls require numeric NSE equity IDs.

Paper-vs-live: Dhan has no sandbox environment. Paper mode uses the same API
for market data reads but simulates orders locally. Non-paper profiles permit
reads only; order methods refuse them before any SDK call.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import math
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.trading.local_orders import LocalOrders

CONFIG_FILENAME = "dhan.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

DHAN_API_URL = "https://api.dhan.co"

#: Returned by order methods when a non-paper config reaches them. Dhan exposes
#: no runtime paper/live discriminator (same token reads the same account), so —
#: following the Longbridge precedent — the connector is structurally capped at
#: paper and never opens a live order path.
_local = LocalOrders("dhan")
simulated_orders = _local.simulated_orders

_PAPER_ONLY_ERROR = (
    "Dhan connector is paper-only: it exposes no runtime paper/live "
    "discriminator, so live order placement is not supported. Use a "
    "dhan-paper-* profile."
)


class DhanDependencyError(RuntimeError):
    """Raised when the optional ``dhanhq`` package is not installed."""


class DhanConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


# ---------------------------------------------------------------------------
# NSE instrument constants for F&O
# ---------------------------------------------------------------------------

#: NSE exchange segment codes used by Dhan API.
class DhanSegment:
    NSE_EQ = "NSE_EQ"
    NSE_FNO = "NSE_FNO"
    BSE_EQ = "BSE_EQ"
    BSE_FNO = "BSE_FNO"
    MCX_COMM = "MCX_COMM"
    CUR = "CUR"


#: Common NIFTY/BANKNIFTY security IDs (Dhan uses numeric security IDs).
NIFTY_SECURITY_ID = "13"      # NIFTY 50 index
BANKNIFTY_SECURITY_ID = "25"  # BANK NIFTY index


@dataclass(frozen=True)
class DhanConfig:
    """Dhan connector connection settings.

    Args:
        client_id: Dhan client ID (visible on dhan.co dashboard).
        access_token: Dhan API access token (generated from dhan.co).
        profile: ``paper``, ``live-readonly`` or ``live``.
        timeout: Network timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    client_id: str = ""
    access_token: str = ""
    profile: str = "paper"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "DhanConfig":
        """Build a config from a JSON-like mapping."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise DhanConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        return cls(
            client_id=str(payload.get("client_id") or "").strip(),
            access_token=str(payload.get("access_token") or "").strip(),
            profile=profile,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        client_id: str | None = None,
        access_token: str | None = None,
        profile: str | None = None,
    ) -> "DhanConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if client_id is not None:
            payload["client_id"] = client_id
        if access_token is not None:
            payload["access_token"] = access_token
        if profile is not None:
            payload["profile"] = profile
        return DhanConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        return self.environment == "paper"


_OVERRIDE_KEYS = ("client_id", "access_token", "profile")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "DhanConfig":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = DhanConfig.from_mapping(base)
    clean = {
        k: v
        for k, v in dict(overrides or {}).items()
        if k in _OVERRIDE_KEYS and v not in (None, "")
    }
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> DhanConfig:
    path = config_path()
    if not path.exists():
        return DhanConfig()
    try:
        return DhanConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise DhanConfigError(f"invalid Dhan config at {path}: {exc}") from exc


def save_config(config: DhanConfig) -> Path:
    return save_private_config(config_path(), config)


def dhan_available() -> bool:
    """Check the loader's SDK and saved account configuration.

    Returns:
        Whether the required imports and local credential fields exist.
    """
    return _installed() and not _missing_fields(load_config())


def _installed() -> bool:
    try:
        _require_dhan()
        return True
    except DhanDependencyError:
        return False


# ---------------------------------------------------------------------------
# Five read operations + order placement
# ---------------------------------------------------------------------------


def check_status(config: DhanConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness and config completeness."""
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "dhanhq", "installed": _installed()},
        "paper_guard": "simulated_locally",
        "host": DHAN_API_URL,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Dhan connector not configured: missing {', '.join(missing)}."
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = "Optional dependency missing: install with `pip install dhanhq==2.3.0`."
        return report

    try:
        result = get_account_snapshot(cfg)
        if result["status"] != "ok":
            return {**report, **result}
    except Exception:
        report["status"] = "error"
        report["error"] = "Dhan read failed. Check the SDK, network and access token."
        return report

    report["account"] = {
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
    }
    report["connection_state"] = "account_checked"
    return report


def get_account_snapshot(config: DhanConfig | None = None) -> dict[str, Any]:
    """Fetch fund limits (account summary) for the configured account."""
    cfg = config or load_config()
    client = _dhan_client(cfg)
    funds = _data(client.get_fund_limits())
    if not isinstance(funds, dict):
        return _read_error()
    available = funds.get("availableBalance", funds.get("availabelBalance"))
    if not _number(available) or (funds.get("dhanClientId") is not None
                                  and str(funds["dhanClientId"]) != cfg.client_id):
        return _read_error()

    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "host": DHAN_API_URL,
        "account": {
            "currency": "INR",
            "available_margin": available,
            "used_margin": funds.get("utilizedAmount"),
            "collateral": funds.get("collateralAmount"),
        },
    }


def get_positions(config: DhanConfig | None = None) -> dict[str, Any]:
    """Fetch current positions."""
    cfg = config or load_config()
    client = _dhan_client(cfg)
    positions = _book(client.get_positions(), cfg.client_id)
    if positions is None:
        return _read_error()

    rows = []
    for item in positions:
        if not item.get("tradingSymbol") or not _number(item.get("netQty")):
            return _read_error()
        rows.append({
            "symbol": item.get("tradingSymbol", ""),
            "security_id": item.get("securityId", ""),
            "exchange_segment": item.get("exchangeSegment", ""),
            "product_type": item.get("productType", ""),
            "quantity": item["netQty"],
            "average_cost": item.get("costPrice"),
            "current_price": item.get("currentPrice"),
            "realized_pnl": item.get("realizedProfit"),
            "unrealized_pnl": item.get("unrealizedProfit"),
            "day_buy_qty": item.get("dayBuyQty", 0),
            "day_sell_qty": item.get("daySellQty", 0),
        })

    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "positions": rows,
    }


def get_open_orders(
    config: DhanConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    """Fetch open orders and optionally executed trades."""
    cfg = config or load_config()
    client = _dhan_client(cfg)
    try:
        orders = _book(client.get_order_list(), cfg.client_id)
    except Exception:
        return _read_error()
    if orders is None:
        return _read_error()

    open_orders = []
    expected = {}
    for item in orders:
        order_id = _identifier(item.get("orderId"))
        status = str(item.get("orderStatus", "")).upper()
        if not order_id or order_id in expected:
            return _read_error()
        filled = item.get("filledQty", item.get("filled_qty"))
        quantity = item.get("quantity")
        if (quantity is not None and not _whole(quantity, minimum=1)
                or filled is not None and not _whole(filled, minimum=0)
                or filled is not None and quantity is not None and int(filled) > int(quantity)):
            return _read_error()
        if status in ("TRADED", "FILLED"):
            if quantity is not None and filled is not None and int(filled) != int(quantity):
                return _read_error()
            filled = quantity if quantity is not None else filled
        elif status in ("PENDING", "TRANSIT", "OPEN", "PART_TRADED", "CONFIRM"):
            if status == "PART_TRADED" and filled is not None and int(filled) == 0:
                return _read_error()
            open_orders.append(_order_to_dict(item))
        elif status not in ("CANCELLED", "CANCELED", "REJECTED", "EXPIRED"):
            return _read_error()
        minimum = 1 if status in ("PART_TRADED", "TRADED", "FILLED") else 0
        expected[order_id] = max(minimum, int(filled) if filled is not None else 0)

    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "open_orders": open_orders,
        "execution_scope": "dhan_today",
    }
    if include_executions:
        try:
            trades = _book(client.get_trade_book(), cfg.client_id)
        except Exception:
            return _read_error()
        if trades is None:
            return _read_error()
        executions = []
        seen = set()
        for trade in trades:
            row = _fill(trade)
            if row is None:
                return _read_error()
            key = (row["exchange_segment"], row["order_id"], row["trade_id"])
            if key in seen:
                return _read_error()
            seen.add(key)
            executions.append(row)
            # The trade book is read second and can contain newer fills.
            if row["order_id"] in expected:
                expected[row["order_id"]] -= row["quantity"]
        if any(remaining > 0 for remaining in expected.values()):
            return _read_error()
        result["executions"] = executions
    return result


def _identifier(value):
    if isinstance(value, str):
        return value.strip()
    return str(value) if type(value) is int and value > 0 else ""


def _whole(value, *, minimum):
    if isinstance(value, str):
        return value.isascii() and value.isdigit() and len(value) <= 18 and int(value) >= minimum
    return type(value) in (float, int) and _number(value) and value >= minimum and value == int(value)


def _fill(item):
    order = _identifier(item.get("orderId"))
    trade = _identifier(item.get("exchangeTradeId"))
    security = _identifier(item.get("securityId"))
    exchange = item.get("exchangeSegment")
    side = item.get("transactionType")
    quantity = item.get("tradedQuantity")
    price = item.get("tradedPrice")
    if (not order or not trade or not _security_id(security) or not isinstance(exchange, str)
            or not exchange.strip() or side not in ("BUY", "SELL")
            or not _whole(quantity, minimum=1) or not _positive(price)):
        return None
    symbol = item.get("tradingSymbol")
    stamp = item.get("exchangeTime")
    return dict(order_id=order, trade_id=trade, security_id=security, exchange_segment=exchange.strip(),
                symbol=symbol.strip() if isinstance(symbol, str) and symbol.strip() else security,
                side=side.lower(), quantity=int(quantity), price=float(price),
                filled_at=stamp if isinstance(stamp, str) else None)


def get_quote(
    symbol: str,
    *,
    config: DhanConfig | None = None,
    security_id: str | None = None,
    exchange_segment: str = "NSE_EQ",
) -> dict[str, Any]:
    """Fetch LTP + OHLC for a symbol.

    Dhan requires numeric ``security_id`` + ``exchange_segment`` for quotes.
    If ``security_id`` is not provided, attempt to use ``symbol`` as the ID.
    """
    cfg = config or load_config()
    sec_id = str(security_id or symbol).strip()
    segment = exchange_segment.strip().upper()
    if not _security_id(sec_id):
        return {"status": "error", "error": "Use a numeric Dhan security ID.", "symbol": symbol}
    client = _dhan_client(cfg)
    payload = _data(client.quote_data({segment: [int(sec_id)]}))
    if isinstance(payload, dict) and "data" in payload:
        payload = payload["data"] if payload.get("status") == "success" else None
    group = payload.get(segment) if isinstance(payload, dict) else None
    item = group.get(sec_id) if isinstance(group, dict) else None
    if not isinstance(item, dict) or not _positive(item.get("last_price")):
        return _read_error(symbol)
    ohlc = item.get("ohlc")
    if (not isinstance(ohlc, dict)
            or not all(_positive(ohlc.get(k)) for k in ("open", "high", "low", "close"))
            or float(ohlc["low"]) > float(ohlc["high"])
            or ("volume" in item and (not _number(item["volume"]) or float(item["volume"]) < 0))):
        return _read_error(symbol)
    return {
        "status": "ok",
        "symbol": symbol,
        "security_id": sec_id,
        "exchange_segment": segment,
        "quote": {
            "ltp": item["last_price"],
            "last": item["last_price"],
            **{key: ohlc[key] for key in ("open", "high", "low", "close")},
            "volume": item.get("volume"),
        },
    }


#: Periods Dhan can serve without silently remapping to a different bar size.
_SUPPORTED_PERIODS = frozenset({"1m", "5m", "15m", "30m", "1d", "1D"})


def _directory_location(location: str, segment: str) -> bool:
    """Accept only the selected public file and Dhan's temporary S3 query fields."""
    from urllib.parse import parse_qsl

    origin = f"https://s3.ap-south-1.amazonaws.com/dhan-prod-images/api-data/scrip-master_{segment}.csv"
    path, sep, query = location.partition("?")
    if path != origin or "#" in query:
        return False
    if not sep:
        return True
    fields = {"X-Amz-" + key for key in (
        "Algorithm", "Credential", "Date", "Expires", "Security-Token", "Signature", "SignedHeaders",
    )}
    params = parse_qsl(query, keep_blank_values=True, max_num_fields=len(fields))
    return len(params) == len(fields) and {key for key, value in params if value} == fields


def _equity_directory(segment: str) -> str:
    import requests

    target = f"{DHAN_API_URL}/v2/instrument/{segment}"
    with requests.Session() as client:
        client.trust_env = False
        for attempt in range(2):
            with client.get(target, timeout=DhanConfig().timeout, allow_redirects=False) as response:
                if response.status_code == 200:
                    return response.content.decode("utf-8-sig")
                target = response.headers.get("Location", "")
                if attempt or response.status_code != 302 or not _directory_location(target, segment):
                    break
                client.cookies.clear()
    raise ValueError("Unexpected Dhan directory response. Check the equity segment and retry.")


def search_instruments(query: str, *, limit: int = 10) -> dict[str, Any]:
    """Look up an exact Indian equity listing in the public security master.

    Args:
        query: Exchange-qualified ticker (.NS or .BO), or a numeric BSE code with .BO.
        limit: Maximum result count. An exact match yields at most one row.

    Returns:
        Exchange-qualified instrument and segment-specific security ID, or no match.

    Raises:
        ValueError: The directory is malformed or unavailable.
    """
    import csv
    import io
    import requests

    result = {"status": "ok", "query": query, "instruments": []}
    symbol = query.strip().upper()
    match = re.fullmatch(r"([A-Z0-9][A-Z0-9&_-]{0,39})\.(NS|BO)", symbol)
    if not match or limit < 1:
        return result
    ticker, suffix = match.groups()
    venue = "NSE" if suffix == "NS" else "BSE"
    # The full compact master also contains every derivative contract. Use
    # the smaller equity segment for interactive searches within the gateway.
    segment = venue + "_EQ"
    try:
        text = _equity_directory(segment)
    except (requests.RequestException, ValueError):
        # A signed directory URL must never become part of an error report.
        raise ValueError("Unexpected Dhan directory response. Check connectivity and retry.") from None
    rows = csv.DictReader(io.StringIO(text), strict=True)
    required = {"EXCH_ID", "SEGMENT", "SECURITY_ID", "INSTRUMENT", "UNDERLYING_SYMBOL"}
    if not required.issubset(rows.fieldnames or []):
        raise ValueError("Dhan equity directory is missing identifiers")
    matches = set()
    for row in rows:
        if (row["EXCH_ID"], row["SEGMENT"], row["INSTRUMENT"]) != (venue, "E", "EQUITY"):
            continue
        number = row["SECURITY_ID"] or ""
        name = (row["UNDERLYING_SYMBOL"] or "").strip().upper()
        if ticker == name or (venue == "BSE" and ticker == number):
            if not name or not _security_id(number):
                raise ValueError("Invalid Dhan equity identifier")
            matches.add((number, name))
    if len(matches) == 1:
        number, _ = matches.pop()
        result["instruments"].append({
            "symbol": symbol, "exchange": venue, "exchange_segment": segment,
            "security_id": number, "market": "india_equity", "type": "stock",
        })
    return result


def resolve_equity_ids(listings: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Resolve exact exchange listings once per history batch without saving the master.

    Args:
        listings: Exchange and uppercase ticker pairs, or BSE numeric scrip codes.

    Returns:
        Only listings with a unique matching equity security ID.

    Raises:
        DhanDependencyError: The SDK is missing.
        ValueError: The compact master lacks the required columns.
        requests.RequestException: The public master could not be downloaded.
    """
    import csv
    import io
    import requests

    url = _require_dhan().Security.COMPACT_CSV_URL
    with requests.get(url, timeout=DhanConfig().timeout) as response:
        response.raise_for_status()
        rows = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    required = {"SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_SMST_SECURITY_ID",
                "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL"}
    if not required.issubset(rows.fieldnames or []):
        raise ValueError("Dhan compact master is missing equity identifiers")
    matches = {}
    for row in rows:
        if row["SEM_SEGMENT"] != "E" or row["SEM_INSTRUMENT_NAME"] != "EQUITY":
            continue
        venue = row["SEM_EXM_EXCH_ID"]
        number = row["SEM_SMST_SECURITY_ID"] or ""
        if venue not in {"NSE", "BSE"} or not _security_id(number):
            continue
        ticker = (row["SEM_TRADING_SYMBOL"] or "").strip().upper()
        names = (ticker, number) if venue == "BSE" else (ticker,)
        for name in names:
            key = (venue, name)
            if name and key in listings:
                matches.setdefault(key, set()).add(number)
    return {key: next(iter(ids)) for key, ids in matches.items() if len(ids) == 1}


def get_historical_bars(
    symbol: str,
    *,
    config: DhanConfig | None = None,
    security_id: str | None = None,
    exchange_segment: str = "NSE_EQ",
    instrument_type: str = "EQUITY",
    period: str = "1d",
    limit: int = 90,
) -> dict[str, Any]:
    """Fetch historical OHLCV bars.

    ``period`` tokens: ``1m``, ``5m``, ``15m``, ``30m`` → intraday candles.
    ``1d`` / ``1D`` → daily candles. Dhan's intraday data is limited to last 5
    trading days; daily goes back much further. Unsupported periods (including
    ``1H`` / ``4H``) fail closed instead of silently substituting daily bars.
    """
    cfg = config or load_config()

    sec_id = str(security_id or symbol).strip()
    segment = exchange_segment.strip().upper()
    token = period.strip()
    if token not in _SUPPORTED_PERIODS:
        return {
            "status": "error",
            "error": (
                f"unsupported period: {period!r}; "
                f"supported: {sorted(_SUPPORTED_PERIODS)}"
            ),
            "symbol": symbol,
        }
    intraday = token in ("1m", "5m", "15m", "30m")

    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    if not _security_id(sec_id):
        return {"status": "error", "error": "Use a numeric Dhan security ID.", "symbol": symbol}
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        return {"status": "error", "error": "Use a positive bar limit.", "symbol": symbol}
    client = _dhan_client(cfg)
    to_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    from_date = to_date - timedelta(days=5 if intraday else min(limit * 2, 365))
    request = dict(security_id=sec_id, exchange_segment=segment, instrument_type=instrument_type,
                   from_date=from_date.isoformat(), to_date=to_date.isoformat())
    response = (client.intraday_minute_data(**request, interval=int(token[:-1])) if intraday
                else client.historical_daily_data(**request))
    data = _data(response)
    keys = ("timestamp", "open", "high", "low", "close", "volume")
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in keys):
        return _read_error(symbol)
    if len({len(data[k]) for k in keys}) != 1 or not data["timestamp"]:
        return _read_error(symbol)
    bars = []
    for stamp, op, high, low, close, volume in zip(*(data[k] for k in keys), strict=True):
        if (type(stamp) is not int or stamp <= 0 or (bars and stamp <= bars[-1]["time"])
                or not all(_positive(v) for v in (op, high, low, close))
                or not all(float(low) <= float(v) <= float(high) for v in (op, close))
                or not _number(volume) or float(volume) < 0):
            return _read_error(symbol)
        bars.append(dict(time=stamp, open=op, high=high, low=low, close=close, volume=volume))

    return {
        "status": "ok",
        "symbol": symbol,
        "security_id": sec_id,
        "period": period,
        "bars": bars[-limit:],
    }


def place_order(
    config: DhanConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    security_id: str | None = None,
    exchange_segment: str = "NSE_EQ",
    product_type: str = "INTRADAY",
) -> dict[str, Any]:
    """Place a PAPER-ONLY order on Dhan (simulated locally).

    Dhan exposes no runtime paper/live discriminator, so this connector is
    structurally capped at paper: the very first check refuses any config whose
    ``environment`` is not ``paper``. There is therefore no live order path
    here, by design. Paper orders are simulated locally — Dhan has no sandbox.

    Args:
        symbol: Trading symbol or security ID.
        side: ``buy`` or ``sell``.
        quantity: Number of shares/lots.
        order_type: ``market`` or ``limit``.
        limit_price: Required for limit orders.
        security_id: Dhan numeric security ID.
        exchange_segment: NSE_EQ, NSE_FNO, BSE_EQ, etc.
        product_type: INTRADAY, CNC (delivery), MARGIN.
    """
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return {"status": "error", "error": "symbol is required"}

    side_token = str(side or "").strip().upper()
    if side_token not in ("BUY", "SELL"):
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}

    type_token = str(order_type or "").strip().upper()
    if type_token not in ("MARKET", "LIMIT"):
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}

    try:
        amount = Decimal(str(quantity))
        valid_quantity = amount.is_finite() and amount >= 1 and amount == amount.to_integral_value()
    except (InvalidOperation, ValueError):
        valid_quantity = False
    if not valid_quantity:
        return {
            "status": "error",
            "error": "quantity must be a positive whole number of shares",
        }

    kind = str(order_type or "").strip().lower()
    return _local.place(
        cfg, symbol=clean_symbol, side=side_token.lower(), quantity=int(amount), notional=notional,
        order_type=kind, limit_price=limit_price, time_in_force=time_in_force,
        security_id=str(security_id or symbol).strip(), exchange_segment=exchange_segment, product_type=product_type,
    )


def cancel_order(
    config: DhanConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel a PAPER-ONLY order on Dhan (simulated locally).

    Like :func:`place_order`, the first check refuses any non-paper config —
    this connector never reaches a live order, so it never cancels one.
    """
    cfg = config or load_config()

    # ---- HARD GUARD: structurally paper-only (must run before anything) ----
    if not cfg.is_paper:
        return {"status": "error", "error": _PAPER_ONLY_ERROR}

    return _local.cancel(cfg, order_id, symbol)


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_dhan() -> ModuleType:
    try:
        import dhanhq  # type: ignore
    except ImportError as exc:
        raise DhanDependencyError(
            "dhanhq is not installed; run `pip install dhanhq==2.3.0`."
        ) from exc
    if not hasattr(dhanhq, "DhanContext"):
        raise DhanDependencyError("Install dhanhq==2.3.0 for the DhanContext API.")
    return dhanhq


def _dhan_client(cfg: DhanConfig):
    sdk = _require_dhan()

    if not cfg.client_id or not cfg.access_token:
        raise DhanConfigError(
            "Dhan connector not configured: set client_id and access_token "
            "in ~/.vibe-trading/dhan.json or via environment."
        )
    context = sdk.DhanContext(cfg.client_id, cfg.access_token)
    context.get_dhan_http().timeout = cfg.timeout
    return sdk.dhanhq(context)


def _missing_fields(cfg: DhanConfig) -> list[str]:
    missing = []
    if not cfg.client_id:
        missing.append("client_id")
    if not cfg.access_token:
        missing.append("access_token")
    return missing


def _public_config(cfg: DhanConfig) -> dict[str, Any]:
    data = asdict(cfg)
    if data.get("access_token"):
        data["access_token"] = "***"
    return data


def _read_error(symbol=None):
    error = {"status": "error", "error": "Dhan read failed or returned invalid data. Check access and retry."}
    if symbol is not None:
        error["symbol"] = symbol
    return error


def _data(reply):
    return reply.get("data") if isinstance(reply, dict) and reply.get("status") == "success" else None


def _book(reply, client_id):
    rows = _data(reply)
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and str(row.get("dhanClientId", client_id)) == client_id for row in rows
    ):
        return None
    return rows


def _security_id(value):
    return value.isascii() and value.isdigit() and len(value) <= 18 and not value.startswith("0")


def _number(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _positive(value):
    return _number(value) and float(value) > 0


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": str(item.get("orderId", "")),
        "symbol": item.get("tradingSymbol", ""),
        "security_id": item.get("securityId", ""),
        "side": str(item.get("transactionType") or "").lower(),
        "order_type": str(item.get("orderType") or "").lower(),
        "quantity": item.get("quantity", 0),
        "filled_qty": item.get("filledQty", item.get("filled_qty")),
        "price": item.get("price", 0),
        "status": item.get("orderStatus", ""),
        "exchange_segment": item.get("exchangeSegment", ""),
        "product_type": item.get("productType", ""),
    }
