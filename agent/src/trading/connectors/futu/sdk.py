"""Futu (moomoo) connector via the official ``futu-api`` SDK.

Read-only connections may pin a specific OpenD account. Trade profiles resolve
their own account separately before unlocking or submitting.

Architecture is a LOCAL OpenD gateway (default ``127.0.0.1:11111``), exactly
like IBKR's local TWS / IB Gateway: OpenD runs on the operator's machine, holds
the Futu login, and the SDK speaks to it over a local socket. Vibe-Trading never
sees Futu credentials. A TCP-port-open probe runs before every connect so a
missing gateway degrades to a clean error instead of an SDK stack trace.

Paper-vs-live identity guard (the documented Futu discriminator): every account
row from ``OpenSecTradeContext.get_acc_list()`` carries a ``trd_env`` field
(``SIMULATE`` for paper, ``REAL`` for live). The connector resolves the account
whose ``trd_env`` matches the selected profile's environment; if a non-zero
``acc_id`` is configured, that row's ``trd_env`` must match the profile or the
guard fails closed. This pins ``paper_guard="trd_env_acc_list"``.

Futu SDK calls return ``(ret_code, data)`` tuples (and ``request_history_kline``
returns a 3-tuple ``(ret, df, page_key)``); ``data`` is typically a pandas
DataFrame which we convert with ``to_dict("records")`` before field mapping.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import math
import re
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from src.trading.order_terms import order_terms_error, write_profile_error
from src.config.paths import get_runtime_root
from src.trading.equity_orders import limit_commitment

CONFIG_FILENAME = "futu.json"

#: Default local OpenD gateway endpoint.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 11111

#: Profiles this connector understands and their default account environment.
PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

#: Currency the funds query requests balances in; it labels a multi-currency
#: account's row (see ``_account_to_dict``). HKD matches the SDK's own default
#: for this argument.
ACCOUNT_CURRENCY = "HKD"

#: Futu's placeholder for a field it does not report, currency included
#: (``NoneDataValue`` / ``Currency.NONE``).
_NO_DATA = "N/A"

#: Maps the connector environment to the Futu ``TrdEnv`` enum member name.
_ENV_TO_TRD_ENV = {
    "paper": "SIMULATE",
    "live": "REAL",
}


class FutuDependencyError(RuntimeError):
    """Raised when the optional ``futu-api`` package is not installed."""


class FutuConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


class FutuProfileMismatchError(RuntimeError):
    """Raised when a profile's account does not match its declared environment."""


@dataclass(frozen=True)
class FutuConfig:
    """Futu connector connection settings.

    Args:
        host: Local host where the OpenD gateway listens.
        port: OpenD socket port (default 11111).
        profile: ``paper``, ``live-readonly`` or ``live``.
        security_firm: Futu security firm, e.g. ``FUTUSECURITIES``.
        filter_trdmarket: Trade market filter for the trade context, e.g. ``HK``.
        acc_id: Account id; ``0`` means resolve by ``trd_env``.
        timeout: Network/connect timeout in seconds.
        readonly: Not consulted by the order methods. Whether a profile may place or
            cancel orders is gated first by its ``TradingProfile.readonly`` in the
            trading service.
    """

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    profile: str = "paper"
    security_firm: str = "FUTUSECURITIES"
    filter_trdmarket: str = "HK"
    acc_id: int = 0
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "FutuConfig":
        """Build a config from a JSON-like mapping, normalizing the profile.

        Args:
            data: Mapping with any subset of config fields.

        Returns:
            A normalized :class:`FutuConfig`.

        Raises:
            FutuConfigError: If the profile is not a recognized value.
        """
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise FutuConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        return cls(
            host=str(payload.get("host") or DEFAULT_HOST).strip(),
            port=int(payload.get("port") or DEFAULT_PORT),
            profile=profile,
            security_firm=str(payload.get("security_firm") or "FUTUSECURITIES").strip().upper(),
            filter_trdmarket=str(payload.get("filter_trdmarket") or "HK").strip().upper(),
            acc_id=_account_number(payload.get("acc_id", 0), allow_auto=True),
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        profile: str | None = None,
        security_firm: str | None = None,
        filter_trdmarket: str | None = None,
        acc_id: int | None = None,
    ) -> "FutuConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if host is not None:
            payload["host"] = host
        if port is not None:
            payload["port"] = port
        if profile is not None:
            payload["profile"] = profile
        if security_firm is not None:
            payload["security_firm"] = security_firm
        if filter_trdmarket is not None:
            payload["filter_trdmarket"] = filter_trdmarket
        if acc_id is not None:
            payload["acc_id"] = acc_id
        return FutuConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def trd_env_name(self) -> str:
        """Return the Futu ``TrdEnv`` member name (``SIMULATE`` or ``REAL``)."""
        return _ENV_TO_TRD_ENV.get(self.environment, "SIMULATE")


_OVERRIDE_KEYS = ("host", "port", "profile", "security_firm", "filter_trdmarket", "acc_id")


def build_config(profile_config: Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> "FutuConfig":
    """Resolve the effective config: saved file ← profile defaults ← CLI overrides.

    Gateway endpoint and account settings, including ``filter_trdmarket``,
    come from the saved ``~/.vibe-trading/futu.json`` (HK when that file does
    not set a market). The selected connector profile supplies the trade
    ``profile`` only; CLI/tool overrides win last.

    Args:
        profile_config: The connector profile's ``config`` dict.
        overrides: Per-call overrides (only known config keys are applied).

    Returns:
        A normalized :class:`FutuConfig`.
    """
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = FutuConfig.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level Futu config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> FutuConfig:
    """Load Futu settings from ``~/.vibe-trading/futu.json``."""
    path = config_path()
    if not path.exists():
        return FutuConfig()
    try:
        return FutuConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise FutuConfigError(f"invalid Futu config at {path}: {exc}") from exc


def save_config(config: FutuConfig) -> Path:
    """Persist Futu settings with owner-only permissions."""
    return save_private_config(config_path(), config)


def futu_available() -> bool:
    """Return whether the optional ``futu-api`` SDK can be imported."""
    try:
        _require_futu()
        return True
    except FutuDependencyError:
        return False


def check_status(config: FutuConfig | None = None) -> dict[str, Any]:
    """Check SDK readiness, gateway reachability, and account identity.

    Returns a JSON-serializable health report that degrades cleanly when the
    OpenD gateway is not running or ``futu-api`` is not installed. Does not place
    or mutate any broker state.

    Args:
        config: Optional target config; loaded from disk when omitted.

    Returns:
        A health report dict.
    """
    cfg = config or load_config()
    # ``connection_state``/``error_code``/``last_checked_at`` are the envelope
    # /live/status reads through a closed vocabulary (live_routes.py
    # _CONNECTION_STATES / _ERROR_CODES). Omitting them is not a cosmetic gap:
    # the Web UI treats anything other than "connected"/"ready" as unavailable,
    # so a working OpenD connection rendered as down. Same shape as longbridge.
    report: dict[str, Any] = {
        "status": "ok",
        "connection_state": "connected",
        "error_code": None,
        "error": None,
        "config": _public_config(cfg),
        "sdk": {"package": "futu-api", "installed": futu_available()},
        "paper_guard": "trd_env_acc_list",
        "trd_env": cfg.trd_env_name,
    }

    gateway_open = tcp_port_open(cfg.host, cfg.port)
    report["gateway"] = {"host": cfg.host, "port": cfg.port, "open": gateway_open}
    if not gateway_open:
        return _status_error(
            report,
            "network_unreachable",
            f"No Futu OpenD gateway is listening at {cfg.host}:{cfg.port}. "
            "Start OpenD, log in, and confirm the API port.",
        )

    if not report["sdk"]["installed"]:
        return _status_error(
            report,
            "sdk_missing",
            "Optional dependency missing: install with `pip install futu-api`.",
        )

    try:
        snapshot = get_account_snapshot(cfg)
    except Exception as exc:  # noqa: BLE001 - health endpoint reports cleanly
        return _status_error(report, "broker_error", str(exc))

    if (not isinstance(snapshot, dict) or snapshot.get("status") != "ok"
            or snapshot.get("profile") != cfg.profile or snapshot.get("trd_env") != cfg.trd_env_name):
        return _status_error(report, "broker_error", "Check the OpenD account and trading environment.")
    try:
        observed = _account_number(snapshot.get("acc_id"))
    except FutuConfigError:
        return _status_error(report, "broker_error", "OpenD account read failed. Check account access.")
    if cfg.acc_id and observed != cfg.acc_id:
        return _status_error(report, "broker_error", "Check the selected account in OpenD.")
    report["account"] = {
        "profile": snapshot["profile"],
        "trd_env": snapshot["trd_env"],
        "acc_id": observed,
    }
    report["last_checked_at"] = datetime.now(timezone.utc).isoformat()
    return report


def _status_error(report: dict[str, Any], code: str, message: str) -> dict[str, Any]:
    """Stamp a failed health report with the closed-vocabulary diagnostics."""
    report.update(
        status="error",
        connection_state="error",
        error_code=code,
        error=message,
    )
    return report


def get_account_snapshot(config: FutuConfig | None = None) -> dict[str, Any]:
    """Fetch account funds/assets for the resolved account."""
    cfg = config or load_config()
    trade_ctx = _trade_ctx(cfg)
    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)
        result = trade_ctx.accinfo_query(
            trd_env=trd_env, acc_id=acc_id, currency=ACCOUNT_CURRENCY
        )
        if isinstance(result, tuple) and len(result) >= 2 and result[0] != _require_futu().RET_OK:
            return {"status": "error", "error": _query_failure("accinfo_query", result), "assets": []}
        # AccInfoQuery returns one consolidated row per requested account.
        # Cash by currency is already included in that row's total_assets.
        rows = _table_rows(result)
        if (not rows or len(rows) != 1 or not _finite(rows[0].get("total_assets"))
                or str(rows[0].get("acc_id", acc_id)) != str(acc_id)
                or rows[0].get("trd_env", trd_env) != trd_env):
            return {"status": "error", "error": "OpenD funds unavailable. Check the selected account and refresh.", "assets": []}
        return {
            "status": "ok",
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "assets": [_account_to_dict(row, ACCOUNT_CURRENCY) for row in rows],
        }
    finally:
        _close(trade_ctx)


def get_positions(config: FutuConfig | None = None) -> dict[str, Any]:
    """Fetch current positions for the resolved account."""
    cfg = config or load_config()
    trade_ctx = _trade_ctx(cfg)
    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)
        result = trade_ctx.position_list_query(trd_env=trd_env, acc_id=acc_id, refresh_cache=True)
        ret = result[0] if isinstance(result, (list, tuple)) and len(result) >= 2 else None
        futu = _require_futu()
        if ret is not None and ret != getattr(futu, "RET_OK", 0):
            # The mandate gate fails closed only on an explicit error, so a
            # rejected query must not flatten into an empty position list
            # (#1207 Phase 0).
            return {
                "status": "error",
                "error": _query_failure("position_list_query", result),
                "positions": [],
            }
        rows = _table_rows(result)
        if rows is None or any(not _valid_position(row, acc_id) for row in rows):
            return {"status": "error", "error": "Invalid OpenD positions. Check the account and retry.", "positions": []}
        return {
            "status": "ok",
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "positions": [_position_to_dict(row) for row in rows],
        }
    finally:
        _close(trade_ctx)


def get_open_orders(config: FutuConfig | None = None, *, include_executions: bool = False) -> dict[str, Any]:
    """Fetch open orders and, optionally, recent fills (deals)."""
    cfg = config or load_config()
    trade_ctx = _trade_ctx(cfg)
    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)
        orders = _table_rows(trade_ctx.order_list_query(trd_env=trd_env, acc_id=acc_id, refresh_cache=True))
        if orders is None or any(not row.get("order_id") or not row.get("order_status") for row in orders):
            return {"status": "error", "error": "OpenD orders unavailable. Check account access."}
        closed = {"SUBMIT_FAILED", "FILLED_ALL", "CANCELLED_PART", "CANCELLED_ALL",
                  "FAILED", "DISABLED", "DELETED", "FILL_CANCELLED"}
        result: dict[str, Any] = {
            "status": "ok",
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "open_orders": [_order_to_dict(row) for row in orders if row["order_status"] not in closed],
        }
        _pending_commitments(cfg, result["open_orders"])
        if include_executions:
            deals = _table_rows(trade_ctx.deal_list_query(trd_env=trd_env, acc_id=acc_id))
            if deals is None or any(not row.get("deal_id") for row in deals):
                return {"status": "error", "error": "OpenD fills unavailable. Check account access."}
            result["executions"] = [_deal_to_dict(row) for row in deals]
        return result
    finally:
        _close(trade_ctx)


def get_quote(symbol: str, *, config: FutuConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch a market-snapshot quote for ``symbol`` (e.g. ``HK.00700``)."""
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        rows = _records(_unwrap(quote_ctx.get_market_snapshot([code])))
        if len(rows) != 1 or rows[0].get("code") != code or not any(
            _finite(rows[0].get(k)) and float(rows[0][k]) > 0 for k in ("last_price", "bid_price", "ask_price")
        ):
            return {"status": "error", "symbol": code, "error": "Check OpenD quote access and symbol."}
        payload = _quote_to_dict(rows[0])
        return {"status": "ok", "symbol": code, "quote": payload}
    finally:
        _close(quote_ctx)


#: Canonical period token → Futu ``KLType`` attribute name.
#: ``1H``/``4H``/``1D``/``1W`` alias the lowercase forms; ``1m`` vs ``1M`` stays
#: case-sensitive. ``4h``/``4H`` map to ``K_240M`` (not ``K_60M``).
_KLTYPE_MAP = {
    "1m": "K_1M",
    "5m": "K_5M",
    "15m": "K_15M",
    "30m": "K_30M",
    "1h": "K_60M",
    "1H": "K_60M",
    "4h": "K_240M",
    "4H": "K_240M",
    "1d": "K_DAY",
    "1D": "K_DAY",
    "1w": "K_WEEK",
    "1W": "K_WEEK",
    "1M": "K_MON",
}


def get_historical_bars(
    symbol: str,
    *,
    config: FutuConfig | None = None,
    period: str = "1d",
    limit: int = 90,
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical K-line bars for ``symbol`` (e.g. ``US.AAPL``).

    Bars are forward-adjusted (Futu ``AuType.QFQ``, the SDK default, passed
    explicitly so a futu-side default change cannot silently switch the
    caliber). The response declares the caliber in ``adjustment``.
    """
    cfg = config or load_config()
    futu = _require_futu()
    ktype_name = _KLTYPE_MAP.get(period.strip())
    if not ktype_name or not hasattr(futu.KLType, ktype_name):
        return {"status": "error", "error": "Unsupported Futu interval. Check the period and SDK version."}
    ktype = getattr(futu.KLType, ktype_name)
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        autype = getattr(getattr(futu, "AuType", None), "QFQ", None)
        request: dict[str, Any] = {"ktype": ktype, "max_count": int(limit)}
        if autype is not None:
            request["autype"] = autype
        rows = _records(_unwrap(quote_ctx.request_history_kline(code, **request)))
        if not rows or any(row.get("code") != code or not row.get("time_key")
                           or not all(_finite(row.get(k)) for k in ("open", "high", "low", "close")) for row in rows):
            return {"status": "error", "symbol": code, "period": period, "adjustment": "qfq",
                    "error": "No complete OpenD bars. Check symbol, interval and data permissions."}
        return {
            "status": "ok",
            "symbol": code,
            "period": period,
            "adjustment": "qfq",
            "bars": [_bar_to_dict(row) for row in rows],
        }
    finally:
        _close(quote_ctx)


# ---------------------------------------------------------------------------
# Extended read-only data: rehab, capital flow, history deals, earnings
# calendar, account cash flow, and financial statements. All read-only, no
# order placement. These unlock fundamental analysis, attribution, and
# shadow-account workflows that the original five endpoints do not cover.
# ---------------------------------------------------------------------------


def get_rehab(
    symbol: str, *, config: FutuConfig | None = None, **_: Any
) -> dict[str, Any]:
    """Fetch dividend / split / rights-issue adjustment factors for ``symbol``.

    Args:
        symbol: Futu instrument code, e.g. ``HK.00700`` / ``US.AAPL``.
        config: Effective connector config; loaded from disk when omitted.

    Returns:
        Dict containing ``status`` and ``ex_dividend_events`` — a list of
        adjustment-factor rows (ex-date, cash dividend, share ratio, forward
        and backward adjustment factors A/B). Pass these into a backtest engine
        to compute forward-adjusted close prices and avoid dividend-driven gaps.
    """
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        rows = _records(_unwrap(quote_ctx.get_rehab(code)))
        return {
            "status": "ok",
            "symbol": code,
            "ex_dividend_events": rows,
        }
    finally:
        _close(quote_ctx)


def get_capital_flow(
    symbol: str,
    *,
    config: FutuConfig | None = None,
    period_type: str = "INTRADAY",
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical capital flow for ``symbol``.

    Args:
        symbol: Futu instrument code, e.g. ``HK.00700``.
        period_type: ``INTRADAY`` / ``DAY`` / ``WEEK`` / ``MONTH``.
        config: Effective connector config; loaded from disk when omitted.

    Returns:
        Dict containing ``status``, ``symbol``, ``period_type``, and
        ``flows`` (a list of intraday/daily main-flow rows with super/big/mid/small
        inflow buckets). Use the ``super_in_flow`` + ``big_in_flow`` columns to
        gauge institutional activity.
    """
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        rows = _records(
            _unwrap(quote_ctx.get_capital_flow(code, period_type=period_type))
        )
        return {
            "status": "ok",
            "symbol": code,
            "period_type": period_type,
            "flows": rows,
        }
    finally:
        _close(quote_ctx)


def get_capital_distribution(
    symbol: str, *, config: FutuConfig | None = None, **_: Any
) -> dict[str, Any]:
    """Fetch today's live capital distribution snapshot for ``symbol``.

    Returns the latest in-flow vs out-flow split across super/big/mid/small
    buckets — useful for live "are institutions accumulating right now?" checks.
    """
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        rows = _records(_unwrap(quote_ctx.get_capital_distribution(code)))
        return {
            "status": "ok",
            "symbol": code,
            "distribution": rows,
        }
    finally:
        _close(quote_ctx)


def get_history_deals(
    start: str,
    end: str,
    *,
    config: FutuConfig | None = None,
    code: str = "",
    **_: Any,
) -> dict[str, Any]:
    """Fetch historical FILL records (executed deals) for shadow-account analysis.

    Unlike ``history_order_list_query`` (which returns intent), this returns only
    orders that ACTUALLY filled, with fill price, qty, counter broker, fee, and
    settlement date. Required for true cost-basis reconstruction.

    Args:
        start: Start date string ``YYYY-MM-DD`` (Futu caps single-query window at
            360 days).
        end: End date string ``YYYY-MM-DD`` (inclusive). Pass empty string for
            "today".
        code: Optional Futu instrument code filter, e.g. ``HK.00700``. Empty
            string returns fills across all symbols.
        config: Effective connector config; loaded from disk when omitted.

    Returns:
        Dict containing ``status``, ``start``, ``end``, ``code``, and ``deals``
        — a list of fill records with deal_id, order_id, code, qty, price,
        trd_side, create_time, counter_broker_name.
    """
    cfg = config or load_config()
    trade_ctx = _trade_ctx(cfg)
    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)
        kwargs: dict[str, Any] = dict(trd_env=trd_env, acc_id=acc_id)
        if code:
            kwargs["code"] = code.strip().upper()
        else:
            kwargs["code"] = ""
        rows = _records(
            _unwrap(trade_ctx.history_deal_list_query(start=start, end=end, **kwargs))
        )
        return {
            "status": "ok",
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "start": start,
            "end": end,
            "deals": [_deal_to_dict(row) for row in rows],
        }
    finally:
        _close(trade_ctx)


def get_acc_cash_flow(
    clearing_date: str,
    *,
    config: FutuConfig | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Fetch account cash-flow movements for a given clearing date ``YYYY-MM-DD``.

    Useful for capital management review: deposit, withdrawal, FX conversion,
    buy/sell settlement, margin interest, dividends received, fees, etc.
    """
    cfg = config or load_config()
    trade_ctx = _trade_ctx(cfg)
    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)
        rows = _records(
            _unwrap(
                trade_ctx.get_acc_cash_flow(
                    clearing_date=clearing_date, trd_env=trd_env, acc_id=acc_id
                )
            )
        )
        return {
            "status": "ok",
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "clearing_date": clearing_date,
            "cash_flows": rows,
        }
    finally:
        _close(trade_ctx)


def get_financials(
    symbol: str,
    *,
    config: FutuConfig | None = None,
    statement_type: str = "INCOME",
    num: int = 20,
    **_: Any,
) -> dict[str, Any]:
    """Fetch financial statements (income / balance / cash flow / key ratios) for ``symbol``.

    Args:
        symbol: Futu instrument code, e.g. ``HK.00700`` / ``US.AAPL``.
        statement_type: ``INCOME`` / ``BALANCE`` / ``CASH_FLOW``. Maps to
            Futu's integer statement_type codes (1/2/3). Default ``INCOME``.
        num: Maximum number of statements to return.
        config: Effective connector config; loaded from disk when omitted.

    Returns:
        Dict containing ``status``, ``symbol``, ``statement_type``, and
        ``structure_list`` + ``report_list`` — flat row dictionaries keyed by
        field name (e.g. ``"营业总收入"``) for O(1) lookups, plus a list of raw
        report dicts for full inspection.
    """
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        code = symbol.strip().upper()
        # statement_type token → integer code (Futu SDK uses int enums).
        st_int_map = {"INCOME": 1, "BALANCE": 2, "CASH_FLOW": 3, "KEY_RATIO": 4}
        st_value = st_int_map.get(statement_type.upper())
        if st_value is None:
            return {"status": "error", "error": "Choose INCOME, BALANCE, CASH_FLOW or KEY_RATIO."}
        ret_tuple = quote_ctx.get_financials_statements(
            code=code,
            statement_type=st_value,
            num=num,
        )
        # SDK returns (ret_code, dict) where dict carries next_key / structure_list /
        # report_list_*
        payload = _unwrap(ret_tuple)
        if not isinstance(payload, dict) or not isinstance(payload.get("report_list"), list):
            return {"status": "error", "error": "Check OpenD financial report access."}
        structure_list = payload.get("structure_list", [])
        # Pull all reports across pages? For v1 we return the first page only;
        # caller can re-invoke with next_key for more.
        report_lists = [
            payload.get("report_list", []),
            payload.get("report_list_annual", []),
            payload.get("report_list_quarter", []),
        ]
        merged_reports: list[Any] = []
        for rl in report_lists:
            if rl:
                merged_reports.extend(rl)
        return {
            "status": "ok",
            "symbol": code,
            "statement_type": statement_type.upper(),
            "next_key": payload.get("next_key"),
            "structure_list": structure_list,
            "report_list": merged_reports,
        }
    finally:
        _close(quote_ctx)


def get_earnings_calendar(
    *,
    config: FutuConfig | None = None,
    market: str = "US",
    begin_date: str = "",
    end_date: str = "",
    **_: Any,
) -> dict[str, Any]:
    """Fetch upcoming earnings-release dates and EPS / revenue consensus.

    Args:
        market: ``US`` / ``HK``.
        begin_date: Start ``YYYY-MM-DD``. Defaults to today.
        end_date: End ``YYYY-MM-DD``. Defaults to begin_date + 30 days.
        config: Effective connector config; loaded from disk when omitted.

    Returns:
        Dict with ``status``, ``market``, ``begin_date``, ``end_date``, and
        ``events`` — list of upcoming earnings with code, name, earnings_date,
        eps_predict, eps_actual, revenue_predict, revenue_actual, iv, iv_rank.
    """
    cfg = config or load_config()
    quote_ctx = _quote_ctx(cfg)
    try:
        futu = _require_futu()
        market_attr = market.upper()
        if market_attr not in ("US", "HK"):
            return {"status": "error", "error": "Choose US or HK for the OpenD earnings calendar."}
        m = getattr(futu.Market, market_attr)
        ret_tuple = quote_ctx.get_earnings_calendar(
            market=m,
            begin_date=begin_date or None,
            end_date=end_date or None,
        )
        events = _table_rows(ret_tuple)
        if events is None:
            return {"status": "error", "error": "Check OpenD earnings calendar access."}
        return {
            "status": "ok",
            "market": market.upper(),
            "begin_date": begin_date,
            "end_date": end_date,
            "events": events,
        }
    finally:
        _close(quote_ctx)
# ---------------------------------------------------------------------------
# Order placement (paper SIMULATE + live REAL, fail-closed)
# ---------------------------------------------------------------------------

#: Env var holding the MD5 of the Futu trade password (required to unlock live).
LIVE_TRADE_PWD_ENV = "FUTU_TRADE_PWD_MD5"

#: side token → Futu ``TrdSide`` enum member name.
_SIDE_TO_TRD_SIDE = {"buy": "BUY", "sell": "SELL"}


def place_order(
    config: FutuConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | int | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Place a Futu order through the local OpenD gateway.

    Resolves the account by ``trd_env`` (paper = SIMULATE, live = REAL), unlocks
    the trade context for live profiles only, then submits a market or limit
    order. Fails closed: every error path returns ``{"status": "error", ...}``
    instead of raising. Futu accepts only a share quantity. Any supplied
    notional is rejected before connecting to OpenD.

    Args:
        config: Effective connector config; loaded from disk when omitted.
        symbol: Futu instrument code, e.g. ``HK.00700`` / ``US.AAPL`` (passed
            through uppercased).
        side: ``buy`` or ``sell``.
        quantity: Positive whole share quantity.
        notional: Cash amount. Unsupported by Futu — present only to satisfy the
            shared contract. Omit it for every Futu order.
        order_type: ``market`` or ``limit``. ``limit`` requires ``limit_price``.
        limit_price: Limit price; required when ``order_type`` is ``limit``.
        time_in_force: Only day is supported.

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "side", "profile",
        ...}``; on any failure ``{"status": "error", "error": ...}``.
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    side_key = str(side or "").strip().lower()
    if side_key not in _SIDE_TO_TRD_SIDE:
        return _order_error(cfg, "side must be 'buy' or 'sell'")

    error = order_terms_error("futu", cfg.profile, order_type, limit_price, time_in_force)
    if error:
        return _order_error(cfg, error)

    order_kind = str(order_type or "").strip().lower()
    if order_kind not in ("market", "limit"):
        return _order_error(cfg, "order_type must be 'market' or 'limit'")

    if notional is not None:
        return _order_error(cfg, "Futu requires an explicit quantity. Omit notional.")
    if quantity is None:
        return _order_error(cfg, "quantity is required")

    try:
        raw_qty = Decimal(str(quantity))
        if not raw_qty.is_finite() or raw_qty != raw_qty.to_integral_value() or abs(raw_qty) > 2**53 - 1:
            raise ValueError
        qty_int = int(raw_qty)
    except (TypeError, ValueError, InvalidOperation):
        return _order_error(cfg, "quantity must be a whole number of shares")
    if qty_int <= 0:
        return _order_error(cfg, "quantity must be a positive whole number of shares")

    price = 0.0
    if order_kind == "limit":
        if limit_price is None:
            return _order_error(cfg, "limit_price is required for a limit order")
        try:
            price = float(limit_price)
        except (TypeError, ValueError):
            return _order_error(cfg, "limit_price must be a number")
        if not math.isfinite(price) or price <= 0 or isinstance(limit_price, bool):
            return _order_error(cfg, "limit_price must be a positive number")

    code = str(symbol or "").strip().upper()
    if not code:
        return _order_error(cfg, "symbol is required")

    try:
        futu = _require_futu()
    except FutuDependencyError as exc:
        return _order_error(cfg, str(exc))

    try:
        trade_ctx = _trade_ctx(cfg)
    except (FutuConfigError, FutuDependencyError) as exc:
        return _order_error(cfg, str(exc))

    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)

        unlock_error = _unlock_if_live(cfg, trade_ctx, futu)
        if unlock_error is not None:
            return _order_error(cfg, unlock_error)

        trd_side = getattr(futu.TrdSide, _SIDE_TO_TRD_SIDE[side_key])
        ftu_order_type = (
            futu.OrderType.MARKET if order_kind == "market" else futu.OrderType.NORMAL
        )
        unconfirmed = {
            **_order_error(cfg, "Futu submission unconfirmed. Check orders and fills in the selected account."),
            "error_code": "order_outcome_unknown", "outcome": "unknown", "retryable": False,
        }
        try:
            ret, data = trade_ctx.place_order(
                price=price, qty=qty_int, code=code, trd_side=trd_side, order_type=ftu_order_type,
                time_in_force=futu.TimeInForce.DAY, trd_env=trd_env, acc_id=acc_id,
            )
            rows = _records(data) if ret == futu.RET_OK else []
        except Exception:
            return unconfirmed
        # OpenD can return RET_OK with only an ID when the follow-up query
        # has no record. Never reconstruct accepted terms from the request.
        if len(rows) != 1:
            return unconfirmed
        row = rows[0]
        order_id = row.get("order_id")
        if (not isinstance(order_id, str) or order_id.strip().lower() in ("", "0", "none", "null", "n/a")
                or row.get("order_status") not in ("SUBMITTED", "FILLED_PART", "FILLED_ALL")
                or row.get("code") != code or row.get("trd_side") != trd_side
                or row.get("order_type") != ftu_order_type or row.get("time_in_force") != futu.TimeInForce.DAY
                or row.get("trd_env", trd_env) != trd_env or str(row.get("acc_id", acc_id)) != str(acc_id)
                or not _finite(row.get("qty")) or Decimal(str(row["qty"])) != qty_int
                or (order_kind == "limit" and (not _finite(row.get("price")) or Decimal(str(row["price"])) != Decimal(str(price))))):
            return unconfirmed

        return {
            "status": "ok",
            "order_id": order_id,
            "broker_order_status": row["order_status"],
            "symbol": code,
            "side": side_key,
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
            "order_type": order_kind,
            "quantity": qty_int,
            "limit_price": price if order_kind == "limit" else None,
            "time_in_force": str(time_in_force or "day"),
        }
    except FutuProfileMismatchError as exc:
        return _order_error(cfg, str(exc))
    except Exception as exc:  # noqa: BLE001 - order path must fail closed
        return _order_error(cfg, str(exc))
    finally:
        _close(trade_ctx)


def cancel_order(
    config: FutuConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Cancel a Futu order through the local OpenD gateway.

    Resolves the account by ``trd_env`` and unlocks for live profiles only, then
    issues ``modify_order(ModifyOrderOp.CANCEL, ...)``. Fails closed: every error
    path returns ``{"status": "error", ...}``.

    Args:
        config: Effective connector config; loaded from disk when omitted.
        order_id: The Futu order id to cancel.
        symbol: Optional instrument code; echoed back for caller context (Futu
            cancels by ``order_id`` and does not require the symbol).

    Returns:
        On success ``{"status": "ok", "order_id", "symbol", "profile", ...}``;
        on any failure ``{"status": "error", "error": ...}``.
    """
    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal

    # OpenD uses the opaque string orderIDEx, including non-numeric ids.
    if not isinstance(order_id, str) or not order_id or order_id.strip() != order_id:
        return _order_error(cfg, "Provide the exact Futu order_id string")
    oid = order_id

    code = str(symbol or "").strip().upper() or None

    try:
        futu = _require_futu()
    except FutuDependencyError as exc:
        return _order_error(cfg, str(exc))

    try:
        trade_ctx = _trade_ctx(cfg)
    except (FutuConfigError, FutuDependencyError) as exc:
        return _order_error(cfg, str(exc))

    try:
        acc_id = _resolve_acc_id(cfg, trade_ctx)
        trd_env = _trd_env_enum(cfg)

        unlock_error = _unlock_if_live(cfg, trade_ctx, futu)
        if unlock_error is not None:
            return _order_error(cfg, unlock_error)

        try:
            ret, data = trade_ctx.modify_order(
                futu.ModifyOrderOp.CANCEL, oid, 0, 0, trd_env=trd_env, acc_id=acc_id,
            )
            rows = _table_rows((ret, data)) if type(ret) is int else None
            row = rows[0] if rows and len(rows) == 1 else {}
            matched = (
                row.get("order_id") == oid
                and _trd_env_of(row) == cfg.trd_env_name
                and str(row.get("acc_id", acc_id)) == str(acc_id)
            )
        except Exception:
            matched = False
        if not matched:
            return {
                **_order_error(cfg, "Futu cancellation outcome unknown. Check the broker order before retrying."),
                "cancel_state": "unknown",
            }

        return {
            "status": "ok",
            "order_id": oid,
            "cancel_state": "requested",
            "cancellation_confirmed": False,
            "symbol": code,
            "profile": cfg.profile,
            "trd_env": cfg.trd_env_name,
            "acc_id": acc_id,
        }
    except FutuProfileMismatchError as exc:
        return _order_error(cfg, str(exc))
    except Exception as exc:  # noqa: BLE001 - cancel path must fail closed
        return _order_error(cfg, str(exc))
    finally:
        _close(trade_ctx)


def _unlock_if_live(cfg: FutuConfig, trade_ctx: Any, futu: ModuleType) -> str | None:
    """Unlock the trade context for live profiles; paper (SIMULATE) is a no-op.

    Live trading requires the MD5 of the Futu trade password, read from the
    :data:`LIVE_TRADE_PWD_ENV` environment variable. Paper accounts must never be
    unlocked.

    Args:
        cfg: Effective connector config.
        trade_ctx: An open ``OpenSecTradeContext``.
        futu: The imported ``futu`` module.

    Returns:
        ``None`` on success (or when no unlock is needed); an error message
        string when the live unlock cannot be completed.
    """
    if cfg.environment != "live":
        return None
    from src.config.accessor import get_env_config

    pwd_md5 = get_env_config().api.futu_trade_pwd_md5.strip()
    if not pwd_md5:
        return f"live order requires {LIVE_TRADE_PWD_ENV}"
    ret, data = trade_ctx.unlock_trade(password_md5=pwd_md5, is_unlock=True)
    if ret != getattr(futu, "RET_OK", 0):
        return f"Futu unlock_trade failed: {data}"
    return None


def _order_error(cfg: FutuConfig, message: str) -> dict[str, Any]:
    """Build a fail-closed order error envelope tagged with the profile."""
    return {"status": "error", "error": message, "profile": cfg.profile}


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _require_futu() -> ModuleType:
    try:
        import futu  # type: ignore
    except ModuleNotFoundError as exc:
        raise FutuDependencyError("futu-api is not installed; run `pip install futu-api`.") from exc
    return futu


def tcp_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return whether a TCP socket accepts connections."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _assert_gateway(cfg: FutuConfig) -> None:
    """Fail with a clean error when the local OpenD gateway is unreachable."""
    if not tcp_port_open(cfg.host, cfg.port):
        raise FutuConfigError(
            f"No Futu OpenD gateway is listening at {cfg.host}:{cfg.port}. "
            "Start OpenD, log in, and confirm the API port."
        )


def _trade_ctx(cfg: FutuConfig):
    """Open an ``OpenSecTradeContext`` against the local OpenD gateway."""
    _assert_gateway(cfg)
    futu = _require_futu()
    if not (futu.TrdMarket.if_has_key(cfg.filter_trdmarket) and futu.SecurityFirm.if_has_key(cfg.security_firm)):
        raise FutuConfigError("Unknown OpenD market or security firm. Check futu.json and the SDK version.")
    return futu.OpenSecTradeContext(
        filter_trdmarket=cfg.filter_trdmarket,
        host=cfg.host,
        port=cfg.port,
        security_firm=cfg.security_firm,
    )


def _quote_ctx(cfg: FutuConfig):
    """Open an ``OpenQuoteContext`` against the local OpenD gateway."""
    _assert_gateway(cfg)
    futu = _require_futu()
    return futu.OpenQuoteContext(host=cfg.host, port=cfg.port)


def _trd_env_enum(cfg: FutuConfig):
    """Return the ``TrdEnv`` enum value for this profile's environment."""
    futu = _require_futu()
    if not hasattr(futu.TrdEnv, cfg.trd_env_name):
        raise FutuConfigError("Requested trade environment unavailable. Check the OpenD SDK version.")
    return getattr(futu.TrdEnv, cfg.trd_env_name)


def _account_number(value, *, allow_auto=False):
    text = str(value).strip()
    if allow_auto and text in ("0", ""):
        return 0
    if not re.fullmatch(r"[1-9][0-9]{0,19}", text) or int(text) >= 2**64:
        raise FutuConfigError("Invalid OpenD account ID. Select an account from the gateway list.")
    return int(text)


def _query_failure(operation, result):
    """Preserve actionable statuses without forwarding account details or raw SDK data."""
    code = result[0] if type(result[0]) is int else "unknown"
    message = result[1].strip().lower() if isinstance(result[1], str) else ""
    if message == "system busy":
        return f"OpenD {operation} failed ({code}): system busy. Retry later."
    if message == "permission denied":
        return f"OpenD {operation} failed ({code}): permission denied. Check account access."
    return f"OpenD {operation} failed ({code}). Check account access and refresh."


def _table_rows(result):
    """Keep an explicit empty table distinct from errors and unreadable books."""
    if not isinstance(result, tuple) or len(result) < 2 or result[0] != _require_futu().RET_OK:
        return None
    data = result[1]
    if hasattr(data, "columns"):
        data = _records(data)
    if not isinstance(data, list) or not all(isinstance(row, Mapping) for row in data):
        return None
    return data


def _finite(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_position(row, acc_id):
    if not row.get("code") or not _finite(row.get("qty")):
        return False
    if row.get("acc_id") not in (None, _NO_DATA) and str(row["acc_id"]) != str(acc_id):
        return False
    side = row.get("position_side")
    return side in ("LONG", "SHORT") and (side == "SHORT" or float(row["qty"]) >= 0)


def _accounts(cfg, trade_ctx):
    rows = _table_rows(trade_ctx.get_acc_list())
    if rows is None:
        raise FutuProfileMismatchError("Could not read the OpenD account list. Check the gateway.")
    accounts = {}
    for row in rows:
        if _trd_env_of(row) != cfg.trd_env_name:
            continue
        number = _account_number(_first(row, ("acc_id", "accId")))
        if number in accounts:
            raise FutuProfileMismatchError("Duplicate account ID in OpenD. Check the selected market.")
        accounts[number] = row
    return accounts


def account_choices(config: FutuConfig) -> list[dict[str, Any]]:
    """List accounts from the configured OpenD market and environment.

    Args:
        config: Effective connection settings.

    Returns:
        Read-only picker choices with lossless string references and masked labels.

    Raises:
        FutuProfileMismatchError: The account list cannot be resolved.
    """
    ctx = _trade_ctx(config)
    try:
        return [
            {"account_ref": str(number), "label": f"{config.trd_env_name} · {row.get('acc_type', '')} · …{str(number)[-4:]}",
             "deactivated": row.get("acc_status") == "DISABLED", "is_default": False, "agentic_allowed": False}
            for number, row in _accounts(config, ctx).items()
        ]
    finally:
        _close(ctx)


def _resolve_acc_id(cfg: FutuConfig, trade_ctx: Any) -> int:
    """Resolve a positive account ID without relying on OpenD row order."""
    accounts = _accounts(cfg, trade_ctx)
    if cfg.acc_id:
        number = _account_number(cfg.acc_id)
        if number not in accounts or accounts[number].get("acc_status") == "DISABLED":
            raise FutuProfileMismatchError("Selected account is unavailable for this OpenD environment.")
        return number
    usable = [number for number, row in accounts.items() if row.get("acc_status") != "DISABLED"]
    if len(usable) != 1:
        raise FutuProfileMismatchError(
            f"Expected one available {cfg.trd_env_name} account. Select an account in Connections "
            "for read-only access or set acc_id in futu.json for this profile."
        )
    return usable[0]


def _close(ctx: Any) -> None:
    """Close an OpenD context, swallowing teardown errors."""
    try:
        ctx.close()
    except Exception:  # noqa: BLE001 - teardown must not mask the primary result
        pass


def _public_config(cfg: FutuConfig) -> dict[str, Any]:
    """Config snapshot with no secret material (local endpoint only)."""
    return asdict(cfg)


# ---------------------------------------------------------------------------
# Defensive (ret_code, data) handling + DataFrame field extraction
# ---------------------------------------------------------------------------


def _unwrap(result: Any) -> Any:
    """Return the data payload from a Futu ``(ret_code, data[, page_key])`` tuple.

    Futu read calls return ``(ret_code, data)``; ``request_history_kline``
    returns a 3-tuple ``(ret, df, page_key)``. An explicit empty table is valid.
    A rejected query is never evidence of an empty book.

    Args:
        result: The raw value returned by an SDK read call.

    Returns:
        The data payload (typically a pandas DataFrame).

    Raises:
        RuntimeError: The query failed or no structured reply was returned.
    """
    if (not isinstance(result, tuple) or len(result) < 2 or result[0] != _require_futu().RET_OK
            or not (isinstance(result[1], (dict, list)) or hasattr(result[1], "columns"))):
        raise RuntimeError("OpenD read failed. Check the account, market and data permissions.")
    return result[1]


def _records(data: Any) -> list[dict[str, Any]]:
    """Normalize a Futu data payload to a list of row dicts.

    Handles a pandas DataFrame (via ``to_dict('records')``), an existing list of
    dicts, a single mapping, or ``None``.

    Args:
        data: The payload returned by :func:`_unwrap`.

    Returns:
        A list of plain row dicts (possibly empty).
    """
    if data is None:
        return []
    to_dict = getattr(data, "to_dict", None)
    if callable(to_dict) and hasattr(data, "columns"):
        try:
            return [
                {k: None if isinstance(v, float) and not math.isfinite(v) else v for k, v in row.items()}
                for row in to_dict("records")
            ]
        except Exception as exc:
            raise RuntimeError("Unreadable OpenD table. Check the SDK version.") from exc
    if isinstance(data, Mapping):
        return [dict(data)]
    if isinstance(data, (list, tuple)):
        return [dict(item) if isinstance(item, Mapping) else {"value": item} for item in data]
    return []


def _row_get(row: Mapping[str, Any], name: str, default: Any = None) -> Any:
    if not isinstance(row, Mapping):
        return default
    return row.get(name, default)


def _first(row: Mapping[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        value = _row_get(row, name, None)
        if value is not None:
            return value
    return default


def _trd_env_of(row: Mapping[str, Any]) -> str:
    return str(_first(row, ("trd_env", "trdEnv"), "")).upper()


# OpenD uses country prefixes for cash and currency prefixes for assets.
_CASH_CURRENCIES = {
    "hk": "HKD", "us": "USD", "cn": "CNH", "jp": "JPY",
    "sg": "SGD", "au": "AUD", "ca": "CAD", "my": "MYR",
}


def _cash_infos(row):
    amounts = []
    for prefix, code in _CASH_CURRENCIES.items():
        cash = row.get(f"{prefix}_cash")
        withdraw = row.get(f"{prefix}_avl_withdrawal_cash")
        if _finite(cash) or _finite(withdraw):
            amounts.append({
                "currency": code,
                "balance": cash if _finite(cash) else None,
                "withdraw_cash": withdraw if _finite(withdraw) else None,
            })
    return amounts


def _account_to_dict(
    row: Mapping[str, Any], requested_currency: str | None = None
) -> dict[str, Any]:
    """Normalize one ``accinfo_query`` row.

    A multi-currency account reports ``"N/A"`` as its currency while its
    amounts are denominated in the currency the query requested, so that
    requested currency labels the row. A currency the broker does report is
    kept as is. With neither, the row keeps Futu's ``"N/A"`` rather than an
    empty value: portfolio valuation rejects ``"N/A"``, but reads an empty
    currency as USD.

    Args:
        row: One row from ``accinfo_query``.
        requested_currency: The ``currency`` argument the query was made
            with, or ``None`` if unknown.

    Returns:
        The normalized account mapping.
    """
    currency = str(_first(row, ("currency",), "") or "").upper()
    if currency in ("", _NO_DATA):
        currency = (requested_currency or _NO_DATA).upper()
    return {
        "power": _first(row, ("power",)),
        "total_assets": _first(row, ("total_assets",)),
        "cash_infos": _cash_infos(row),
        "cash": _first(row, ("cash",)),
        "market_val": _first(row, ("market_val",)),
        "available_funds": _first(row, ("available_funds",)),
        "securities_assets": _first(row, ("securities_assets",)),
        "currency": currency,
    }


def _reported(row: Mapping[str, Any], name: str) -> Any:
    """Return a position field, or ``None`` where Futu did not report it.

    Futu fills an unreported field with the string ``"N/A"``. Downstream that
    string reads as present, and a numeric reader turns it into zero, so an
    unreported P&L would show as a flat position.

    Args:
        row: One row from ``position_list_query``.
        name: The field to read.

    Returns:
        The reported value, or ``None``.
    """
    value = _first(row, (name,))
    return None if value == _NO_DATA else value


def _position_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one ``position_list_query`` row.

    Futu reports a position on two cost bases. ``cost_price`` is the diluted
    cost, with realized gains subtracted, so after round-trip trading it can
    turn negative and ``pl_ratio`` on that basis stops describing the
    position. ``average_cost`` and ``pl_ratio_avg_cost`` are the same position
    on its average purchase cost. ``pl_val`` adds realized and unrealized
    P&L, so ``unrealized_pl`` and ``realized_pl`` ship alongside it to keep a
    realized gain from hiding an unrealized loss.

    Args:
        row: One row from ``position_list_query``.

    Returns:
        The normalized position mapping.
    """
    qty = _first(row, ("qty",))
    if row.get("position_side") == "SHORT" and _finite(qty):
        qty = -abs(float(qty))
    return {
        "code": _first(row, ("code",)),
        "qty": qty,
        "can_sell_qty": _first(row, ("can_sell_qty",)),
        "cost_price": _first(row, ("cost_price",)),
        "average_cost": _reported(row, "average_cost"),
        "market_val": _first(row, ("market_val",)),
        "pl_ratio": _first(row, ("pl_ratio",)),
        "pl_ratio_avg_cost": _reported(row, "pl_ratio_avg_cost"),
        "pl_val": _first(row, ("pl_val",)),
        "unrealized_pl": _reported(row, "unrealized_pl"),
        "realized_pl": _reported(row, "realized_pl"),
        "position_side": str(_first(row, ("position_side",), "")),
        "market": str(_first(row, ("position_market",), "") or "").upper(),
        "currency": str(_first(row, ("currency",), "") or "").upper(),
    }


def _pending_commitments(cfg: FutuConfig, orders: list[dict]) -> None:
    """OpenD quantities can represent contracts. Verify each stock separately."""
    candidates = []
    for order in orders:
        order["reserved_usd"] = None
        if (order["currency"] == "USD" and order["order_market"] == "US"
                and not order["has_legs"] and not order["cash_order"]
                and isinstance(order["code"], str) and order["code"].startswith("US.")
                and order["trd_side"] in ("BUY", "SELL") and order["order_type"] == "NORMAL"
                and order["order_status"] in ("SUBMITTED", "FILLED_PART")):
            candidates.append(order)
    if not candidates:
        return
    codes = sorted({order["code"] for order in candidates})
    ctx = None
    try:
        ctx = _quote_ctx(cfg)
        info = _table_rows(ctx.get_stock_basicinfo("US", code_list=codes))
        if not info or sorted(row["code"] for row in info) != codes:
            return
        stocks = {row["code"] for row in info if row.get("stock_type") == "STOCK"}
    except Exception:
        # Keep the order visible for cancellation. Missing metadata blocks new risk.
        return
    finally:
        if ctx is not None:
            _close(ctx)
    for order in candidates:
        if order["code"] in stocks:
            order.update(limit_commitment(
                order["trd_side"], order["qty"], order["dealt_qty"], order["price"],
                partial=order["order_status"] == "FILLED_PART",
            ))


def _order_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "order_id": _first(row, ("order_id",)),
        "code": _first(row, ("code",)),
        "currency": row.get("currency"),
        "order_market": row.get("order_market"),
        "has_legs": bool(row.get("combo_legs")),
        "cash_order": row.get("amount") not in (None, "N/A", 0),
        "stock_name": _first(row, ("stock_name",)),
        "trd_side": str(_first(row, ("trd_side",), "")),
        "order_type": str(_first(row, ("order_type",), "")),
        "order_status": str(_first(row, ("order_status",), "")),
        "qty": _first(row, ("qty",)),
        "price": _first(row, ("price",)),
        "dealt_qty": _first(row, ("dealt_qty",)),
        "dealt_avg_price": _first(row, ("dealt_avg_price",)),
        "create_time": str(_first(row, ("create_time",), "")),
    }


def _deal_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "deal_id": _first(row, ("deal_id",)),
        "order_id": _first(row, ("order_id",)),
        "code": _first(row, ("code",)),
        "qty": _first(row, ("qty",)),
        "price": _first(row, ("price",)),
        "trd_side": str(_first(row, ("trd_side",), "")),
        "create_time": str(_first(row, ("create_time",), "")),
    }


def _quote_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "code": _first(row, ("code",)),
        "last": _first(row, ("last_price",)),
        "open": _first(row, ("open_price",)),
        "high": _first(row, ("high_price",)),
        "low": _first(row, ("low_price",)),
        "prev_close": _first(row, ("prev_close_price",)),
        "volume": _first(row, ("volume",)),
        "ask": _first(row, ("ask_price",)),
        "bid": _first(row, ("bid_price",)),
        "time": str(_first(row, ("update_time",), "")),
    }


def _bar_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "code": _first(row, ("code",)),
        "time": str(_first(row, ("time_key",), "")),
        "open": _first(row, ("open",)),
        "close": _first(row, ("close",)),
        "high": _first(row, ("high",)),
        "low": _first(row, ("low",)),
        "volume": _first(row, ("volume",)),
        "turnover": _first(row, ("turnover",)),
    }
