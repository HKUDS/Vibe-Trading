"""Local read-only Interactive Brokers connector via TWS / IB Gateway.

This module intentionally connects only to a user-owned local TWS or IB Gateway
session. It does not handle IBKR credentials, does not talk to cloud broker
endpoints directly, and exposes no order-placement method.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import sys
import threading
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.config.paths import get_runtime_root
from src.trading.connectors._shared import _optional_text as _clean_optional_str
from src.trading.connectors._shared import _obj_get, save_private_config, tcp_port_open

CONFIG_FILENAME = "ibkr-local.json"

DEFAULT_ENDPOINTS: tuple[dict[str, Any], ...] = (
    {"profile": "paper", "label": "TWS Paper", "host": "127.0.0.1", "port": 7497},
    {"profile": "paper", "label": "IB Gateway Paper", "host": "127.0.0.1", "port": 4002},
    {"profile": "live-readonly", "label": "TWS Live", "host": "127.0.0.1", "port": 7496},
    {"profile": "live-readonly", "label": "IB Gateway Live", "host": "127.0.0.1", "port": 4001},
)

PROFILE_DEFAULT_PORTS = {
    "paper": 7497,
    "live-readonly": 7496,
}

# TWS market-data tiers. Type 1 (live) requires a paid market-data subscription
# for the instrument; without one TWS answers error 354 and never sends a tick.
# Types 3/4 fall back to the free 15-minute delayed feed, so they are the safe
# default for a research/backtest connector.
MARKET_DATA_TYPES = {
    1: "live",
    2: "frozen",
    3: "delayed",
    4: "delayed-frozen",
}

DEFAULT_MARKET_DATA_TYPE = 3
_SDK_INSTALL = "pip install 'ib_async>=2.1'"


class IBKRDependencyError(RuntimeError):
    """Raised when the optional ``ib_async`` package is missing or incompatible."""


class IBKRConnectionError(RuntimeError):
    """Raised when a local TWS / IB Gateway connection cannot be established."""


class IBKRProfileMismatchError(RuntimeError):
    """Raised when TWS cannot confirm the selected environment or account."""


@dataclass(frozen=True)
class IBKRLocalConfig:
    """Local TWS / IB Gateway connection settings.

    Args:
        host: Local host where TWS / IB Gateway listens.
        port: Socket API port. TWS paper defaults to 7497.
        client_id: TWS API client id.
        profile: ``paper`` or ``live-readonly``.
        account: Optional account code to filter requests.
        timeout: Connection timeout in seconds.
        readonly: Legacy setting. The connector always requests read-only mode.
        market_data_type: TWS market-data tier (1 live, 2 frozen, 3 delayed,
            4 delayed-frozen). Defaults to delayed so quotes work without a
            paid market-data subscription.
    """

    host: str = "127.0.0.1"
    port: int = 7497
    client_id: int = 77
    profile: str = "paper"
    account: str | None = None
    timeout: float = 8.0
    readonly: bool = True
    market_data_type: int = DEFAULT_MARKET_DATA_TYPE

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "IBKRLocalConfig":
        """Build a config from a JSON-like mapping.

        Args:
            data: Mapping with any subset of config fields.

        Returns:
            A normalized config.
        """
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_DEFAULT_PORTS:
            raise ValueError("profile must be 'paper' or 'live-readonly'")
        default_port = PROFILE_DEFAULT_PORTS[profile]
        return cls(
            host=str(payload.get("host") or "127.0.0.1").strip(),
            port=int(payload.get("port") or default_port),
            client_id=int(payload.get("client_id", payload.get("clientId", 77))),
            profile=profile,
            account=_clean_optional_str(payload.get("account")),
            timeout=float(payload.get("timeout") or 8.0),
            readonly=True,
            market_data_type=_clean_market_data_type(
                payload.get("market_data_type", payload.get("marketDataType"))
            ),
        )

    def with_overrides(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        client_id: int | None = None,
        profile: str | None = None,
        account: str | None = None,
        market_data_type: int | None = None,
    ) -> "IBKRLocalConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if market_data_type is not None:
            payload["market_data_type"] = market_data_type
        if profile is not None:
            payload["profile"] = profile
            if port is None:
                payload["port"] = PROFILE_DEFAULT_PORTS[profile]
        if host is not None:
            payload["host"] = host
        if port is not None:
            payload["port"] = port
        if client_id is not None:
            payload["client_id"] = client_id
        if account is not None:
            payload["account"] = account
        return IBKRLocalConfig.from_mapping(payload)


def config_path() -> Path:
    """Return the user-level IBKR local config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> IBKRLocalConfig:
    """Load local IBKR settings from ``~/.vibe-trading/ibkr-local.json``."""
    path = config_path()
    if not path.exists():
        return IBKRLocalConfig()
    try:
        return IBKRLocalConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid IBKR local config at {path}: {exc}") from exc


def save_config(config: IBKRLocalConfig) -> Path:
    """Persist local IBKR settings.

    Args:
        config: Settings to write.

    Returns:
        The config path.
    """
    return save_private_config(config_path(), config)


def ib_async_available() -> bool:
    """Return whether the optional ``ib_async`` SDK can be imported."""
    try:
        _require_ib_async()
        return True
    except IBKRDependencyError:
        return False


def matches_checked_account(account, profile, selected):
    """Validate the single account returned by a read-only health check.

    Args:
        account: Snapshot or reduced account section of a health report.
        profile: Expected local TWS profile.
        selected: Optional configured managed account.

    Returns:
        Whether the observed account belongs to the requested environment and selection.
    """
    if not isinstance(account, dict) or account.get("profile") != profile:
        return False
    accounts = account.get("accounts")
    if not isinstance(accounts, list) or len(accounts) != 1:
        return False
    observed = accounts[0]
    return (_matches_environment(observed, profile)
            and (selected is None or observed == selected))


def check_local_status(
    config: IBKRLocalConfig | None = None,
    *,
    scan: bool = True,
) -> dict[str, Any]:
    """Check local port and SDK readiness.

    Args:
        config: Optional target config.
        scan: Whether to scan the default local ports.

    Returns:
        JSON-serializable health report.
    """
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": asdict(cfg),
        "sdk": {"package": "ib_async", "installed": ib_async_available()},
    }
    if scan:
        report["ports"] = scan_default_ports()

    target_open = tcp_port_open(cfg.host, cfg.port)
    report["target"] = {
        "host": cfg.host,
        "port": cfg.port,
        "open": target_open,
    }
    if not target_open:
        report["status"] = "error"
        report["error"] = (
            f"No TWS / IB Gateway socket is listening at {cfg.host}:{cfg.port}. "
            "Open TWS or IB Gateway, log in, and enable API socket clients."
        )
        return report

    if not report["sdk"]["installed"]:
        report["status"] = "error"
        report["error"] = f"IBKR requires ib_async 2.1 or newer. Run `{_SDK_INSTALL}`."
        return report

    try:
        account = get_account_snapshot(config=cfg)
    except Exception as exc:  # noqa: BLE001 - health endpoint should report cleanly
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    if (not matches_checked_account(account, cfg.profile, cfg.account)
            or account.get("status") != "ok" or account.get("account") != account["accounts"][0]):
        report.update(status="error", error_code="broker_error",
                      error="Check the selected managed account and TWS environment.")
        return report
    report["account"] = {
        "accounts": account["accounts"],
        "profile": cfg.profile,
    }
    return report


def scan_default_ports(timeout: float = 0.35) -> list[dict[str, Any]]:
    """Scan the standard local IBKR socket ports."""
    return [
        {
            **endpoint,
            "open": tcp_port_open(str(endpoint["host"]), int(endpoint["port"]), timeout=timeout),
        }
        for endpoint in DEFAULT_ENDPOINTS
    ]


def get_account_snapshot(config: IBKRLocalConfig | None = None) -> dict[str, Any]:
    """Fetch account codes and account summary values."""
    cfg = config or load_config()
    ib = _pool.acquire(cfg)
    try:
        selected = _selected_account(ib, cfg)
        summary = [_account_value_to_dict(item) for item in ib.accountSummary(selected)]
        if not summary or any(row["account"] != selected for row in summary):
            raise IBKRProfileMismatchError("Check the selected IBKR account and refresh its summary.")
        nav = [row for row in summary if row["tag"] == "NetLiquidation" and not row["model_code"]]
        if (len(nav) != 1 or not nav[0]["currency"] or not _finite(nav[0]["value"])):
            raise IBKRConnectionError("Expected one account NetLiquidation in its base currency. Check TWS.")
        summary = [row for row in summary if not row["model_code"]]
        return {
            "status": "ok",
            "profile": cfg.profile,
            "accounts": [selected],
            "account": selected,
            "summary": summary,
        }
    finally:
        _pool.release()


def get_positions(config: IBKRLocalConfig | None = None) -> dict[str, Any]:
    """Fetch current IBKR positions."""
    cfg = config or load_config()
    ib = _pool.acquire(cfg)
    try:
        selected = _selected_account(ib, cfg)
        rows = []
        for item in ib.reqPositions():
            account = _obj_get(item, "account")
            if not _belongs(account, selected):
                continue
            if not _finite(_obj_get(item, "position")):
                raise IBKRConnectionError("Missing IBKR position quantity. Refresh positions in TWS.")
            contract = _obj_get(item, "contract")
            if not all(_obj_get(contract, key) for key in ("symbol", "secType", "currency", "conId")):
                raise IBKRConnectionError("Incomplete IBKR contract. Check TWS positions and retry.")
            rows.append(
                {
                    "account": account,
                    "symbol": _obj_get(contract, "symbol"),
                    "local_symbol": _obj_get(contract, "localSymbol"),
                    "sec_type": _obj_get(contract, "secType"),
                    "exchange": _obj_get(contract, "exchange"),
                    "currency": _obj_get(contract, "currency"),
                    "con_id": _obj_get(contract, "conId"),
                    "position": _json_number(_obj_get(item, "position")),
                    "avg_cost": _optional_number(item, "avgCost"),
                }
            )
        return {"status": "ok", "profile": cfg.profile, "account": selected, "positions": rows}
    finally:
        _pool.release()


def get_open_orders(config: IBKRLocalConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Fetch open orders and optionally recent executions."""
    cfg = config or load_config()
    ib = _pool.acquire(cfg)
    try:
        selected = _selected_account(ib, cfg)
        # Read-only ib_async connections do not populate the open-order cache.
        orders = [
            _trade_to_dict(trade) for trade in ib.reqAllOpenOrders()
            if _belongs(_obj_get(_obj_get(trade, "order"), "account"), selected)
        ]
        result = {"status": "ok", "profile": cfg.profile, "account": selected, "open_orders": orders}
        if include_executions:
            result["execution_scope"] = "ibkr_session_fills"
            filters = _require_ib_async().ExecutionFilter(acctCode=selected)
            result["executions"] = _session_fills(_request_fills(ib, filters), selected)
        return result
    finally:
        _pool.release()



def _tick_has_data(ticker: Any) -> bool:
    """Return True if the ticker has received at least one real price field.

    ib_async tickers start with None and populate to either a float or
    ``float('nan')`` (when no trade has occurred in the current session).
    This function rejects both None and NaN so polling continues
    until actual market data arrives.
    """
    for field in ("bid", "ask", "last"):
        value = _optional_number(ticker, field)
        if value is not None and float(value) > 0:
            return True
    return False


def _apply_market_data_type(ib: Any, config: IBKRLocalConfig) -> str | None:
    """Select the TWS market-data tier before requesting prices.

    TWS defaults to live data (type 1). An account without a market-data
    subscription for the instrument then gets error 354 and the ticker never
    fills, so the caller silently receives null prices after the full poll
    timeout. Setting type 3/4 falls back to the free delayed feed instead.

    Applying the tier is best-effort — an SDK build without
    ``reqMarketDataType`` must not fail an otherwise valid read — but the
    failure is never silent. The caller reports the requested and the applied
    tier separately: a quote served on TWS's own default tier is byte-identical
    to one served on the tier we asked for, so labelling an unapplied request
    as applied sends the user to debug a subscription that is not the problem.

    Args:
        ib: Connected ``ib_async`` client, or a stub in tests.
        config: Connector config carrying the requested tier.

    Returns:
        ``None`` when the tier was applied, otherwise a short reason why not.
    """
    fn = getattr(ib, "reqMarketDataType", None)
    if fn is None:
        return "the connected ib_async build does not expose reqMarketDataType"
    try:
        fn(int(config.market_data_type))
    except Exception as exc:  # noqa: BLE001 - never fail a read over a tier hint
        return f"reqMarketDataType({config.market_data_type}) failed: {exc}"
    return None


def _unapplied_tier_warning(tier: str, reason: str) -> str:
    """Build the warning shown when TWS served a read on an unlabelled tier."""
    return (
        f"The '{tier}' market-data tier was NOT applied ({reason}). TWS served this "
        "request on whichever tier it already had selected, which defaults to live "
        "— treat these prices as unlabelled."
    )


def _wait_for_tick(ib: Any, ticker: Any, *, timeout: float = 5.0, poll_interval: float = 0.1) -> bool:
    """Pump the ib_async event loop until the snapshot ticker fills.

    ``reqMktData(..., snapshot=True)`` returns immediately but the ticker
    fields (bid, ask, last, ...) only populate after the event loop
    processes the incoming tick.  This helper calls ``ib.sleep()`` in
    short increments, checking ``_tick_has_data`` on each cycle, and
    exits as soon as real market data arrives.

    Uses ``ib.sleep()`` (not ``waitOnUpdate``) because ``ib.sleep``
    reliably processes all pending socket messages on each call, while
    ``waitOnUpdate`` can return True for unrelated messages, causing
    premature exit with NaN fields.

    Returns:
        True if real market data arrived before the deadline, False on timeout.
    """
    import time as _time

    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        if _tick_has_data(ticker):
            return True
        _sleep(ib, poll_interval)
    return _tick_has_data(ticker)


def get_quote(
    symbol: str,
    *,
    config: IBKRLocalConfig | None = None,
    exchange: str = "SMART",
    currency: str = "USD",
    sec_type: str = "STK",
) -> dict[str, Any]:
    """Fetch a top-of-book quote snapshot."""
    cfg = config or load_config()
    ib = _pool.acquire(cfg)
    try:
        _verified_accounts(ib, cfg)
        contract = _make_contract(symbol, exchange=exchange, currency=currency, sec_type=sec_type)
        _qualify_contract(ib, contract)
        tier_unapplied = _apply_market_data_type(ib, cfg)
        ticker = ib.reqMktData(contract, "", True, False)
        received = _wait_for_tick(ib, ticker)
        tier = MARKET_DATA_TYPES.get(cfg.market_data_type, str(cfg.market_data_type))
        result = {
            "status": "ok" if received else "no_data",
            "symbol": symbol.upper(),
            "exchange": exchange,
            "con_id": contract.conId,
            "currency": currency,
            "market_data_type_requested": tier,
            "market_data_type_applied": None if tier_unapplied else tier,
            "quote": {
                "bid": _optional_number(ticker, "bid"),
                "ask": _optional_number(ticker, "ask"),
                "last": _optional_number(ticker, "last"),
                "close": _optional_number(ticker, "close"),
                "volume": _optional_number(ticker, "volume"),
                "time": str(_obj_get(ticker, "time", "")),
            },
        }
        if tier_unapplied:
            result["warning"] = _unapplied_tier_warning(tier, tier_unapplied)
        if not received:
            result["error"] = (
                f"No market data arrived for {symbol.upper()}. "
                + (
                    f"The '{tier}' tier was not applied, so TWS most likely used its "
                    "live tier, which needs a market-data subscription for this "
                    "instrument. "
                    if tier_unapplied
                    else f"The '{tier}' tier was applied, so a missing market-data "
                    "subscription is an unlikely cause. "
                )
                + "Other causes: the market is closed (try market_data_type 2 or 4 "
                "for frozen last-known prices), or the symbol/exchange pair is wrong."
            )
        return result
    finally:
        _pool.release()


def get_historical_bars(
    symbol: str,
    *,
    config: IBKRLocalConfig | None = None,
    exchange: str = "SMART",
    currency: str = "USD",
    sec_type: str = "STK",
    duration: str = "30 D",
    bar_size: str = "1 day",
    what_to_show: str = "TRADES",
    use_rth: bool = True,
) -> dict[str, Any]:
    """Fetch historical bars from local TWS / IB Gateway."""
    cfg = config or load_config()
    ib = _pool.acquire(cfg)
    try:
        _verified_accounts(ib, cfg)
        contract = _make_contract(symbol, exchange=exchange, currency=currency, sec_type=sec_type)
        _qualify_contract(ib, contract)
        tier_unapplied = _apply_market_data_type(ib, cfg)
        bars = ib.reqHistoricalData(
            contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=use_rth,
            formatDate=1,
        )
        tier = MARKET_DATA_TYPES.get(cfg.market_data_type, str(cfg.market_data_type))
        if not bars or any(not _obj_get(bar, "date") or not all(
            _finite(_obj_get(bar, field)) for field in ("open", "high", "low", "close")
        ) for bar in bars):
            raise IBKRConnectionError("No complete IBKR bars. Check the instrument, time range and permissions.")
        result = {
            "status": "ok",
            "symbol": symbol.upper(),
            "duration": duration,
            "bar_size": bar_size,
            "market_data_type_requested": tier,
            "market_data_type_applied": None if tier_unapplied else tier,
            "bars": [_bar_to_dict(bar) for bar in bars],
        }
        if tier_unapplied:
            result["warning"] = _unapplied_tier_warning(tier, tier_unapplied)
        return result
    finally:
        _pool.release()


class _TwsPool:
    """Thread-local IB connection pool with per-thread reference counting.

    Each worker thread gets its own ``ib_async.IB`` socket with a unique
    client ID.  The connection is lazily created and reused across
    multiple tool calls within the same thread; it is disconnected only
    when the refcount drops to zero (balanced acquire/release).

    This avoids client-ID collisions in the agent's parallel tool
    executor while respecting ``ib_async``'s single-thread-per-socket
    design — no socket is shared across threads.
    """

    _counter = itertools.count(1)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._local = threading.local()

    @staticmethod
    def _new_client_id(base: int) -> int:
        return base + next(_TwsPool._counter)

    def acquire(self, config: IBKRLocalConfig) -> Any:
        refcount = getattr(self._local, "refcount", 0)
        if refcount > 0:
            if self._local.config != config:
                raise IBKRConnectionError("Nested IBKR reads must use the same gateway and account.")
            self._local.refcount = refcount + 1
            return self._local.ib

        # ib_async binds manual orders automatically for client ID zero,
        # even on a read-only connection. The pool adds a positive sequence.
        if config.client_id < 0:
            raise IBKRConnectionError("Use a nonnegative base client ID for read-only TWS access.")
        if not tcp_port_open(config.host, config.port):
            raise IBKRConnectionError(
                f"No TWS / IB Gateway socket is listening at {config.host}:{config.port}. "
                "Open TWS or IB Gateway, log in, and enable API socket clients."
            )
        module = _require_ib_async()
        # ib_async 2.2+ broadcasts even a normal disconnect to every blocking
        # request. Keep the entire outer session exclusive through disconnect.
        self._local.exclusive = getattr(module, "__version_info__", ()) >= (2, 2)
        if self._local.exclusive and not self._lock.acquire(timeout=config.timeout):
            raise IBKRConnectionError("Another IBKR read is still active. Retry when it finishes.")
        try:
            return self._connect(module, config)
        except BaseException:
            if self._local.exclusive:
                self._lock.release()
            raise

    def _connect(self, module: ModuleType, config: IBKRLocalConfig) -> Any:
        ib = module.IB()
        ib.RaiseRequestErrors = True
        ib.RequestTimeout = config.timeout
        unique_id = self._new_client_id(config.client_id)
        try:
            ib.connect(
                config.host,
                config.port,
                clientId=unique_id,
                timeout=config.timeout,
                readonly=True,
                raiseSyncErrors=True,
                account=config.account or "",
            )
        except Exception as exc:
            try:
                ib.disconnect()
            except Exception:
                pass
            raise IBKRConnectionError(
                "Cannot synchronize TWS / IB Gateway. Check the SDK, read-only API access and local port."
            ) from exc
        self._local.config = config
        self._local.ib = ib
        self._local.refcount = 1
        return ib

    def release(self) -> None:
        refcount = getattr(self._local, "refcount", 0)
        if refcount <= 0:
            return
        refcount -= 1
        if refcount > 0:
            self._local.refcount = refcount
            return
        self._local.refcount = 0
        ib = getattr(self._local, "ib", None)
        if ib is not None:
            try:
                ib.disconnect()
            except Exception:
                pass
            finally:
                self._local.ib = None
                if self._local.exclusive:
                    self._lock.release()


_pool = _TwsPool()


def _require_ib_async() -> ModuleType:
    try:
        import ib_async  # type: ignore
    except ModuleNotFoundError as exc:
        raise IBKRDependencyError(f"ib_async is not installed. Run `{_SDK_INSTALL}`.") from exc
    # 2.0.1 caches a single asyncio loop across all gateway worker threads.
    if getattr(ib_async, "__version_info__", (2, 1)) < (2, 1):
        raise IBKRDependencyError(f"Threaded IBKR reads require ib_async 2.1 or newer. Run `{_SDK_INSTALL}`.")
    return ib_async


def _finite(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _json_number(value):
    """Keep ordinary SDK numbers numeric, preserving finer decimals without rounding."""
    if not isinstance(value, Decimal):
        return value
    if not value.is_finite():
        return None
    number = float(value)
    if math.isfinite(number) and Decimal(str(number)) == value:
        return number
    return str(value)


def _optional_number(item, field):
    value = _obj_get(item, field)
    if not _finite(value) or abs(float(value)) == sys.float_info.max:
        return None
    return _json_number(value)


def _matches_environment(account, profile):
    pattern = {"paper": r"DU[0-9]+", "live-readonly": r"U[0-9]+"}.get(profile)
    return bool(pattern and isinstance(account, str) and re.fullmatch(pattern, account))


def _verified_accounts(ib, cfg):
    accounts = ib.managedAccounts()
    if isinstance(accounts, str):
        accounts = accounts.split(",")
    if not isinstance(accounts, (list, tuple)) or not accounts:
        raise IBKRProfileMismatchError("No managed accounts returned. Check the TWS login.")
    if any(not _matches_environment(value, cfg.profile) for value in accounts):
        raise IBKRProfileMismatchError("Check TWS environment. Supported accounts are DU (paper) and U (live).")
    if len(set(accounts)) != len(accounts) or (cfg.account and cfg.account not in accounts):
        raise IBKRProfileMismatchError("Check the selected IBKR account in Connections.")
    return accounts


def _selected_account(ib, cfg):
    accounts = _verified_accounts(ib, cfg)
    if not cfg.account and len(accounts) != 1:
        raise IBKRProfileMismatchError("Select one managed IBKR account for this connection.")
    return cfg.account or accounts[0]


def _belongs(account, selected):
    if not isinstance(account, str) or not re.fullmatch(r"DU[0-9]+" if selected.startswith("DU") else r"U[0-9]+", account):
        raise IBKRProfileMismatchError("IBKR returned an unassigned row. Check the selected account.")
    return account == selected


def account_choices(config: IBKRLocalConfig) -> list[dict[str, Any]]:
    """List managed accounts from the configured read-only gateway.

    Args:
        config: Saved endpoint and environment.

    Returns:
        Masked account labels and exact selection references.

    Raises:
        IBKRProfileMismatchError: The gateway environment cannot be confirmed.
    """
    cfg = replace(config, account=None)
    ib = _pool.acquire(cfg)
    try:
        accounts = _verified_accounts(ib, cfg)
        width = 4
        while len({value[-width:] for value in accounts}) < len(accounts):
            width += 1
        return [
            {"account_ref": value, "label": f"IBKR · …{value[-width:]}",
             "deactivated": False, "is_default": False, "agentic_allowed": False}
            for value in accounts
        ]
    finally:
        _pool.release()


def _make_contract(symbol: str, *, exchange: str, currency: str, sec_type: str) -> Any:
    module = _require_ib_async()
    clean_symbol = symbol.strip().upper()
    clean_type = sec_type.strip().upper()
    if clean_type == "STK" and hasattr(module, "Stock"):
        return module.Stock(clean_symbol, exchange, currency)
    contract = module.Contract()
    contract.symbol = clean_symbol
    contract.secType = clean_type
    contract.exchange = exchange
    contract.currency = currency
    return contract


def _qualify_contract(ib: Any, contract: Any) -> None:
    """Qualify the contract, populating conId and exchange fields.

    Raises IBKRConnectionError if qualification fails.
    """
    try:
        identity = (contract.symbol, contract.secType, contract.currency)
        matches = ib.qualifyContracts(contract)
        if (not matches or len(matches) != 1 or matches[0] is not contract or not contract.conId
                or identity != (contract.symbol, contract.secType, contract.currency)):
            raise ValueError("Expected a single matching contract.")
    except Exception as exc:
        raise IBKRConnectionError(
            f"Failed to qualify contract {contract}: {exc}"
        ) from exc


def _sleep(ib: Any, seconds: float) -> None:
    if hasattr(ib, "sleep"):
        ib.sleep(seconds)




def _clean_market_data_type(value: Any) -> int:
    """Normalize a market-data tier, accepting either the code or its name."""
    if value is None or value == "":
        return DEFAULT_MARKET_DATA_TYPE
    if isinstance(value, str):
        text = value.strip().lower()
        for code, name in MARKET_DATA_TYPES.items():
            if text == name:
                return code
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError(
                f"market_data_type must be one of {sorted(MARKET_DATA_TYPES)} "
                f"or {sorted(MARKET_DATA_TYPES.values())}"
            ) from exc
    code = int(value)
    if code not in MARKET_DATA_TYPES:
        raise ValueError(f"market_data_type must be one of {sorted(MARKET_DATA_TYPES)}")
    return code


def _account_value_to_dict(item: Any) -> dict[str, Any]:
    return {
        "account": _obj_get(item, "account"),
        "tag": _obj_get(item, "tag"),
        "value": _json_number(_obj_get(item, "value")),
        "currency": _obj_get(item, "currency"),
        "model_code": _obj_get(item, "modelCode"),
    }


def _trade_to_dict(trade: Any) -> dict[str, Any]:
    return {
        "contract": _contract_to_dict(_obj_get(trade, "contract")),
        "order": _order_to_dict(_obj_get(trade, "order")),
        "status": _order_status_to_dict(_obj_get(trade, "orderStatus")),
    }


def _order_to_dict(order: Any) -> dict[str, Any]:
    return {
        "order_id": _obj_get(order, "orderId"),
        "action": _obj_get(order, "action"),
        "order_type": _obj_get(order, "orderType"),
        "total_quantity": _optional_number(order, "totalQuantity"),
        "limit_price": _optional_number(order, "lmtPrice"),
        "aux_price": _optional_number(order, "auxPrice"),
        "tif": _obj_get(order, "tif"),
        "account": _obj_get(order, "account"),
    }


def _order_status_to_dict(status: Any) -> dict[str, Any]:
    return {
        "status": _obj_get(status, "status"),
        "filled": _optional_number(status, "filled"),
        "remaining": _optional_number(status, "remaining"),
        "avg_fill_price": _optional_number(status, "avgFillPrice"),
    }


def _request_fills(ib, filters):
    """Read the response before ib_async 3 reuses a cached Fill for the same execId."""
    wrapper = getattr(ib, "wrapper", None)
    registry = getattr(wrapper, "requests", None)
    if registry is None:
        # Older 2.x wrappers return the individual reports directly.
        return ib.reqExecutions(filters)

    original = wrapper.execDetails
    reports = []

    def capture(reqId, contract, execution):
        request = registry.find_by_reqid(reqId)
        if request is not None:
            reports.append((request.container, {"contract": contract, "execution": execution}))
        original(reqId, contract, execution)

    # Only this thread's read-only connection is wrapped. Keep the SDK's
    # request lifecycle, callbacks and live fill cache intact.
    wrapper.execDetails = capture
    try:
        fills = ib.reqExecutions(filters)
    finally:
        wrapper.execDetails = original

    # Both SDK generations return the request's own accumulator. Ignore
    # unrelated requests and unsolicited live reports on the same connection.
    rows = [row for container, row in reports if container is fills]
    if not isinstance(fills, (list, tuple)) or len(rows) != len(fills):
        raise IBKRConnectionError("Incomplete IBKR execution response. Refresh the TWS Trade Log.")
    return rows


def _session_fills(items, selected):
    """Keep the highest IBKR correction per execution, never group by order."""
    if not isinstance(items, (list, tuple)):
        raise IBKRConnectionError("Missing IBKR executions. Check TWS Trade Log and retry.")
    groups = {}
    for item in items:
        execution = _obj_get(item, "execution", item)
        if not _belongs(_obj_get(execution, "acctNumber"), selected):
            continue
        row = _execution_to_dict(item)
        identifier = row["exec_id"]
        root, dot, suffix = identifier.rpartition(".")
        # TWS uses digits after the final dot for corrections. An opaque
        # identifier without that suffix can only match itself.
        corrected = bool(root and dot and re.fullmatch(r"[0-9]+", suffix))
        key = (corrected, root if corrected else identifier)
        revision = int(suffix) if corrected else 0
        versions = groups.setdefault(key, {})
        if revision in versions and versions[revision] != row:
            raise IBKRConnectionError("Conflicting IBKR execution ID. Reconcile with the TWS Trade Log.")
        versions[revision] = row
    fills = []
    for versions in groups.values():
        latest = versions[max(versions)]
        if latest.pop("pending_price_revision"):
            raise IBKRConnectionError("An IBKR execution price is pending revision. Refresh after confirmation.")
        for field in ("shares", "price"):
            latest[field] = _json_number(latest[field])
        latest["superseded_exec_ids"] = [versions[n]["exec_id"] for n in sorted(versions)[:-1]]
        fills.append(latest)
    return fills


def _execution_to_dict(item: Any) -> dict[str, Any]:
    execution = _obj_get(item, "execution", item)
    contract = _contract_to_dict(_obj_get(item, "contract"))
    identifier = _obj_get(execution, "execId")
    stamp = _obj_get(execution, "time")
    shares = _optional_number(execution, "shares")
    price = _optional_number(execution, "price")
    pending = _obj_get(execution, "pendingPriceRevision")
    if (not isinstance(identifier, str) or not 0 < len(identifier) <= 256 or identifier != identifier.strip()
            or not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.year <= 1970
            or type(pending) is not bool or _obj_get(execution, "side") not in ("BOT", "SLD")
            or shares is None or float(shares) <= 0 or price is None
            or not all(isinstance(contract[k], str) and contract[k].strip() for k in ("symbol", "sec_type", "currency"))
            or type(contract["con_id"]) is not int or contract["con_id"] <= 0
            or (contract["sec_type"] == "STK" and float(price) <= 0)):
        raise IBKRConnectionError("Incomplete IBKR execution. Reconcile with the TWS Trade Log and retry.")
    return {
        "contract": contract,
        "exec_id": identifier,
        "pending_price_revision": pending,
        "account": _obj_get(execution, "acctNumber"),
        "side": _obj_get(execution, "side"),
        # Compare exact quantities before formatting the winning revision for JSON.
        "shares": Decimal(str(shares)),
        "price": Decimal(str(price)),
        "time": stamp.astimezone(timezone.utc).isoformat(),
    }


def _contract_to_dict(contract: Any) -> dict[str, Any]:
    return {
        "symbol": _obj_get(contract, "symbol"),
        "local_symbol": _obj_get(contract, "localSymbol"),
        "sec_type": _obj_get(contract, "secType"),
        "exchange": _obj_get(contract, "exchange"),
        "currency": _obj_get(contract, "currency"),
        "con_id": _obj_get(contract, "conId"),
    }


def _bar_to_dict(bar: Any) -> dict[str, Any]:
    return {
        "date": str(_obj_get(bar, "date", "")),
        "open": _optional_number(bar, "open"),
        "high": _optional_number(bar, "high"),
        "low": _optional_number(bar, "low"),
        "close": _optional_number(bar, "close"),
        "volume": _optional_number(bar, "volume"),
        "average": _optional_number(bar, "average"),
        "bar_count": _optional_number(bar, "barCount"),
    }
