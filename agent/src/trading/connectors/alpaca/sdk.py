"""Alpaca connector via the official ``alpaca-py`` SDK — with opt-in TAP routing.

Exposes the five reads (account/positions/orders via ``TradingClient``,
quote/bars via ``StockHistoricalDataClient``) plus order placement and cancel.

Credential isolation (opt-in): when TAP is configured (``TAP_PROXY_URL`` +
``TAP_AGENT_KEY``), the **entire** broker egress — reads, order placement, and
cancel — is routed through the TAP proxy instead of the SDK. Writes (place /
cancel) block on human approval; reads are GETs that TAP auto-approves. The
Alpaca secret then lives only in TAP (referenced by ``<CREDENTIAL:...>``
placeholders, injected server-side), so the agent process holds no key and needs
no ``alpaca-py``. With no TAP env the connector keeps its unchanged direct-SDK
path.

Paper-vs-live is structural: ``profile == "paper"`` uses host
``paper-api.alpaca.markets`` and the paper key pair; a live profile uses
``api.alpaca.markets`` and the live key pair. A paper key cannot reach the live
host, so the configured profile — recorded as ``paper`` in every payload — is the
authoritative discriminator.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import hashlib
import json
import math
import os
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping
from urllib.parse import urlencode
from uuid import UUID

from src.trading.order_terms import order_terms_error, write_profile_error
from src.config.paths import get_runtime_root
from src.trading import tap_forward
from src.trading.equity_orders import alpaca_commitment

CONFIG_FILENAME = "alpaca.json"

# Name of the TAP credential holding the Alpaca {key_id, secret_key} pair.
# Overridable so a deployment can use a differently-named credential.
TAP_ALPACA_CREDENTIAL_ENV = "TAP_ALPACA_CREDENTIAL"
DEFAULT_TAP_ALPACA_CREDENTIAL = "alpaca"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

PAPER_HOST = "https://paper-api.alpaca.markets"
LIVE_HOST = "https://api.alpaca.markets"
# Market-data API host (quote/bars). Same host for paper and live — only the
# trading API splits paper/live — reached with the same key pair, so the one
# ``alpaca`` TAP credential covers it (with ``data.alpaca.markets`` as a second
# ``allowed_hosts`` entry).
DATA_HOST = "https://data.alpaca.markets"


class AlpacaDependencyError(RuntimeError):
    """Raised when the optional ``alpaca-py`` package is not installed."""


class AlpacaConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


@dataclass(frozen=True)
class AlpacaConfig:
    """Alpaca connector connection settings.

    Args:
        api_key: Alpaca API key id (paper and live use different keys).
        secret_key: Alpaca API secret key.
        profile: ``paper``, ``live-readonly`` or ``live``.
        feed: Market-data feed, ``iex`` (free) or ``sip`` (paid).
        timeout: Network timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    api_key: str = ""
    secret_key: str = ""
    profile: str = "paper"
    feed: str = "iex"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "AlpacaConfig":
        """Build a config from a JSON-like mapping, normalizing the profile."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise AlpacaConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        feed = str(payload.get("feed") or "iex").strip().lower()
        if feed not in ("iex", "sip"):
            raise AlpacaConfigError("feed must be 'iex' or 'sip'")
        return cls(
            api_key=str(payload.get("api_key") or "").strip(),
            secret_key=str(payload.get("secret_key") or "").strip(),
            profile=profile,
            feed=feed,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        api_key: str | None = None,
        secret_key: str | None = None,
        profile: str | None = None,
        feed: str | None = None,
    ) -> "AlpacaConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if api_key is not None:
            payload["api_key"] = api_key
        if secret_key is not None:
            payload["secret_key"] = secret_key
        if profile is not None:
            payload["profile"] = profile
        if feed is not None:
            payload["feed"] = feed
        return type(self).from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        """Return whether this profile targets the paper host/key."""
        return self.environment == "paper"

    @property
    def host(self) -> str:
        """Return the REST host this profile connects to."""
        return PAPER_HOST if self.is_paper else LIVE_HOST


TAP_VAULT_CONFLICT = "TAP cannot use this Alpaca vault binding. Select a separate TAP connection."


class VaultAlpacaConfig(AlpacaConfig):
    """A named connection whose credentials cannot be replaced by proxy credentials."""


def _uses_tap(cfg: AlpacaConfig) -> bool:
    enabled = tap_forward.tap_enabled()
    if enabled and isinstance(cfg, VaultAlpacaConfig):
        raise ValueError(TAP_VAULT_CONFLICT)
    return enabled


_OVERRIDE_KEYS = ("api_key", "secret_key", "profile", "feed")


def build_config(profile_config: Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> "AlpacaConfig":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = AlpacaConfig.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level Alpaca config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> AlpacaConfig:
    """Load Alpaca settings from ``~/.vibe-trading/alpaca.json``."""
    path = config_path()
    if not path.exists():
        return AlpacaConfig()
    try:
        return AlpacaConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise AlpacaConfigError(f"invalid Alpaca config at {path}: {exc}") from exc


def save_config(config: AlpacaConfig) -> Path:
    """Persist Alpaca settings with owner-only permissions."""
    return save_private_config(config_path(), config)


# ---------------------------------------------------------------------------
# TAP routing (opt-in credential isolation)
# ---------------------------------------------------------------------------

# The REST market-data API abbreviates quote/bar keys where the alpaca-py models
# expose full names; the mappers read the full names, so quote/bars responses
# fetched via TAP are aliased back before mapping. The trading API (account /
# positions / orders) already uses the full names, so it needs no aliasing.
_QUOTE_KEY_ALIASES = {"bp": "bid_price", "ap": "ask_price", "bs": "bid_size", "as": "ask_size", "t": "timestamp"}
_BAR_KEY_ALIASES = {"t": "timestamp", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"}


def _tap_cred_headers() -> dict[str, str]:
    """Placeholder headers TAP resolves server-side — never a raw key.

    The one multi-secret ``alpaca`` credential (fields ``key_id`` + ``secret_key``)
    backs both the order write and every read; the name is overridable via
    ``TAP_ALPACA_CREDENTIAL``.
    """
    credential = os.environ.get(TAP_ALPACA_CREDENTIAL_ENV, DEFAULT_TAP_ALPACA_CREDENTIAL)  # noqa: env-gate — mirrors tap_forward.py, bootstrap-order independent
    return {
        "APCA-API-KEY-ID": f"<CREDENTIAL:{credential}.key_id>",
        "APCA-API-SECRET-KEY": f"<CREDENTIAL:{credential}.secret_key>",
    }


def credential_route() -> str:
    """Identify the active Alpaca credential route without disclosing its settings.

    Returns:
        A direct SDK marker or an opaque fingerprint of the effective TAP
        configuration. A change behind an unchanged proxy alias is not observable.
    """
    base, key = tap_forward._resolve_config()
    if not (base and key):
        return "direct"
    encoded = json.dumps([base, key, _tap_cred_headers()], sort_keys=True).encode()
    return "tap-" + hashlib.sha256(encoded).hexdigest()


def _read_via_tap(target: str) -> Any:
    """GET ``target`` through the TAP proxy and return the parsed JSON body.

    Reads are GET, which TAP auto-approves (no human step): this path is for
    *credential isolation*, not gating — the agent process holds no Alpaca key,
    TAP injects the secret from ``<CREDENTIAL:alpaca.*>`` placeholders server-side.
    Fails closed: raises on any TAP/upstream error, mirroring the direct-SDK path
    (which also raises on an API error), so read callers handle failure uniformly.
    """
    result = tap_forward.forward(target, "GET", None, _tap_cred_headers())
    if not result.get("ok"):
        reason = result.get("error") or result.get("decision") or "read not forwarded by TAP"
        raise RuntimeError(f"TAP read failed: {reason}")
    payload = result.get("body")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise RuntimeError(f"TAP read returned a non-JSON body: {exc}") from exc
    return payload


def _rename_keys(item: Any, aliases: Mapping[str, str]) -> dict[str, Any]:
    """Alias Alpaca market-data short keys to the model names the mappers expect
    (``bp`` -> ``bid_price``, ``o`` -> ``open`` …); non-mappings become ``{}``."""
    if not isinstance(item, Mapping):
        return {}
    out = dict(item)
    for short, full in aliases.items():
        if short in item:
            out[full] = item[short]
    return out


def _rest_timeframe(period: str) -> str:
    """Canonical period token -> Alpaca REST timeframe string (mirrors
    :func:`_timeframe`). Case-sensitive: ``1m`` is one minute, ``1M`` one month."""
    timeframe = {
        "1d": "1Day", "1D": "1Day",
        "1m": "1Min", "5m": "5Min", "15m": "15Min", "30m": "30Min",
        "1h": "1Hour", "1H": "1Hour", "4h": "4Hour", "4H": "4Hour",
        "1w": "1Week", "1W": "1Week", "1M": "1Month",
    }.get(period.strip())
    if not timeframe:
        raise ValueError("Unsupported Alpaca period. Choose 1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w or 1M.")
    return timeframe


def alpaca_available() -> bool:
    """Return whether the optional ``alpaca-py`` SDK can be imported."""
    try:
        _require_alpaca()
        return True
    except AlpacaDependencyError:
        return False


def check_status(config: AlpacaConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness and config completeness without mutating broker state."""
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "alpaca-py", "installed": alpaca_available()},
        "tap": _uses_tap(cfg),
        "paper_guard": "host_separated",
        "host": cfg.host,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"Alpaca connector not configured: missing {', '.join(missing)}."
        return report

    if not _uses_tap(cfg) and not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = "Optional dependency missing: install with `pip install alpaca-py`."
        return report

    try:
        snapshot = get_account_snapshot(cfg)
    except Exception as exc:  # noqa: BLE001 - health endpoint reports cleanly
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    report["account"] = {
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "account_number": snapshot.get("account", {}).get("account_number"),
    }
    report["connection_state"] = "account_checked"
    return report


def get_account_snapshot(config: AlpacaConfig | None = None) -> dict[str, Any]:
    """Fetch account summary for the configured account."""
    cfg = config or load_config()
    if _uses_tap(cfg):
        account = _read_via_tap(f"{cfg.host}/v2/account")
    else:
        # TradeAccount coerces 0 and strings such as "no" to False. Keep
        # the original JSON for permission checks while validating the SDK
        # response against the same model as TradingClient.get_account().
        account = _trading_client(cfg, raw_data=True).get_account()
        from alpaca.trading.models import TradeAccount

        if isinstance(account, dict):
            try:
                TradeAccount(**account)
            except (TypeError, ValueError):
                raise RuntimeError("Invalid Alpaca account data. Check the account response and retry.") from None
    if (not isinstance(account, dict) or not isinstance(account.get("account_number"), str)
            or not account["account_number"].strip() or not isinstance(account.get("status"), str)
            or not account["status"].strip()):
        raise RuntimeError("Alpaca account response is incomplete. Check the selected account and retry.")
    if not cfg.is_paper:
        from src.trading.verification import consistent_live_scope

        if not consistent_live_scope("alpaca", account, account_ref=account["account_number"]):
            raise RuntimeError("Conflicting Alpaca account data. Verify the live connection and retry.")
    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "host": cfg.host,
        "account": {
            "account_number": _obj_get(account, "account_number"),
            "status": account["status"],
            "currency": _obj_get(account, "currency"),
            "cash": _obj_get(account, "cash"),
            "equity": _obj_get(account, "equity"),
            "buying_power": _obj_get(account, "buying_power"),
            "portfolio_value": _obj_get(account, "portfolio_value"),
            "pattern_day_trader": _obj_get(account, "pattern_day_trader"),
            **{field: account[field] if type(account.get(field)) is bool else None
               for field in ("trading_blocked", "account_blocked", "trade_suspended_by_user")},
        },
    }


def get_positions(config: AlpacaConfig | None = None) -> dict[str, Any]:
    """Fetch current positions for the configured account."""
    cfg = config or load_config()
    tap = _uses_tap(cfg)
    scope = {}
    if tap:
        positions = _read_via_tap(f"{cfg.host}/v2/positions")
    else:
        positions = _trading_client(cfg, raw_data=True).get_all_positions()
    rows = [_position_to_dict(item) for item in _book(positions, "symbol", cfg, scope, tap)]
    if any(row["quantity"] is None or row["side"] not in {"long", "short"} for row in rows):
        raise RuntimeError("Alpaca position lacks quantity or side. Refresh the positions and retry.")
    return {"status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper, "positions": rows, **scope}


# GET /v2/orders caps a single response at 500. A full page cannot prove coverage.
_OPEN_ORDER_LIMIT = 500


def get_open_orders(config: AlpacaConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Fetch open orders and, optionally, recently filled orders."""
    cfg = config or load_config()
    tap = _uses_tap(cfg)
    scope = {}
    if tap:
        open_orders = _read_via_tap(f"{cfg.host}/v2/orders?status=open&limit={_OPEN_ORDER_LIMIT}")
        closed = _read_via_tap(f"{cfg.host}/v2/orders?status=closed") if include_executions else []
    else:
        client = _trading_client(cfg, raw_data=True)
        _require_alpaca()
        from alpaca.trading.requests import GetOrdersRequest  # type: ignore
        from alpaca.trading.enums import QueryOrderStatus  # type: ignore

        open_orders = client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=_OPEN_ORDER_LIMIT))
        closed = (
            client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.CLOSED))
            if include_executions
            else []
        )
    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "open_orders": [_order_to_dict(item) for item in _book(open_orders, "id", cfg, scope, tap)],
    }
    for row in result["open_orders"]:
        row.update(alpaca_commitment(row))
    if len(result["open_orders"]) >= _OPEN_ORDER_LIMIT:
        raise RuntimeError("Alpaca open order list may be truncated. Reconcile outstanding orders before retrying.")
    if include_executions:
        # Closed orders expose cumulative quantities and average prices, even
        # when several executions contributed to the same order.
        summaries = []
        seen = set()
        for item in _book(closed, "id", cfg, scope, tap):
            row = _order_to_dict(item)
            order_id = row["order_id"].strip()
            if order_id in seen:
                raise RuntimeError("Duplicate Alpaca closed order. Refresh the order history.")
            seen.add(order_id)
            if _has_fill(item):
                filled_at = _obj_get(item, "filled_at")
                if filled_at:
                    row["filled_at"] = filled_at.isoformat() if hasattr(filled_at, "isoformat") else str(filled_at)
                summaries.append(row)
        result["execution_basis"] = "order_summary"
        result["executions"] = summaries
    result.update(scope)
    return result


def get_order_by_client_order_id(
    config: AlpacaConfig | None = None, *, client_order_id: str
) -> dict[str, Any]:
    """Read one order by the caller-owned exact Alpaca client order ID."""
    cfg = config or load_config()
    client_id = str(client_order_id or "").strip()
    if not (1 <= len(client_id) <= 48):
        return {"status": "error", "error": "client_order_id must contain 1-48 characters"}
    try:
        if _uses_tap(cfg):
            query = urlencode({"client_order_id": client_id})
            order = _read_via_tap(f"{cfg.host}/v2/orders:by_client_order_id?{query}")
        else:
            order = _trading_client(cfg).get_order_by_client_id(client_id)
    except Exception as exc:  # noqa: BLE001 - read failure is insufficient evidence
        return {"status": "error", "error": str(exc)}
    return {"status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper, "order": _order_evidence(order, live=not cfg.is_paper)}


def _order_evidence(order, *, live, write=False):
    """Extract the same broker fields on initial submission and later exact lookup."""
    scope = {}
    if live:
        from src.trading.verification import alpaca_account_digest, consistent_live_scope

        raw = order if isinstance(order, dict) else vars(order) if hasattr(order, "__dict__") else {}
        refs = [section["account_number"] for section in (raw, raw.get("config"), raw.get("account"))
                if isinstance(section, dict) and "account_number" in section]
        if isinstance(raw.get("account"), str):
            refs.append(raw["account"])
        if refs:
            if any(not isinstance(ref, str) or not ref or ref != refs[0] for ref in refs):
                return {}
            scope["account_digest"] = alpaca_account_digest(refs[0])
        if not consistent_live_scope("alpaca", raw, write=write):
            return {}
    item = _order_to_dict(order)
    identifier = _obj_get(order, "id")
    return {
        **scope,
        "broker_order_id": str(identifier) if isinstance(identifier, (str, UUID)) else "",
        "client_order_id": item["client_order_id"],
        "symbol": item["symbol"], "side": item["side"], "order_type": item["order_type"],
        "time_in_force": item["time_in_force"], "quantity": item["quantity"],
        "notional": item["notional"], "limit_price": item["limit_price"],
        "filled_qty": item["filled_qty"], "order_status": item["status"],
        "submitted_at": item["submitted_at"],
    }


def get_quote(symbol: str, *, config: AlpacaConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a latest quote snapshot for ``symbol``."""
    cfg = config or load_config()
    clean = symbol.strip().upper()
    if "/" in clean:
        from .crypto import _quote

        if _uses_tap(cfg):
            raise AlpacaConfigError("Alpaca public crypto reads are unavailable through TAP.")
        return _quote(clean)
    if _uses_tap(cfg):
        payload = _read_via_tap(f"{DATA_HOST}/v2/stocks/{clean}/quotes/latest?feed={cfg.feed}")
        if _obj_get(payload, "symbol") != clean:
            raise RuntimeError("Alpaca quote symbol missing or mismatched. Check the requested ticker.")
        quote: Any = _rename_keys(_obj_get(payload, "quote"), _QUOTE_KEY_ALIASES)
    else:
        client = _data_client(cfg)
        from alpaca.data.requests import StockLatestQuoteRequest  # type: ignore

        req = StockLatestQuoteRequest(symbol_or_symbols=clean, feed=_data_feed(cfg))
        quotes = client.get_stock_latest_quote(req)
        quote = quotes.get(clean) if isinstance(quotes, Mapping) else _obj_get(quotes, clean)
    prices = [_obj_get(quote, name) for name in ("bid_price", "ask_price")]
    if (not _obj_get(quote, "timestamp") or not any(_valid_price(p) for p in prices)
            or any(p is not None and not _valid_price(p, zero=True) for p in prices)):
        raise RuntimeError("No usable Alpaca quote. Check the symbol and data feed.")
    return {
        "status": "ok",
        "symbol": clean,
        "quote": {
            "bid": _obj_get(quote, "bid_price"),
            "ask": _obj_get(quote, "ask_price"),
            "bid_size": _obj_get(quote, "bid_size"),
            "ask_size": _obj_get(quote, "ask_size"),
            "time": str(_obj_get(quote, "timestamp", "")),
        },
    }


def get_historical_bars(
    symbol: str,
    *,
    config: AlpacaConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical bars for ``symbol`` (``period`` is a canonical token)."""
    cfg = config or load_config()
    clean = symbol.strip().upper()
    if "/" in clean:
        from .crypto import _history

        if _uses_tap(cfg):
            raise AlpacaConfigError("Alpaca public crypto reads are unavailable through TAP.")
        return _history(clean, period, limit, _rest_timeframe(period))
    interval = _rest_timeframe(period)
    if _uses_tap(cfg):
        url = (
            f"{DATA_HOST}/v2/stocks/{clean}/bars"
            f"?timeframe={interval}&limit={int(limit)}&feed={cfg.feed}"
        )
        payload = _read_via_tap(url)
        if _obj_get(payload, "symbol") != clean or not isinstance(_obj_get(payload, "bars"), list):
            raise RuntimeError("Missing or mismatched Alpaca history. Check the symbol and data feed.")
        rows = [_rename_keys(item, _BAR_KEY_ALIASES) for item in payload["bars"]]
    else:
        client = _data_client(cfg)
        from alpaca.data.requests import StockBarsRequest  # type: ignore
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit  # type: ignore

        timeframe = _timeframe(period, TimeFrame, TimeFrameUnit)
        req = StockBarsRequest(symbol_or_symbols=clean, timeframe=timeframe, limit=int(limit), feed=_data_feed(cfg))
        bars = client.get_stock_bars(req)
        rows = bars.data.get(clean, [])
    if not rows or any(
        not _obj_get(row, "timestamp") or not all(
            _valid_price(_obj_get(row, key)) for key in ("open", "high", "low", "close")
        ) for row in rows
    ):
        raise RuntimeError("No complete Alpaca bars. Check the symbol, period and data feed.")
    return {
        "status": "ok",
        "symbol": clean,
        "period": period,
        "bars": [_bar_to_dict(item) for item in rows],
    }


def place_order(
    config: AlpacaConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    client_order_id: str | None = None,
) -> dict[str, Any]:
    """Submit an order to the configured Alpaca account.

    Paper-vs-live is structural: ``_trading_client`` builds the client with
    ``paper=cfg.is_paper`` so a paper profile reaches the paper host and a live
    profile reaches the live host. This connector only executes against the
    account in ``config``; deciding whether the order is authorized (mandate,
    kill switch, user opt-in) is the caller's responsibility.

    Args:
        config: Connector config; falls back to the saved config when ``None``.
        symbol: Equity symbol (case-insensitive, whitespace tolerated).
        side: ``buy`` or ``sell``.
        quantity: Share quantity; mutually exclusive with ``notional``.
        notional: Dollar amount (fractional); mutually exclusive with ``quantity``.
        order_type: ``market`` or ``limit``.
        limit_price: Required when ``order_type`` is ``limit``.
        time_in_force: ``day`` or ``gtc``.
        client_order_id: Optional caller-owned exact order identity.

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "side", "profile",
        "is_paper", "order_type", "time_in_force", "quantity", "notional",
        "limit_price", "order_status", "filled_qty"}``. On invalid input or
        submission failure ``{"status": "error", "error": <message>}`` — this
        function fails closed and never raises for caller-controlled mistakes.
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    clean_symbol = str(symbol or "").strip().upper()
    if not clean_symbol:
        return {"status": "error", "error": "symbol is required"}
    if "/" in clean_symbol:
        return {"status": "error", "error": "Alpaca crypto pairs are read-only. Orders require a US equity."}

    side_token = str(side or "").strip().lower()
    if side_token not in ("buy", "sell"):
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}

    error = order_terms_error("alpaca", cfg.profile, order_type, limit_price, time_in_force)
    if error:
        return {"status": "error", "error": error}

    type_token = str(order_type or "").strip().lower()
    if type_token not in ("market", "limit"):
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}

    tif_token = str(time_in_force or "").strip().lower()
    if tif_token not in ("day", "gtc"):
        return {"status": "error", "error": "time_in_force must be 'day' or 'gtc'"}

    client_id = str(client_order_id).strip() if client_order_id is not None else None
    if client_id is not None and not (1 <= len(client_id) <= 48):
        return {"status": "error", "error": "client_order_id must contain 1-48 characters"}

    has_qty = quantity is not None
    has_notional = notional is not None
    if has_qty == has_notional:
        return {"status": "error", "error": "provide exactly one of quantity or notional"}

    qty_value: float | None = None
    notional_value: float | None = None
    try:
        if has_qty:
            qty_value = float(quantity)  # type: ignore[arg-type]
            if qty_value <= 0:
                return {"status": "error", "error": "quantity must be positive"}
        else:
            notional_value = float(notional)  # type: ignore[arg-type]
            if notional_value <= 0:
                return {"status": "error", "error": "notional must be positive"}
    except (TypeError, ValueError):
        return {"status": "error", "error": "quantity/notional must be numeric"}

    limit_value: float | None = None
    if type_token == "limit":
        if limit_price is None:
            return {"status": "error", "error": "limit order requires limit_price"}
        try:
            limit_value = float(limit_price)
        except (TypeError, ValueError):
            return {"status": "error", "error": "limit_price must be numeric"}
        if limit_value <= 0:
            return {"status": "error", "error": "limit_price must be positive"}

    # Credential isolation (opt-in): when TAP is configured, route the order
    # through the TAP proxy — human-approved, with the broker secret injected
    # server-side — instead of the local Alpaca SDK. No TAP env => unchanged
    # direct-SDK path below. All input validation above still applies.
    if tap_forward.tap_enabled():
        if isinstance(cfg, VaultAlpacaConfig):
            return {"status": "error", "error": TAP_VAULT_CONFLICT}
        return _submit_via_tap(
            cfg,
            symbol=clean_symbol,
            side=side_token,
            quantity=qty_value,
            notional=notional_value,
            order_type=type_token,
            limit_price=limit_value,
            time_in_force=tif_token,
            client_order_id=client_id,
        )

    try:
        client = _trading_client(cfg)
        from alpaca.trading.enums import OrderSide, TimeInForce  # type: ignore
        from alpaca.trading.requests import (  # type: ignore
            LimitOrderRequest,
            MarketOrderRequest,
        )

        order_side = OrderSide.BUY if side_token == "buy" else OrderSide.SELL
        tif = TimeInForce.DAY if tif_token == "day" else TimeInForce.GTC
        amount = {"qty": qty_value} if has_qty else {"notional": notional_value}
        identity = {"client_order_id": client_id} if client_id is not None else {}

        if type_token == "limit":
            req = LimitOrderRequest(
                symbol=clean_symbol,
                side=order_side,
                time_in_force=tif,
                limit_price=limit_value,
                **amount,
                **identity,
            )
        else:
            req = MarketOrderRequest(
                symbol=clean_symbol,
                side=order_side,
                time_in_force=tif,
                **amount,
                **identity,
            )

        order = client.submit_order(order_data=req)
    except AlpacaDependencyError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - submission errors are reported, not raised
        return {"status": "error", "error": str(exc)}

    return {
        "status": "ok",
        **({"order_evidence": _order_evidence(order, live=True, write=True)} if not cfg.is_paper else {}),
        "order_id": str(_obj_get(order, "id", "")),
        "client_order_id": str(_obj_get(order, "client_order_id", "")),
        "symbol": clean_symbol,
        "side": side_token,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "order_type": type_token,
        "time_in_force": tif_token,
        "quantity": qty_value,
        "notional": notional_value,
        "limit_price": limit_value,
        "order_status": _enum_token(_obj_get(order, "status", "")),
        "filled_qty": _obj_get(order, "filled_qty"),
    }


def _submit_via_tap(
    cfg: AlpacaConfig,
    *,
    symbol: str,
    side: str,
    quantity: float | None,
    notional: float | None,
    order_type: str,
    limit_price: float | None,
    time_in_force: str,
    client_order_id: str | None,
) -> dict[str, Any]:
    """Place the order through the TAP proxy instead of the Alpaca SDK.

    The agent process holds no Alpaca secret on this path: the order is POSTed to
    TAP ``/forward`` with ``<CREDENTIAL:alpaca.key_id>`` / ``.secret_key``
    placeholders, which TAP injects into the ``APCA-API-*`` headers server-side
    after a human approves. The upstream host is the connector's own
    ``cfg.host`` (operator-controlled, not agent-controlled), and the TAP
    credential's ``allowed_hosts`` pins it — a tampered target is rejected before
    injection. Returns the same envelope as the direct-SDK path, so the paper
    path and the live mandate gate are unchanged.
    """
    order: dict[str, Any] = {
        "symbol": symbol,
        "side": side,
        "type": order_type,
        "time_in_force": time_in_force,
    }
    if quantity is not None:
        order["qty"] = str(quantity)
    else:
        order["notional"] = str(notional)
    if order_type == "limit":
        order["limit_price"] = str(limit_price)

    # Idempotency: a deterministic client_order_id derived from the order
    # content, so a retry after an approval-race / poll timeout (where TAP
    # forwarded the order but the agent saw a timeout) is deduplicated by Alpaca
    # — a duplicate id is rejected, never double-placed. Trade-off: two
    # intentionally-identical orders collide; vary any field for a real duplicate.
    order["client_order_id"] = client_order_id or (
        "tap-" + hashlib.sha256(
            "|".join(
                str(x)
                for x in (cfg.profile, symbol, side, quantity, notional, order_type, limit_price, time_in_force)
            ).encode()
        ).hexdigest()[:24]
    )

    cred_headers = _tap_cred_headers()
    target = f"{cfg.host}/v2/orders"

    result = tap_forward.forward(target, "POST", json.dumps(order), cred_headers)

    if result.get("ok") is False and result.get("decision") == "denied" and result.get("status") is None:
        return {"status": "error", "error": "Order denied by TAP approver.", "tap_decision": "denied",
                "via": "tap", "client_order_id": order["client_order_id"]}
    if not result.get("ok"):
        decision = result.get("decision")
        reason = result.get("error") or {
            "denied": "order denied by approver",
            "timeout": "approval timed out",
            "timed_out": "approval timed out",
        }.get(decision, "order not forwarded by TAP")
        return {"status": "error", "error": f"TAP: {reason}", "tap_decision": decision}

    if not cfg.is_paper and (result["ok"] is not True or result.get("decision") != "forwarded"
                             or result.get("status") not in (200, 201)):
        return {"status": "error", "error": "Check the order status at Alpaca before retrying."}

    payload = result.get("body")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    if not isinstance(payload, dict):
        payload = {}

    return {
        "status": "ok",
        **({"order_evidence": _order_evidence(payload, live=True, write=True)} if not cfg.is_paper else {}),
        "order_id": str(payload.get("id", "")),
        "client_order_id": str(payload.get("client_order_id", "")),
        "symbol": symbol,
        "side": side,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "order_type": order_type,
        "time_in_force": time_in_force,
        "quantity": quantity,
        "notional": notional,
        "limit_price": limit_price,
        "order_status": str(payload.get("status", "")),
        "filled_qty": payload.get("filled_qty"),
        "via": "tap",
    }


def cancel_order(
    config: AlpacaConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel an open order on the configured Alpaca account.

    Args:
        config: Connector config; falls back to the saved config when ``None``.
        order_id: Alpaca order id to cancel.
        symbol: Optional symbol, echoed back for caller bookkeeping only;
            Alpaca cancels purely by id.

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "side", "profile",
        "is_paper", "cancel_state": "requested", "cancellation_confirmed": False}``. On invalid input or cancel failure
        ``{"status": "error", "error": <message>}`` — fails closed, never raises.
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    clean_id = str(order_id or "").strip()
    if not clean_id or not clean_id.isascii() or not clean_id.replace("-", "").isalnum():
        return {"status": "error", "error": "Provide an Alpaca order id"}

    clean_symbol = symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None

    # Credential isolation (opt-in): a cancel mutates broker state, so — like
    # order placement — route it through TAP for human approval + server-side key
    # injection when configured. No TAP env => unchanged direct-SDK path below.
    if tap_forward.tap_enabled():
        if isinstance(cfg, VaultAlpacaConfig):
            return {"status": "error", "error": TAP_VAULT_CONFLICT}
        return _cancel_via_tap(cfg, clean_id, clean_symbol)

    try:
        client = _trading_client(cfg)
        client.cancel_order_by_id(clean_id)
    except AlpacaDependencyError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception:
        return {"status": "error", "cancel_state": "unknown",
                "error": "Alpaca cancellation outcome unknown. Check the broker order before retrying."}

    return {
        "status": "ok",
        "order_id": clean_id,
        "symbol": clean_symbol,
        "side": None,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "cancel_state": "requested",
        "cancellation_confirmed": False,
    }


def _cancel_via_tap(cfg: AlpacaConfig, order_id: str, symbol: str | None) -> dict[str, Any]:
    """Cancel an order through the TAP proxy instead of the Alpaca SDK.

    A cancel mutates broker state (``DELETE /v2/orders/{id}``), so — like order
    placement — it is human-approved and the broker secret is injected
    server-side; the agent process holds no key. Alpaca returns 204 No Content on
    success. Fails closed on deny/timeout, mirroring :func:`_submit_via_tap`.
    """
    target = f"{cfg.host}/v2/orders/{order_id}"
    result = tap_forward.forward(target, "DELETE", None, _tap_cred_headers())
    if result.get("decision") == "denied":
        return {"status": "error", "error": "TAP: cancel denied by approver", "tap_decision": "denied"}
    if result.get("ok") is not True or result.get("decision") != "forwarded" or result.get("status") != 204:
        return {"status": "error", "cancel_state": "unknown", "tap_decision": result.get("decision"),
                "error": "TAP cancellation unconfirmed. Check the broker order before retrying."}

    return {
        "status": "ok",
        "order_id": order_id,
        "symbol": symbol,
        "side": None,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "cancel_state": "requested",
        "cancellation_confirmed": False,
        "via": "tap",
    }


def _timeframe(period: str, time_frame_cls: Any, unit_cls: Any) -> Any:
    """Map a canonical period token to an Alpaca ``TimeFrame``.

    Case-sensitive: ``1m`` is one minute, ``1M`` is one month.
    """
    token = period.strip()
    minute_amounts = {"1m": 1, "5m": 5, "15m": 15, "30m": 30}
    if token in minute_amounts:
        return time_frame_cls(minute_amounts[token], unit_cls.Minute)
    if token in ("1h", "1H", "4h", "4H"):
        return time_frame_cls(1 if token in ("1h", "1H") else 4, unit_cls.Hour)
    if token in ("1w", "1W"):
        return time_frame_cls(1, unit_cls.Week)
    if token == "1M":
        return time_frame_cls(1, unit_cls.Month)
    return time_frame_cls.Day


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_alpaca() -> ModuleType:
    try:
        import alpaca  # type: ignore
    except ModuleNotFoundError as exc:
        raise AlpacaDependencyError("alpaca-py is not installed; run `pip install alpaca-py`.") from exc
    return alpaca


def _trading_client(cfg: AlpacaConfig, *, raw_data: bool = False):
    _require_alpaca()
    from alpaca.trading.client import TradingClient  # type: ignore

    return TradingClient(cfg.api_key, cfg.secret_key, paper=cfg.is_paper, raw_data=raw_data)


def _data_client(cfg: AlpacaConfig):
    _require_alpaca()
    from alpaca.data.historical import StockHistoricalDataClient  # type: ignore

    return StockHistoricalDataClient(cfg.api_key, cfg.secret_key)


def _data_feed(cfg: AlpacaConfig):
    """Map the configured ``feed`` string to the Alpaca ``DataFeed`` enum."""
    _require_alpaca()
    from alpaca.data.enums import DataFeed  # type: ignore

    return DataFeed.SIP if cfg.feed == "sip" else DataFeed.IEX


def _missing_fields(cfg: AlpacaConfig) -> list[str]:
    # On the TAP path the process holds no key — the secret lives in TAP and is
    # injected server-side — so the local key pair is not required for readiness.
    if _uses_tap(cfg):
        return []
    missing = []
    if not cfg.api_key:
        missing.append("api_key")
    if not cfg.secret_key:
        missing.append("secret_key")
    return missing


def _public_config(cfg: AlpacaConfig) -> dict[str, Any]:
    """Config snapshot with secrets redacted."""
    data = asdict(cfg)
    if data.get("secret_key"):
        data["secret_key"] = "***redacted***"
    if data.get("api_key"):
        data["api_key"] = data["api_key"][:4] + "***"
    data["host"] = cfg.host
    return data


# ---------------------------------------------------------------------------
# Defensive field extraction
# ---------------------------------------------------------------------------


def _book(value, identity, cfg, scope, tap):
    """Check raw scope before SDK models discard extra fields. Share scope across order pages."""
    from src.trading.verification import BUILTIN_PROFILES, alpaca_account_digest, consistent_account_read

    if not isinstance(value, list) or any(not isinstance(row, dict) or not str(row.get(identity) or "").strip()
                                          for row in value):
        raise RuntimeError("Incomplete Alpaca book. Refresh the account and retry.")
    payload = {"status": "ok", "positions" if identity == "symbol" else "orders": value}

    def bind(digest):
        from src.trading.types import AccountIdentityConflict

        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or scope.setdefault("account_digest", digest) != digest):
            raise AccountIdentityConflict("Conflicting Alpaca accounts. Check the selected account and retry.")

    for row in value:
        for section in (row, row.get("config"), row.get("account")):
            if not isinstance(section, dict):
                continue
            refs = [section["account_number"]] if "account_number" in section else []
            if isinstance(section.get("account"), str):
                refs.append(section["account"])
            for ref in refs:
                if not isinstance(ref, str) or not ref.strip():
                    raise RuntimeError("Invalid Alpaca account number. Refresh the account and retry.")
                bind(alpaca_account_digest(ref, paper=cfg.is_paper))
            if "account_digest" in section:
                bind(section["account_digest"])
    if not any(profile.connector == "alpaca" and profile.config.get("profile") == cfg.profile
               and consistent_account_read(profile, payload) for profile in BUILTIN_PROFILES):
        raise RuntimeError("Conflicting Alpaca book data. Verify the connection and refresh.")
    if tap or not value:
        return value
    from alpaca.trading.models import Order, Position
    from pydantic import TypeAdapter

    try:
        return TypeAdapter(list[Position] if identity == "symbol" else list[Order]).validate_python(value)
    except ValueError:
        raise RuntimeError("Invalid Alpaca book data. Refresh the account and retry.") from None


def _quantity(value: Any) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise RuntimeError("Invalid Alpaca quantity. Check the broker response.") from None
    if not parsed.is_finite() or not math.isfinite(float(parsed)):
        raise RuntimeError("Nonfinite Alpaca quantity. Check the broker response.")
    return parsed


def _has_fill(item: Any) -> bool:
    raw = _obj_get(item, "filled_qty")
    filled = _quantity(raw) if raw is not None else Decimal(0)
    if filled == 0 and _enum_token(_obj_get(item, "status")) in {"filled", "partially_filled"}:
        raise RuntimeError("Missing Alpaca fill quantity. Refresh the order history.")
    if filled < 0:
        raise RuntimeError("Negative Alpaca fill quantity. Check the broker response.")
    return filled > 0


def _valid_price(value: Any, *, zero: bool = False) -> bool:
    if isinstance(value, bool):
        return False
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(price) and (price >= 0 if zero else price > 0)


def _obj_get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _position_to_dict(item: Any) -> dict[str, Any]:
    # alpaca-py's Position.side is a (str, Enum) member whose str() is
    # "PositionSide.SHORT", not "short" — read .value so the direct-SDK path
    # emits the same lowercase token the TAP JSON path does.
    side_raw = _obj_get(item, "side", "")
    side = str(getattr(side_raw, "value", side_raw)).strip().lower()
    quantity = _obj_get(item, "qty")
    exact_quantity = _quantity(quantity) if quantity is not None else None
    if exact_quantity is not None:
        if side == "short":
            # Both signed and magnitude-only short quantities must stay short.
            exact_quantity = exact_quantity.copy_abs().copy_negate()
            quantity = float(exact_quantity)
        elif side == "long" and exact_quantity < 0:
            raise RuntimeError("Conflicting Alpaca position side and quantity. Refresh positions.")
    return {
        "symbol": _obj_get(item, "symbol"),
        "side": side,
        "quantity": quantity,
        "exact_quantity": format(exact_quantity, "f") if exact_quantity is not None else None,
        "asset_class": _enum_token(_obj_get(item, "asset_class", "")),
        "qty_available": _obj_get(item, "qty_available"),
        "average_cost": _obj_get(item, "avg_entry_price"),
        "market_value": _obj_get(item, "market_value"),
        "current_price": _obj_get(item, "current_price"),
        "unrealized_pnl": _obj_get(item, "unrealized_pl"),
        "cost_basis": _obj_get(item, "cost_basis"),
    }


def _order_to_dict(item: Any) -> dict[str, Any]:
    return {
        "order_id": str(_obj_get(item, "id", "")),
        "asset_class": _enum_token(_obj_get(item, "asset_class", "")),
        "order_class": _enum_token(_obj_get(item, "order_class", "")),
        "has_legs": _obj_get(item, "legs") not in (None, []),
        "client_order_id": str(_obj_get(item, "client_order_id", "")),
        "symbol": _obj_get(item, "symbol"),
        "side": _enum_token(_obj_get(item, "side", "")),
        "order_type": _enum_token(_obj_get(item, "type", "") or _obj_get(item, "order_type", "")),
        "time_in_force": _enum_token(_obj_get(item, "time_in_force", "")),
        "quantity": _obj_get(item, "qty"),
        "notional": _obj_get(item, "notional"),
        "filled_qty": _obj_get(item, "filled_qty"),
        "filled_avg_price": _obj_get(item, "filled_avg_price"),
        "limit_price": _obj_get(item, "limit_price"),
        "status": _enum_token(_obj_get(item, "status", "")),
        "submitted_at": str(_obj_get(item, "submitted_at", "")),
    }


def _enum_token(value: Any) -> str:
    return str(getattr(value, "value", value)).strip().lower()


def _bar_to_dict(item: Any) -> dict[str, Any]:
    return {
        "time": str(_obj_get(item, "timestamp", "")),
        "open": _obj_get(item, "open"),
        "high": _obj_get(item, "high"),
        "low": _obj_get(item, "low"),
        "close": _obj_get(item, "close"),
        "volume": _obj_get(item, "volume"),
    }
