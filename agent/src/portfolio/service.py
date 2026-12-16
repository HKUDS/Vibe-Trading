"""Deterministic, read-only aggregation across configured trading profiles."""

from __future__ import annotations

from src.data_gateway.reads import managed_reader

import csv
import hashlib
import json
import io
import logging
import re
import socket
import subprocess
import sys
import urllib.request
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from src.portfolio.changes import checked_display_rate, checked_lot, explain_changes, reporting_rate, unavailable_currencies
from src.portfolio.imports import aware_time
from src.portfolio.config import (
    PortfolioSettingsStore,
    PortfolioSource,
    source_catalog,
)
from src.portfolio.compatibility import (
    valuation_scope,
    PORTFOLIO_VALUATION_VERSION,
    PortfolioContractError,
    adapt_and_validate_payloads,
    current_read_contract,
    ensure_supported_currencies,
    partial_valuation_basis,
    profile_compatibility,
)
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES, REFERENCE_SOURCE, FxQuote, Rates, build_rates, from_usd, reference_current
from src.portfolio.normalization import (
    account_balance_details,
    listing_symbol,
    unresolved_ticker,
    account_cash_usd,
    reported_cash,
    account_total_usd,
    auth_metadata,
    normalize_position,
    value_position,
)
from src.portfolio.store import PortfolioStore, _login_key, requires_login_evidence, weight_fingerprint
from src.research_lab.provenance import evidence_json
from src.tools.redaction import redact_text
from src.trading.connections import TradingConnection, requires_account_selection
from src.trading.profiles import profile_by_id
from src.trading.types import AccountIdentityConflict, TradingProfile

# ``portfolio_risk_xray`` caps a basket at 50 symbols, and its loaders route on
# the market suffix: ``AAPL`` alone is read as an A-share code, ``AAPL.US`` is
# not (see ``src.market_data._SOURCE_PATTERNS``).
_RISK_XRAY_MAX_SYMBOLS = 50
_NON_EQUITY_ASSET_TYPES = frozenset({"crypto", "stablecoin", "cash", "fund", "contract"})

_AUTH_REQUIRED_MARKERS = (
    "not_authorized",
    "not authorized",
    "authorization required",
    "oauth authorization required",
    "invalid_grant",
    "token expired",
    "oauth token missing",
    "connector authorize",
)

_REDACT_URL_QUERY = re.compile(r"(?i)(https?://[^\s?#]+)\?[^\s#]+")
_REDACT_SECRET_PARAMETER = re.compile(
    r"""(?i)(["']?\b(?:signature|api[_-]?key|secret)["']?\s*[:=]\s*)"""
    r"""(?:\[redacted\]|"[^"]*"|'[^']*'|[^&\s,}\]]+)"""
)


class IbkrAccountOverlap(RuntimeError):
    """The MCP authorization cannot be reconciled with a selected TWS account."""

    message = ("IBKR MCP hides the account ID, so its balance could duplicate a TWS account. "
               "Choose either TWS or MCP in Manage accounts, then refresh.")


def _summary_login(profile, account):
    """Read the account identifier before a later positions or valuation failure."""
    broker = profile.connector
    if str(account.get("status") or "ok").lower() not in {"ok", "success"}:
        raise RuntimeError(str(account.get("error") or f"{broker} account read failed"))
    if broker == "futu":
        from src.trading.connectors.futu.sdk import _account_number

        return str(_account_number(account.get("acc_id")))
    if broker == "etoro":
        detail = account.get("account") or {}
        cid = (detail.get("aggregated_portfolio") or {}).get("cid")
        if type(cid) is not int or cid <= 0:
            raise RuntimeError("Missing eToro account identity. Check the account and refresh.")
        book = (detail.get("portfolio") or {}).get("clientPortfolio") or {}
        _check_etoro_accounts(str(cid), book.get("positions"))
        return str(cid)
    if broker in {"binance", "mt5", "okx", "toss", "upbit", "kis"}:
        return account.get("account_scope")
    if broker == "tiger" or profile.transport == "local_tws":
        return account.get("account")
    if broker in {"alpaca", "trading212"}:
        detail = account.get("account")
        return detail.get("account_number") if isinstance(detail, dict) else None
    return None


def _check_etoro_accounts(login, positions, *, normalized=False):
    """Separate positive CID conflicts from ordinary valuation failures."""
    if not isinstance(positions, list):
        return
    for item in positions:
        if normalized and isinstance(item, dict):
            item = item.get("raw")
        cid = item.get("CID") if isinstance(item, dict) else None
        if type(cid) is int and cid > 0 and str(cid) != login:
            raise AccountIdentityConflict("eToro account changed between reads. Check the connection and refresh.")


class DuplicateBrokerAccount(RuntimeError):
    """The same broker account already contributed to this refresh."""

    def __init__(self):
        super().__init__("Duplicate broker account. Select distinct accounts for these connections.")


def _portfolio_error_details(
    error: BaseException | str,
    *,
    broker: str | None = None,
    default_code: str = "ConnectorReadError",
) -> tuple[str, str]:
    """Return a user-safe connector error without signed request parameters."""
    message = str(error)
    if (
        str(broker or "").lower() == "binance"
        and re.search(r"\b451\b", message)
        and any(marker in message.lower() for marker in ("restricted location", "eligibility"))
    ):
        return (
            "binance_restricted_location",
            "Binance denied the read with HTTP 451 because the current network location is restricted. "
            "Confirm Binance is available for your region and that your account uses its supported API endpoint.",
        )

    message = redact_text(message)
    message = _REDACT_URL_QUERY.sub(r"\1?<redacted-query>", message)
    message = _REDACT_SECRET_PARAMETER.sub(r"\1<redacted>", message)
    return default_code, message[:300]


def _longbridge_overlap(accounts):
    """Flag possible overlap only when multiple grants contributed to totals."""
    if sum(row.get("broker") == "longbridge" and row.get("status") == "ok" for row in accounts) < 2:
        return None
    return {
        "code": "LongbridgePossibleOverlap",
        "message": ("Different Longbridge tokens can access the same account. "
                    "Use one connection per account to avoid counting assets twice."),
    }


def _sanitize_snapshot_errors(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Apply current warnings and redaction without rewriting stored snapshots."""
    fx = snapshot.get("fx")
    if isinstance(fx, dict) and fx.get("stale") is not False:
        fx["stale"] = True
    notice = _longbridge_overlap(snapshot.get("accounts", []))
    if notice and notice["message"] not in snapshot.get("warnings", []):
        snapshot["warnings"] = [notice["message"], *snapshot.get("warnings", [])]
        snapshot["warning_details"] = [notice, *snapshot.get("warning_details", [])]
    for account in snapshot.get("accounts", []):
        if account.get("status") != "error":
            continue
        # Older page errors could echo a raw cursor without a parameter name.
        if (account.get("broker") == "robinhood" and account.get("error_code") == "RobinhoodShapeError"
                and not current_read_contract(account)):
            account["error"] = "Robinhood returned an invalid reply. Retry a full refresh."
            continue
        error_code, error = _portfolio_error_details(
            account.get("error") or "",
            broker=account.get("broker"),
            default_code=str(account.get("error_code") or "ConnectorReadError"),
        )
        account["error_code"] = error_code
        account["error"] = error
    return snapshot


def _authorization_required(payload: dict[str, Any]) -> bool:
    """Return whether a connector failure explicitly asks for OAuth renewal."""
    status = str(payload.get("status") or "").strip().lower()
    if status in {"not_authorized", "unauthorized"}:
        return True
    message = " ".join(
        str(payload.get(key) or "")
        for key in ("error", "error_code", "error_type")
    ).lower()
    return any(marker in message for marker in _AUTH_REQUIRED_MARKERS)


def _decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        if value is None or value == "":
            return default
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def _number(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.00000001")))


def _display_view(snapshot: dict[str, Any], currency: str) -> dict[str, Any]:
    """Convert the read view only, leaving the captured observation unchanged."""
    if snapshot.get("display_currency") == currency:
        return snapshot
    try:
        rate = reporting_rate(snapshot, currency)
    except ValueError:
        return snapshot  # A missing or contradictory rate requires an explicit refresh.

    def convert(usd):
        return _number(_decimal(usd) * rate) if usd is not None else None

    return {
        **snapshot,
        "display_currency": currency,
        "totals": {**snapshot["totals"], "display": convert(snapshot["totals"]["usd"])},
        "accounts": [{**row, "total_display": convert(row.get("total_usd"))} for row in snapshot["accounts"]],
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_callback_port_available(port: int) -> None:
    """Fail cleanly before an embedded OAuth callback server tries to bind."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    except OSError as exc:
        raise RuntimeError(
            f"OAuth callback port {port} is already in use; close the old authorization flow and retry"
        ) from exc


def _contains_system_exit(error: BaseException) -> bool:
    """Return whether an exception or nested exception group contains SystemExit."""
    if isinstance(error, SystemExit):
        return True
    nested = getattr(error, "exceptions", ())
    return any(_contains_system_exit(item) for item in nested if isinstance(item, BaseException))


def _unfinished_read(payload: dict[str, Any]) -> bool:
    """Reject explicit failures or outstanding pages even on a successful transport."""
    return (
        str(payload.get("status", "ok")).lower() not in {"ok", "success"}
        or payload.get("complete", True) is not True
        or payload.get("success", True) is not True
        or any(payload.get(key) for key in (
            "error", "errors", "error_code", "partial", "truncated",
            "has_more", "hasMore", "next_cursor", "nextCursor", "next",
            "next_page_token", "nextPageToken",
        ))
    )


def _quote_price(payload: dict[str, Any]) -> Decimal | None:
    quote = payload.get("quote") or {}
    if payload.get("mapping_error"):
        return None
    if _unfinished_read(payload) or not isinstance(quote, dict) or _unfinished_read(quote):
        raise RuntimeError("Incomplete quote. Check market data permissions and refresh.")
    for key in ("last", "close"):
        price = _decimal(quote.get(key))
        if price > 0:
            return price
    bid, ask = _decimal(quote.get("bid")), _decimal(quote.get("ask"))
    if bid > 0 and ask > 0:
        return (bid + ask) / 2
    return bid if bid > 0 else ask if ask > 0 else None


def _longbridge_prices(batch: Any) -> dict[str, float]:
    """Accept only one usable response per stock, independent of the fund and cash books."""
    if (not isinstance(batch, dict) or _unfinished_read(batch) or not isinstance(batch.get("quotes"), list)):
        return {}
    seen = set()
    prices = {}
    for row in batch["quotes"]:
        if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
            continue
        symbol = row["symbol"].strip().upper()
        if symbol in seen:
            prices.pop(symbol, None)
            continue
        seen.add(symbol)
        if not symbol or _unfinished_read(row):
            continue
        try:
            price = _number(_decimal(row.get("last")))
        except InvalidOperation:
            continue
        if price > 0:
            prices[symbol] = price
    return prices


def _digest(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _oauth_route(profile):
    """Bind to the server, client and token slots without reading rotating OAuth tokens."""
    from pathlib import Path

    from src.config.loader import load_agent_config
    from src.live.registry import _OAUTH_TOKEN_COLLECTION
    from src.trading.verification import _slot_generation

    name = profile.config.get("server") or profile.connector
    server = (load_agent_config().mcp_servers or {}).get(name)
    auth = getattr(server, "auth", None)
    if not auth or not auth.cache_dir:
        return ["oauth", name, None]
    directory = Path(auth.cache_dir).expanduser().absolute() / _OAUTH_TOKEN_COLLECTION
    try:
        info = directory.stat()
        # Explicitly selected accounts survive refresh of the same OAuth
        # slot. An unscoped read may silently switch the broker's default
        # account, so invalidate it on replacement or an in-place update.
        slots = []
        for path in sorted(directory.glob("*.json")):
            if not path.is_file():
                continue
            stamp = _slot_generation(profile, path.stat())
            slots.append([path.name, *stamp] if stamp else path.name)
        cache = [info.st_dev, info.st_ino, slots] if slots else None
    except FileNotFoundError:
        cache = None
    return ["oauth", name, str(server.url), getattr(auth, "client_id", None),
            getattr(auth, "client_metadata_url", None), str(directory), cache]


def _local_route(connection, profile):
    """Return a private route fingerprint and last file change time, without opening the vault."""
    import inspect

    from src.trading.service import _sdk_module

    route = []
    if profile.transport == "remote_mcp":
        return _oauth_route(profile), None
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import config_path
    elif profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        if profile.connector == "alpaca":
            from src.trading import tap_forward

            proxy, key = tap_forward._resolve_config()
            if proxy and key:
                # TAP supersedes even the connection vault. Only a digest
                # reaches the scope table, never the proxy or credential.
                return ["tap", _digest([proxy, key, module._tap_cred_headers()])], None
            route.append("direct")
        if connection.vault_bound:
            return route, None
        if profile.connector == "longbridge":
            from src.trading.connectors.longbridge.credentials import _environment_values

            route.append(_digest(_environment_values()))
        elif profile.connector == "etoro":
            from src.trading.connectors.etoro.client import _environment_values

            route.append(_digest(_environment_values()))
        # Some SDKs re-export the builder from a separate client module.
        owner = inspect.getmodule(module.build_config)
        config_path = getattr(module, "config_path", None) or getattr(owner, "config_path", None)
        if config_path is None:
            return route, None
    else:
        return route, None

    # Include absence explicitly. An old digest without provenance cannot
    # prove that a now-deleted settings file was absent at observation time.
    path = config_path().absolute()
    route.append(str(path))
    try:
        info = path.stat()
    except FileNotFoundError:
        return route, None
    route.extend([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns])
    return route, max(info.st_ctime_ns, info.st_mtime_ns)


class PortfolioService:
    """Aggregate every enabled read-only source into one immutable snapshot.

    The service reads; it never places or cancels an order. A source that
    cannot be read contributes nothing at all — see :meth:`refresh`.
    """

    def __init__(
        self,
        store: PortfolioStore | None = None,
        *,
        settings_store: PortfolioSettingsStore | None = None,
        get_account: Callable[..., dict[str, Any]] | None = None,
        get_positions: Callable[..., dict[str, Any]] | None = None,
        get_quote: Callable[..., dict[str, Any]] | None = None,
        get_longbridge_quotes: Callable[..., dict[str, Any]] | None = None,
        fx_fetcher: Callable[[], FxQuote | tuple[Decimal, Decimal, str]] | None = None,
        progress_callback: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        """Wire the service to its stores and connector read functions.

        Args:
            store: Snapshot/FX database. Defaults to the runtime-root store.
            settings_store: Editable portfolio settings. Defaults to the
                runtime-root store.
            get_account: Account reader. Defaults to
                ``src.trading.service.get_account``.
            get_positions: Positions reader. Defaults to
                ``src.trading.service.get_positions``.
            get_quote: Single-symbol quote reader. Defaults to
                ``src.trading.service.get_quote``.
            get_longbridge_quotes: Optional batch quote reader used only for
                Longbridge positions the connector reports without a price.
            fx_fetcher: Returns a dated FxQuote (or the legacy CNY/HKD tuple
                for injected readers). Defaults to the reference-rate HTTPS fetch.
            progress_callback: Called as ``(source_id, status, error)`` while a
                refresh walks its sources.
        """
        self._use_connection_scoped_reads = get_account is None and get_positions is None
        self._use_connection_scoped_quotes = get_quote is None
        self._read_origin = "injected" if any(
            reader is not None for reader in (get_account, get_positions, get_quote, get_longbridge_quotes, fx_fetcher)
        ) else "connector"
        self._use_longbridge_worker = self._use_connection_scoped_reads
        if get_account is None or get_positions is None or get_quote is None:
            from src.trading import service as trading

            get_account = get_account or trading.get_account
            get_positions = get_positions or trading.get_positions
            get_quote = get_quote or trading.get_quote
        self.store = store or PortfolioStore()
        self._get_account = get_account
        self._get_positions = get_positions
        self._get_quote = get_quote
        self._get_longbridge_quotes = get_longbridge_quotes
        self._fx_fetcher = fx_fetcher or self._fetch_fx
        self._progress_callback = progress_callback
        self.settings_store = settings_store or PortfolioSettingsStore()

    def settings(self) -> dict[str, Any]:
        """Return credential-free editable settings.

        Returns:
            The persisted display currency and source selection.
        """
        return self.settings_store.load().to_dict()

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist editable settings.

        Args:
            payload: Untrusted settings from the Web UI or API.

        Returns:
            The validated settings that were written.

        Raises:
            ValueError: If the payload fails validation; nothing is written.
        """
        return self.settings_store.save(payload).to_dict()

    def sources(self) -> list[dict[str, Any]]:
        """Return local read-only connections eligible for this portfolio.

        Returns:
            One catalog row per registered connection, flagged as selected or
            not, and free of secret values.
        """
        return source_catalog(
            self.settings_store.load(),
            self.settings_store.connection_store,
            self.settings_store.import_store,
        )

    def _connection_profile(self, source: PortfolioSource):
        """Resolve one configured source to its connection and profile.

        Args:
            source: The configured portfolio source.

        Returns:
            A ``(connection, profile)`` pair.
        """
        if source.source_kind != "connection":
            raise ValueError("file imports have no broker connection")
        connection = self.settings_store.connection_store.get(source.connection_id)
        return connection, profile_by_id(connection.profile_id)

    def refresh(self) -> dict[str, Any]:
        """Read every enabled source once and persist an immutable snapshot.

        A source that fails contributes nothing: no positions, no combined
        holdings, and no value in the totals. Its account row carries the
        error and the timestamp of its last healthy read, and the snapshot is
        marked incomplete. A partial read is an error to be surfaced, never a
        quietly shorter portfolio.

        Returns:
            The snapshot envelope that was stored.

        Raises:
            RuntimeError: If another refresh is running, no source is enabled,
                settings change during the read or FX rates are unavailable.
        """
        with self.store.refresh_lock():
            return self._refresh()

    def _refresh(self) -> dict[str, Any]:
        settings = self.settings_store.load()
        sources = [source for source in settings.sources if source.enabled]
        if not sources:
            raise RuntimeError("Add and enable at least one read-only account on the Portfolio page before refreshing")
        connections = {s.id: self._connection_profile(s) for s in sources if s.source_kind == "connection"}
        if any(profile.paper_reads_unverified for _, profile in connections.values()):
            raise RuntimeError("Remove Paper connections that may read real balances before refreshing")
        if any(profile.margin_limits_only for _, profile in connections.values()):
            raise RuntimeError("Remove margin-only connections before refreshing Portfolio.")
        bindings = {key: connection.binding_key for key, (connection, _) in connections.items()}
        environments = {profile.environment for _, profile in connections.values()}
        if "paper" in environments and (len(environments) > 1 or any(s.source_kind != "connection" for s in sources)):
            raise RuntimeError("Select paper or live/imported accounts separately before refreshing")
        quote, fx_stale = self._rates()
        rates = quote.rates
        usd_cny, usd_hkd, fx_at = rates["CNY"], rates["HKD"], quote.fetched_at
        display_currency = settings.display_currency
        if display_currency not in rates:
            raise RuntimeError(f"FX rate for {display_currency} is unavailable; refresh when the reference feed recovers")
        refreshed_at = _now()
        results: dict[str, dict[str, Any]] = {}
        observed_accounts = set()
        observed_logins = {}
        # IBKR MCP takes no account argument, so every alias reads the same
        # server book. Robinhood can select distinct accounts on one grant.
        remote_books = set()
        # Resolve precedence before I/O. Display order and failed TWS reads
        # must never switch the portfolio to a different, unidentified book.
        ibkr_gateway = any(p.connector == "ibkr" and p.transport == "local_tws"
                           for _, p in connections.values())
        # The Longbridge Python SDK wraps a native runtime whose contexts are
        # not safe to create inside this refresh thread pool on macOS. Keep the
        # manual refresh deterministic and sequential; a failed broker remains
        # isolated and never prevents the other accounts from refreshing.
        for source in sources:
            if self._progress_callback is not None:
                self._progress_callback(source.id, "refreshing", None)
            observation = {}
            try:
                pinned = connections.get(source.id)
                book = None
                if pinned and pinned[1].transport == "remote_mcp":
                    if ibkr_gateway and pinned[1].connector == "ibkr":
                        raise IbkrAccountOverlap(IbkrAccountOverlap.message)
                    book = (pinned[1].id, pinned[0].account_ref)
                    if book in remote_books:
                        raise DuplicateBrokerAccount()
                result = self._collect_source(source, rates, pinned, bindings.get(source.id), observation)
                if book is not None:
                    remote_books.add(book)
                if result.get("observed_account"):
                    number = result.pop("observed_account")
                    identity = (result["broker"], number)
                    if identity in observed_accounts:
                        raise DuplicateBrokerAccount()
                    observed_accounts.add(identity)
                    observed_logins[source.id] = number
                    # Even a single-account gateway can switch logins between refreshes.
                    result["observed_account_key"] = _login_key(result["binding_key"], number)
                results[source.id] = result
                if self._progress_callback is not None:
                    self._progress_callback(source.id, "ok", None)
            except Exception as exc:  # read failures are isolated per connector
                failed_profile = None
                failure_broker = None
                try:
                    _, failed_profile = self._connection_profile(source)
                    failure_broker = failed_profile.connector
                    auth_required = failed_profile.transport == "remote_mcp" and _authorization_required(
                        {"error": str(exc)}
                    )
                except Exception:
                    auth_required = False
                error_code, error = _portfolio_error_details(
                    exc,
                    broker=failure_broker,
                    default_code=type(exc).__name__,
                )
                results[source.id] = {
                    **observation,
                    "status": "error",
                    "error_code": error_code,
                    "error": error,
                    "failure_kind": ("configuration" if isinstance(exc, (IbkrAccountOverlap, DuplicateBrokerAccount))
                                     else "authorization" if auth_required else "transient"),
                    "reconnect_required": auth_required,
                }
                if self._progress_callback is not None:
                    self._progress_callback(source.id, "error", error[:160])

        positions: list[dict[str, Any]] = []
        accounts: list[dict[str, Any]] = []
        for source in sources:
            result = results[source.id]
            if source.source_kind == "extraetf":
                profile = None
                profile_id = None
                broker = "extraetf"
            else:
                connection, profile = connections[source.id]
                profile_id = connection.profile_id
                broker = profile.connector
            if result["status"] != "ok":
                accounts.append(self._failed_account(source, profile_id, profile, result, refreshed_at))
                continue
            try:
                broker_positions = [
                    value_position(row, rates=rates) for row in result["positions"]
                ]
                priced_total = sum(
                    (_decimal(row.get("market_value_usd")) for row in broker_positions),
                    Decimal("0"),
                )
                account_total = account_total_usd(
                    broker,
                    result["account"],
                    rates,
                    priced_total,
                )
                if broker in {"binance", "toss"}:
                    account_total = priced_total
                margin = broker in {"mt5", "etoro"}
                cash_total = Decimal("0") if margin else min(
                    max(Decimal("0"), account_total),
                    account_cash_usd(broker, result["account"], rates),
                )
                if not source.include_cash:
                    account_total -= cash_total
                    cash_total = Decimal("0")
                unpriced_or_other = max(
                    Decimal("0"), account_total - priced_total - cash_total
                )
                priced_count = sum(
                    1 for row in broker_positions if row.get("priced")
                )
                balance_details = account_balance_details(broker, result["account"])
                cash_units = reported_cash(broker, result["account"]) if source.include_cash else None
            except Exception as exc:
                error_code, error = _portfolio_error_details(
                    exc,
                    broker=broker,
                    default_code=type(exc).__name__,
                )
                failure = {
                    "summary_login_key": result.get("observed_account_key"),
                    "status": "error",
                    "error_code": error_code,
                    "error": error,
                    "failure_kind": "transient",
                    "reconnect_required": False,
                }
                accounts.append(
                    self._failed_account(
                        source, profile_id, profile, failure, refreshed_at
                    )
                )
                if self._progress_callback is not None:
                    self._progress_callback(source.id, "error", error[:160])
                continue

            basis = partial_valuation_basis(broker, source.include_cash)
            accounts.append(
                {
                    "source_id": source.id,
                    "profile_id": profile_id,
                    "binding_key": result.get("binding_key"),
                    "observed_account_key": result.get("observed_account_key"),
                    "read_origin": "import" if profile is None else self._read_origin,
                    "label": source.label,
                    "broker": broker,
                    "source_kind": source.source_kind,
                    "environment": profile.environment if profile is not None else "import",
                    "include_cash": source.include_cash,
                    **({"valuation_basis": basis} if basis else {}),
                    "import_metadata": result.get("import_metadata"),
                    "status": "ok",
                    "last_success_at": refreshed_at,
                    "total_usd": _number(account_total),
                    "total_cny": _number(from_usd(account_total, "CNY", rates)),
                    "total_display": _number(
                        from_usd(account_total, display_currency, rates)
                    ),
                    "priced_value_usd": _number(priced_total),
                    "cash_usd": None if margin or broker == "toss" else _number(cash_total),
                    "reported_cash": cash_units,
                    "balance_details": balance_details,
                    "unpriced_or_other_usd": _number(unpriced_or_other),
                    "position_count": len(broker_positions),
                    "priced_position_count": priced_count,
                    "unpriced_position_count": len(broker_positions) - priced_count,
                    "auth": auth_metadata(profile) if profile is not None else None,
                    "portfolio_compatibility": profile_compatibility(profile) if profile is not None else None,
                }
            )
            positions.extend(broker_positions)

        total_usd = sum((_decimal(row.get("total_usd")) for row in accounts), Decimal("0"))
        # Binance derives its account total from priced positions. Other
        # connectors report an independent broker account total, so an
        # unpriced position there does not make the account total incomplete.
        complete = all(
            row["status"] == "ok"
            and not (
                row.get("broker") == "binance"
                and int(row.get("unpriced_position_count") or 0) > 0
            )
            for row in accounts
        )
        priced_usd = sum((_decimal(row.get("priced_value_usd")) for row in accounts), Decimal("0"))
        cash_usd = sum((_decimal(row.get("cash_usd")) for row in accounts), Decimal("0"))
        unpriced_usd = sum(
            (_decimal(row.get("unpriced_or_other_usd")) for row in accounts),
            Decimal("0"),
        )
        # The identified subtotal still contributes to coverage in a mixed book.
        cash_known = all(row.get("cash_usd") is not None for row in accounts)
        identified_usd = priced_usd + cash_usd
        notices = self._warnings(accounts, positions, fx_stale)
        payload = {
            "snapshot_id": uuid.uuid4().hex,
            "valuation_version": PORTFOLIO_VALUATION_VERSION,
            "created_at": refreshed_at,
            "complete": complete,
            "display_currency": display_currency,
            "totals": {
                "usd": _number(total_usd),
                "cny": _number(from_usd(total_usd, "CNY", rates)),
                "display": _number(from_usd(total_usd, display_currency, rates)),
            },
            "valuation": {
                "priced_usd": _number(priced_usd),
                "cash_usd": _number(cash_usd) if cash_known else None,
                "identified_cash_usd": _number(cash_usd),
                "unpriced_or_other_usd": _number(unpriced_usd),
                "identified_coverage": (_number(identified_usd / total_usd) if total_usd > 0 else 0.0),
            },
            "fx": {
                # Rates are valuation inputs. Only round the resulting monetary amounts.
                "usd_cny": float(usd_cny),
                "usd_hkd": float(usd_hkd),
                "rates": {
                    code: float(rate) for code, rate in sorted(rates.items())
                },
                "fetched_at": fx_at,
                "as_of": quote.as_of,
                "source": quote.source,
                "stale": fx_stale,
            },
            "accounts": accounts,
            "positions": sorted(
                positions,
                key=lambda row: _decimal(row.get("market_value_usd")),
                reverse=True,
            ),
            "combined_holdings": self._combine_holdings(positions),
            "warnings": [notice["message"] for notice in notices],
            "warning_details": notices,
        }
        # Reads can take minutes. Recheck the exact scope under the same
        # lock used for connection edits before committing or notifying.
        with self.settings_store.connection_store._locked():
            if self.settings_store.load() != settings or self._bindings(sources) != bindings:
                raise RuntimeError("Portfolio connections or settings changed. Refresh again.")
            self.store.save_snapshot(payload, observed_logins=observed_logins)
            if complete:
                try:
                    self._publish_weight_changes(payload)
                except Exception:
                    # A failed notification must not turn a committed read into a failed refresh.
                    logging.getLogger(__name__).warning("Portfolio research event delivery failed")
        return payload

    def _publish_weight_changes(self, end):
        """Send only subscribed equity changes to the local research inbox."""
        from src.config.paths import get_runtime_root
        from src.scheduling.inbox import ingest, portfolio_subscriptions

        if self.store.path != get_runtime_root() / "portfolio" / "portfolio.sqlite3":
            return
        symbols = portfolio_subscriptions()
        opposing = portfolio_subscriptions("portfolio_opposing")
        units = portfolio_subscriptions("portfolio_units")
        if not symbols and not opposing and not units:
            return
        for event, effects in self._weight_observations(end, symbols, opposing, units):
            ingest(event, internal=True, weight_effects=effects)

    def weight_observation_matches(self, event, effects) -> bool:
        """Reproduce a queued observation with the currently authorized sources.

        Args:
            event: Local weight signal from the inbox.
            effects: Opted-in contributions, or None when only the delta was shared.

        Returns:
            Whether the original scope, change and any supplied breakdown still match.
        """
        from src.scheduling.inbox import PORTFOLIO_PREFIXES

        parts = event.key.split(":")
        prefix = PORTFOLIO_PREFIXES.get(event.topic)
        if len(parts) != 4 or parts[0] != prefix or parts[2] != event.symbol:
            return False
        _, identifier, symbol, _ = parts
        end = self.snapshot_by_id(identifier)
        if not end:
            return False
        enabled = {s.id: s.include_cash for s in self.settings_store.load().sources if s.enabled}
        if enabled != {a["source_id"]: a["include_cash"] for a in end["accounts"]}:
            return False
        start = self.store.preceding(end)
        return bool(start and self._imports_current(start, end)
                    and self.snapshot_signal_matches(start, end, event, effects))

    @classmethod
    def snapshot_signal_matches(cls, start, end, event, effects):
        """Recompute an inbox signal without connecting to current accounts.

        Args:
            start: Opening snapshot.
            end: Closing snapshot.
            event: Local signal with the expected trigger and pair fingerprint.
            effects: Opted-in breakdown, or None for the observation alone.

        Returns:
            Whether the snapshots reproduce exactly the information shared.
        """
        symbol = event.symbol
        observations = cls._snapshot_observations(
            start, end, {symbol: effects is not None} if event.topic == "portfolio_weight_pp" else {},
            {symbol} if event.topic == "portfolio_opposing" else (),
            {symbol} if event.topic == "portfolio_units" else (),
        )
        return any(observed == event and breakdown == effects for observed, breakdown in observations)

    def _imports_current(self, *snapshots):
        """Recheck every imported component, including indirect weight denominators."""
        store = self.settings_store.import_store
        checked = {}
        for snapshot in snapshots:
            for row in snapshot["accounts"]:
                if row.get("source_kind") != "extraetf" or row["status"] != "ok":
                    continue
                key = row["source_id"]
                if key not in checked:
                    try:
                        checked[key] = store.metadata(store.get(key, require_fresh=True))
                    except (KeyError, TypeError, ValueError):
                        return False
                if checked[key] != row.get("import_metadata"):
                    return False
        return True

    def _weight_observations(self, end, symbols, opposing=(), units=()):
        start = self.store.preceding(end)
        if start and self._imports_current(start, end):
            yield from self._snapshot_observations(start, end, symbols, opposing, units)

    @classmethod
    def _snapshot_observations(cls, start, end, symbols, opposing, units):
        """Reproduce only the requested observations from a supplied frozen pair."""
        from src.portfolio.changes import weight_effects
        from src.scheduling.inbox import Event, _weight_symbol

        comparison = explain_changes(start, end)
        if comparison["status"] != "ok":
            return
        if any(a.get("read_origin") not in {"connector", "import"}
               for snapshot in (start, end) for a in snapshot["accounts"]):
            return
        # Pin both observations, even when a replacement would reproduce
        # the same net change. Keep the local event key within 96 characters.
        fingerprint = weight_fingerprint(start, end)

        from backtest.engines._market_hooks import code_currency

        excluded = set(comparison.get("classification_conflicts", ()))
        subscriptions = symbols.keys() | set(opposing) | set(units)
        quantities = {}
        held, unclassified = set(), set()

        def weights(snapshot, sign):
            total = Decimal(str(snapshot["totals"]["usd"]))
            if total <= 0:
                return None
            values = {}
            normalized = []
            for row in snapshot["positions"]:
                equity = row.get("asset_type") in {"stock", "etf"}
                symbol = cls._risk_xray_symbol(row) if equity else None
                if not symbol:
                    # A changed classification or ambiguous mark cannot establish an exit.
                    ticker = unresolved_ticker(row)
                    for watched in subscriptions:
                        code, _, venue = watched.rpartition(".")
                        if code == ticker or (
                            venue == "HK" and ticker.isdigit() and code.lstrip("0") == ticker.lstrip("0")
                        ):
                            if equity:
                                excluded.add(watched)
                            else:
                                unclassified.add((row["source_id"], watched))
                    continue
                try:
                    symbol = _weight_symbol(symbol)
                except ValueError:
                    continue
                if symbol in subscriptions:
                    if (row.get("price_currency") or row.get("currency")) != code_currency(symbol):
                        excluded.add(symbol)
                        continue
                    key = (row["source_id"], symbol)
                    held.add(key)
                    if symbol in units:
                        quantities[key] = quantities.get(key, Decimal(0)) + sign * Decimal(str(row["quantity"]))
                    values[symbol] = values.get(symbol, Decimal(0)) + Decimal(str(row["market_value_usd"]))
                    if symbols.get(symbol):
                        normalized.append({**row, "symbol": symbol})
            return {key: 100 * value / total for key, value in values.items()}, {**snapshot, "positions": normalized}

        old, new = weights(start, -1), weights(end, 1)
        if old is None or new is None:
            return
        old, opening = old
        new, closing = new
        observed = datetime.fromisoformat(end["created_at"])
        excluded.update(symbol for _, symbol in held & unclassified)
        opposed = {row["instrument"] for row in comparison["positions"] if row.get("opposing_change")}
        moved = {symbol for (_, symbol), delta in quantities.items() if delta}
        for symbol in sorted((old.keys() | new.keys()) - excluded):
            if symbol in moved:
                yield Event(
                    source="local", topic="portfolio_units", symbol=symbol,
                    key=f"units:{end['snapshot_id']}:{symbol}:{fingerprint}", value=1,
                    observed=observed.timestamp(), as_of=observed.date(),
                ), None
            if symbol in opposing and symbol in opposed:
                yield Event(
                    source="local", topic="portfolio_opposing", symbol=symbol,
                    key=f"opposing:{end['snapshot_id']}:{symbol}:{fingerprint}", value=1,
                    observed=observed.timestamp(), as_of=observed.date(),
                ), None
            change = new.get(symbol, 0) - old.get(symbol, 0)
            if change and symbol in symbols:
                event = Event(
                    source="local", topic="portfolio_weight_pp", symbol=symbol,
                    key=f"weight:{end['snapshot_id']}:{symbol}:{fingerprint}", value=float(change),
                    observed=observed.timestamp(), as_of=observed.date(),
                )
                yield event, weight_effects(
                    opening, closing, symbol, old.get(symbol, Decimal(0)), change
                ) if symbols[symbol] else None

    def _failed_account(
        self,
        source: PortfolioSource,
        profile_id: str | None,
        profile: TradingProfile | None,
        result: dict[str, Any],
        refreshed_at: str | None = None,
    ) -> dict[str, Any]:
        """Build the account row for a source that could not be read.

        The row is deliberately valueless: totals are ``None`` and no position
        is contributed, so a failed source can never be mistaken for an account
        that is genuinely worth less. ``last_success_at`` still reports when the
        source was last healthy, when such a snapshot exists.

        Args:
            source: The configured source that failed.
            profile_id: The connection's connector profile id.
            profile: The resolved connector profile.
            result: The captured failure carrying ``error`` and ``error_code``.
            refreshed_at: Capture time of this attempt, for checking the prior success.

        Returns:
            An account row with status ``error`` and no monetary value.
        """
        binding = self._connection_profile(source)[0].binding_key if profile is not None else None
        summary_key = result.get("summary_login_key")
        cached = self.store.latest_successful_source(source.id, summary_key=summary_key)
        if cached and refreshed_at:
            try:
                if aware_time(cached["created_at"]) > aware_time(refreshed_at):
                    cached = None
            except (ValueError, OverflowError):
                cached = None
        origin = "import" if profile is None else self._read_origin
        if cached and (
            result.get("error_code") == "AccountIdentityConflict"
            or cached["account"].get("binding_key") != binding
            or cached["account"].get("profile_id") != profile_id
            or cached["account"].get("read_origin") != origin
            or (requires_login_evidence(cached["account"]) and not cached["account"].get("observed_account_key"))
        ):
            cached = None
        return {
            "source_id": source.id,
            "profile_id": profile_id,
            "binding_key": binding,
            **({"summary_login_key": summary_key} if summary_key else {}),
            "read_origin": origin,
            "label": source.label,
            "broker": profile.connector if profile is not None else "extraetf",
            "source_kind": source.source_kind,
            "environment": profile.environment if profile is not None else "import",
            "include_cash": source.include_cash,
            "status": "error",
            "error": result.get("error"),
            "error_code": result.get("error_code"),
            "failure_kind": result.get("failure_kind", "transient"),
            "reconnect_required": bool(result.get("reconnect_required")),
            "last_success_at": cached["created_at"] if cached is not None else None,
            "total_usd": None,
            "total_cny": None,
            "total_display": None,
            "position_count": 0,
            "auth": auth_metadata(profile) if profile is not None else None,
            "portfolio_compatibility": profile_compatibility(profile) if profile is not None else None,
        }

    def latest(self) -> dict[str, Any] | None:
        """Return the newest snapshot, but only if it covers today's selection.

        Returns:
            The snapshot envelope, or ``None`` when no snapshot exists or the
            stored one was taken over a different set of enabled sources.
        """
        return self._latest_view(self.store.latest())

    def _latest_view(self, snapshot, *, accounts_only=False):
        if snapshot is None:
            return None
        if snapshot.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
            return None
        settings = self.settings_store.load()
        enabled_sources = [source for source in settings.sources if source.enabled]
        enabled = {source.id: source.include_cash for source in enabled_sources}
        observed = {
            account.get("source_id") or account.get("broker"): account.get("include_cash", True)
            for account in snapshot.get("accounts", [])
        }
        if any(requires_login_evidence(a) and a.get("status") == "ok" and not a.get("observed_account_key")
               for a in snapshot.get("accounts", [])):
            return None
        if not enabled or observed != enabled or not self._same_bindings(snapshot, enabled_sources):
            return None

        if not self._imports_current(snapshot):
            return None
        _sanitize_snapshot_errors(snapshot)
        if accounts_only:
            return snapshot
        compatibility_by_source = {}
        for source in enabled_sources:
            try:
                _, profile = self._connection_profile(source)
            except ValueError:
                continue
            compatibility_by_source[source.id] = profile_compatibility(profile)
        snapshot["accounts"] = [
            {
                **account,
                "portfolio_compatibility": account.get("portfolio_compatibility")
                or compatibility_by_source.get(str(account.get("source_id") or account.get("broker"))),
            }
            for account in snapshot.get("accounts", [])
        ]
        # Rebuild the derived view from captured rows without touching the archive.
        if "positions" in snapshot:
            snapshot["combined_holdings"] = self._combine_holdings(snapshot["positions"])
        return _display_view(snapshot, settings.display_currency)

    @staticmethod
    def _legacy_observation(record):
        # Native captures must always pass the embedded login and binding checks.
        rows = record.get("accounts", [])
        return bool(rows and not any(row.get("binding_key") for row in rows)
                    and any(row.get("source_kind", "connection") == "connection" for row in rows))

    def _verified_legacy(self, record, sources):
        return (self._legacy_observation(record)
                and self._matches_scope(record, self.store.report_scope(record["snapshot_id"]),
                                        self._report_bindings(sources)))

    def _report_bindings(self, sources, *, prior=None):
        bindings = {}
        for source in sources:
            if not source.enabled:
                continue
            if source.source_kind == "extraetf":
                identity = ["extraetf", self.settings_store.import_store.get(source.id)["imported_at"]]
            else:
                connection, profile = self._connection_profile(source)
                if connection.credentials_pending:
                    continue
                identity = [connection.profile_id, connection.created_at, connection.account_ref,
                            connection.endpoint, connection.credential_ref, connection.binding_revision]
                try:
                    route, _ = _local_route(connection, profile)
                except (OSError, ValueError, ImportError):
                    continue
                if prior is not None:
                    prior[source.id] = _digest(identity)
                if route:
                    identity.append(route)
            bindings[source.id] = _digest(identity)
            if prior is not None and source.source_kind == "extraetf":
                prior[source.id] = bindings[source.id]
        return bindings

    @staticmethod
    def _matches_scope(snapshot, stored, current):
        observed = {a.get("source_id") or a.get("broker") for a in snapshot.get("accounts", [])}
        return bool(observed and isinstance(stored, dict) and set(stored) == observed
                    and all(current.get(key) == stored[key] and key in current for key in observed)
                    and all(p.get("source_id") in observed for p in snapshot.get("positions", [])))

    def recovery_candidates(self):
        """List legacy observations for local confirmation without exposing holdings.

        Yields:
            Snapshot identifier and observation time.
        """
        prior = {}
        current = self._report_bindings(self.settings_store.load().sources, prior=prior)
        for record in self.store.report_candidates():
            if not self._legacy_observation(record):
                continue
            scope = self.store.report_scope(record["snapshot_id"])
            if record.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
                continue
            if scope is None or (self._matches_scope(record, scope, prior)
                                 and not self._matches_scope(record, scope, current)):
                yield record["snapshot_id"], record["created_at"]

    def recover_legacy(self, snapshot_id: str, confirm: Callable) -> bool:
        """Recover one legacy observation after the local owner verifies its sources.

        Args:
            snapshot_id: Exact legacy observation to recover.
            confirm: Interactive CLI callback receiving the time and source descriptions.

        Returns:
            False if the owner declined, True after storing a separate binding.

        Raises:
            ValueError: Missing, already bound, incompatible or changed sources.
        """
        snapshot = self.store.get(snapshot_id)
        if (not snapshot or snapshot.get("snapshot_id") != snapshot_id
                or snapshot.get("valuation_version") != PORTFOLIO_VALUATION_VERSION):
            raise ValueError("Select a legacy snapshot from the current valuation version.")
        if not self._legacy_observation(snapshot) or not self.store.matches_observed_accounts(snapshot):
            raise ValueError("This observation already has account bindings or lacks login evidence.")
        previous = self.store.report_scope(snapshot_id)
        sources = {source.id: source for source in self.settings_store.load().sources if source.enabled}
        accounts = snapshot.get("accounts") or []
        prior = {}
        bindings = self._report_bindings(sources.values(), prior=prior)
        # A previously recorded digest must match every original field. Only
        # the missing route proof may be added, never a different connection.
        if previous is not None and (not self._matches_scope(snapshot, previous, prior)
                                     or self._matches_scope(snapshot, previous, bindings)):
            raise ValueError("The snapshot is already verified or the original sources changed.")
        selected = {a["source_id"]: bindings[a["source_id"]] for a in accounts if a.get("source_id") in bindings}
        if len(selected) != len(accounts) or not self._matches_scope(snapshot, selected, bindings):
            raise ValueError("The original sources must all be enabled and available.")
        descriptions = []
        for account in accounts:
            source = sources[account["source_id"]]
            if source.source_kind != account.get("source_kind", "connection"):
                raise ValueError("The source type changed.")
            if source.source_kind == "extraetf":
                original = account.get("import_metadata") or {}
                imported = self.settings_store.import_store.get(source.id)
                if not original.get("sha256") or original["sha256"] != imported["sha256"]:
                    raise ValueError("The original import does not match.")
                profile = "extraetf"
            else:
                connection, resolved = self._connection_profile(source)
                profile = connection.profile_id
                route, changed_ns = _local_route(connection, resolved)
                if resolved.transport == "remote_mcp" and not route[-1]:
                    raise ValueError("Reconnect the original OAuth account before recovery.")
                observed = datetime.fromisoformat(snapshot["created_at"])
                if (account.get("profile_id") != profile or (previous is None and connection.binding_revision)
                        or datetime.fromisoformat(connection.created_at) > observed
                        or (changed_ns and changed_ns > observed.timestamp() * 1_000_000_000)):
                    raise ValueError("The original connection cannot be verified.")
            descriptions.append((source.id, profile, account.get("label", ""), source.label))
        if not confirm(snapshot["created_at"], descriptions):
            return False
        current = self._report_bindings(self.settings_store.load().sources)
        if (not self._matches_scope(snapshot, selected, current)
                or not self.store.matches_observed_accounts(snapshot)):
            raise ValueError("Portfolio sources changed during confirmation.")
        self.store.bind_legacy(snapshot, selected, previous=previous)
        return True

    def _active_connections(self, sources):
        return {s.id: self._connection_profile(s)[0] for s in sources
                if s.enabled and s.source_kind == "connection"}

    def _bindings(self, sources):
        return {key: conn.binding_key for key, conn in self._active_connections(sources).items()}

    def _same_bindings(self, snapshot, sources):
        connections = self._active_connections(sources)
        rows = snapshot.get("accounts", [])
        environments = {row.get("environment") for row in rows}
        if "paper" in environments and len(environments) > 1:
            return False
        for row in rows:
            source_id = row.get("source_id")
            connection = connections.get(source_id)
            if connection is None:
                if row.get("binding_key") or row.get("source_kind") != "extraetf":
                    return False
                continue
            if row.get("profile_id", connection.profile_id) != connection.profile_id:
                return False
            if connection.credentials_pending:
                return False
            if row.get("binding_key") != connection.binding_key:
                return self._verified_legacy(snapshot, sources)
        return True

    def snapshot_by_id(self, snapshot_id: str, *, before_id: str | None = None) -> dict[str, Any] | None:
        """Return one stored snapshot exactly as persisted, never recomputed.

        Args:
            snapshot_id: Exact persisted snapshot identifier.
            before_id: Optional exclusive upper bound in refresh order.

        Returns:
            The stored envelope, or ``None`` when the id is unknown, was valued
            under another contract version, or includes a source that is no
            longer enabled (a removed or revoked connector's data stays hidden).
        """
        return self._pinned_view(self.store.get(snapshot_id, before_id=before_id))

    def _pinned_view(self, snapshot):
        if snapshot is None or snapshot.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
            return None
        sources = self.settings_store.load().sources
        if not self._visible_snapshot(snapshot, sources) or not self.store.matches_observed_accounts(snapshot):
            return None
        return _sanitize_snapshot_errors(snapshot)

    def _visible_snapshot(self, snapshot, sources):
        enabled = {source.id for source in sources if source.enabled}
        observed = {str(a.get("source_id") or a.get("broker")) for a in snapshot.get("accounts", [])}
        return observed <= enabled and self._same_bindings(snapshot, sources)

    def report_history(self):
        """List authorized valuations separately from chartable totals.

        Yields:
            Snapshot ID, original timestamp, completeness and searchable symbols.
        """
        sources = self.settings_store.load().sources
        for snapshot in self.store.report_candidates():
            if (snapshot.get("valuation_version") == PORTFOLIO_VALUATION_VERSION
                    and self._visible_snapshot(snapshot, sources)):
                symbols = " ".join(str(p.get("symbol") or "") for p in snapshot.get("positions", []))
                yield snapshot["snapshot_id"], snapshot["created_at"], snapshot.get("complete") is True, symbols

    def reconnect_source(self, source_id: str) -> dict[str, Any]:
        """Run a source's interactive OAuth flow on explicit user request.

        This is the only interactive path in the portfolio feature; an ordinary
        refresh always reads non-interactively so it can never open a browser.

        Args:
            source_id: The configured source to re-authorize.

        Returns:
            The authorization result and the read tools the server exposes.

        Raises:
            RuntimeError: If the source is unknown, does not use OAuth, or its
                MCP server is not configured.
        """
        from src.config.accessor import get_env_config
        from src.tools.mcp import MCPServerAdapter

        source, profile, server = self.reconnect_target(source_id)
        authorize_timeout = float(get_env_config().agent_tuning.vibe_live_authorize_timeout_s or 300)
        if hasattr(server, "model_copy"):
            updates = {}
            if float(server.init_timeout or 0) < authorize_timeout:
                updates["init_timeout"] = authorize_timeout
            if float(server.tool_timeout or 0) < authorize_timeout:
                updates["tool_timeout"] = authorize_timeout
            if updates:
                server = server.model_copy(update=updates)
        callback_port = server.auth.callback_port if server.auth is not None else None
        if callback_port is not None:
            _ensure_callback_port_available(callback_port)
        try:
            tools = MCPServerAdapter(
                profile.connector,
                server,
                max_list_tools_attempts=1,
                interactive_oauth=True,
            ).discover_tools()
        except BaseException as exc:
            if not _contains_system_exit(exc):
                raise
            raise RuntimeError("OAuth callback startup failed; authorization stopped safely") from exc
        return {
            "status": "ok",
            "authorized": True,
            "source_id": source.id,
            "enabled_read_tools": [item.remote_name for item in tools],
        }

    def reconnect_target(self, source_id: str):
        """Validate and return the local-only configuration for an OAuth source."""
        from src.config.loader import load_agent_config

        source = next(
            (item for item in self.settings_store.load().sources if item.id == source_id),
            None,
        )
        if source is None:
            raise RuntimeError(f"unknown portfolio source: {source_id}")
        _, profile = self._connection_profile(source)
        if profile.transport != "remote_mcp":
            raise RuntimeError("this source does not use OAuth; no reconnect is needed")
        server = (load_agent_config().mcp_servers or {}).get(profile.connector)
        if server is None:
            raise RuntimeError(f"the {profile.connector} MCP connection is not configured")
        if server.auth is None:
            raise RuntimeError(f"the {profile.connector} MCP connection does not configure OAuth")
        return source, profile, server

    def history(self, limit: int = 180) -> list[dict[str, Any]]:
        """Return the value series built only from complete snapshots.

        Incomplete snapshots are excluded because a source that failed
        contributes nothing to the total; charting them beside complete ones
        would draw a drop in portfolio value that never happened.

        Args:
            limit: Maximum number of snapshots to return, oldest first.

        Returns:
            One row per complete snapshot. Cached or unconfirmed FX leaves
            a dated gap with null totals in every reporting currency.
        """
        sources = self.settings_store.load().sources
        connections = self._active_connections(sources)
        return self.store.history(
            limit,
            bindings={key: conn.binding_key for key, conn in connections.items()},
            allow_recovered=lambda record: self._verified_legacy(record, sources),
            profiles={key: conn.profile_id for key, conn in connections.items()},
            complete_only=True,
            valuation_version=PORTFOLIO_VALUATION_VERSION,
            sources={s.id: s.include_cash for s in sources if s.enabled},
        )

    def accounts(
        self, snapshot_id: str | None = None, *, anonymize: bool = False, paged_history: bool = False,
    ) -> dict[str, Any]:
        """Read separate broker, Paper and Shadow account valuations.

        Args:
            snapshot_id: Optional pinned broker observation. Paper uses its latest ledger close.
            anonymize: Omit account labels and identifiers for the agent.
            paged_history: Expose observations separately for pagination.

        Returns:
            Per-account measurements without a cross-environment total.

        Raises:
            ValueError: The explicitly pinned broker snapshot is unavailable.
        """
        from src.portfolio.accounts import account_overview

        captured = self.store.account_capture(snapshot_id)
        snapshot = self._latest_view(captured, accounts_only=True) if snapshot_id is None else self._pinned_view(captured)
        if snapshot_id is not None and snapshot is None:
            raise ValueError("portfolio snapshot unavailable")
        overview = account_overview(snapshot, anonymize=anonymize, store=self.store, paged_history=paged_history)
        if snapshot and (notice := _longbridge_overlap(snapshot["accounts"])):
            overview["warnings"] = [notice["message"]]
        return overview

    def changes(
        self, snapshot_id: str | None = None, baseline_id: str | None = None, *, currency: str = "USD",
    ) -> dict[str, Any]:
        """Explain an observed value change without contacting any broker.

        Args:
            snapshot_id: Ending observation, defaulting to the latest selection.
            baseline_id: Starting observation or the preceding complete one.
            currency: Currency for both observations and all contributions.

        Returns:
            A reconciled change or an explicit reason it cannot be measured.
        """
        end = self.latest() if snapshot_id is None else self.snapshot_by_id(snapshot_id)
        if end is None or not end.get("complete"):
            return {"status": "unavailable", "reason": "incomplete_or_missing_snapshot"}
        start = self.store.preceding(end) if baseline_id is None else self.snapshot_by_id(
            baseline_id, before_id=end["snapshot_id"]
        )
        if start is None:
            return {"status": "unavailable", "reason": "missing_baseline"}
        report = explain_changes(start, end, currency=currency)
        if report["status"] == "ok" and (notice := _longbridge_overlap(end["accounts"])):
            report["warnings"] = [notice["message"]]
        return report

    def export_csv(self, snapshot_id: str | None = None) -> str:
        """Render a visible snapshot's positions as CSV.

        Args:
            snapshot_id: Exact observation to export. Only omission selects the latest.

        Returns:
            CSV text, or an empty string for an unavailable or revoked observation.
        """
        snapshot = self.latest() if snapshot_id is None else self.snapshot_by_id(snapshot_id)
        if snapshot is None:
            return ""
        fields = [
            "source_id",
            "source_label",
            "profile_id",
            "broker",
            "symbol",
            "name",
            "asset_type",
            "market",
            "currency",
            "quantity",
            "cost_price",
            "market_price",
            "market_value_usd",
            "market_value_cny",
            "unrealized_pnl_usd",
            "priced",
            "updated_at",
            "portfolio_id", "portfolio_name", "instrument_id_kind", "source_mtime", "as_of_source",
            "price_as_of", "pricing_basis", "contract_exposure_usd", "environment", "read_origin",
        ]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        accounts = {row["source_id"]: row for row in snapshot["accounts"] if row.get("source_id")}
        for position in snapshot["positions"]:
            if position.get("priced") is False:
                # The internal zero contributes nothing to the priced subtotal.
                # A spreadsheet must distinguish it from an observed zero.
                position = dict(position, market_price=None, market_value_usd=None,
                                market_value_cny=None, unrealized_pnl_usd=None)
            source = accounts.get(position.get("source_id"), {})
            writer.writerow({**position, "environment": source.get("environment") or "unknown",
                             "read_origin": source.get("read_origin") or "unknown"})
        return output.getvalue()

    def _analysis_warnings(self, snapshot):
        """Rebuild notices with the same aliases used for account allocation."""
        accounts = [dict(row, label=f"account_{i}") for i, row in enumerate(snapshot["accounts"], 1)]
        notices = self._warnings(accounts, snapshot.get("positions", []), snapshot.get("fx", {}).get("stale") is not False)
        messages = [notice["message"] for notice in notices]
        if len(snapshot.get("warnings", [])) > len(messages):
            messages.append("Review additional warnings in the original local Portfolio snapshot.")
        return messages

    def analysis_context(self, snapshot_id: str | None = None) -> dict[str, Any] | None:
        """Return a credential/account-id-free snapshot suitable for an LLM.

        With ``snapshot_id`` the read is pinned to that stored snapshot (no
        fallback to the latest one when it is unavailable); without it the
        latest semantics are unchanged.

        The context also carries ``risk_xray_args`` — the ``symbols`` and
        ``weights`` arguments for the existing ``portfolio_risk_xray`` tool.
        The portfolio supplies that tool's arguments; it does not reimplement
        or alter the analysis.

        Returns:
            The sanitized context, or ``None`` when no usable snapshot exists.
        """
        snapshot = self.latest() if snapshot_id is None else self.snapshot_by_id(snapshot_id)
        if snapshot is None:
            return None
        try:
            checked_display_rate(snapshot)
        except ValueError:
            return None
        total = _decimal(snapshot["totals"]["usd"])
        holdings = []
        aliases = {a.get("source_id"): f"account_{n}" for n, a in enumerate(snapshot["accounts"], 1)}
        contracts = []
        spot_times = {}
        for position in snapshot.get("positions", []):
            broker = position.get("broker")
            if position.get("priced") is not False:
                try:
                    checked_lot(position, (snapshot.get("fx") or {}).get("rates"))
                except ValueError:
                    return None
            if position.get("asset_type") == "contract" and broker in {"mt5", "etoro"}:
                contracts.append({
                    "broker_alias": aliases.get(position.get("source_id")),
                    "broker": broker, "symbol": position["symbol"],
                    "contract_exposure_usd": position.get("contract_exposure_usd"),
                })
            if broker not in {"binance", "upbit"} or not position.get("priced"):
                continue
            key = "CRYPTO:" + str(position["symbol"]).strip().upper()
            for field in ("price_as_of", "usdt_usd_at"):
                value = position.get(field)
                if not isinstance(value, str):
                    continue
                try:
                    when = datetime.fromisoformat(value)
                except ValueError:
                    continue
                if when.tzinfo is None:
                    continue
                leg = {"broker": broker, "field": field, "at": when.isoformat()}
                observations = spot_times.setdefault(key, [])
                if leg not in observations:
                    observations.append(leg)
        combined = snapshot.get("combined_holdings", [])
        if snapshot_id is not None and "positions" in snapshot:
            combined = self._combine_holdings(snapshot["positions"])
        for row in combined:
            market_value = _decimal(row.get("market_value_usd"))
            incomplete = row.get("valuation_incomplete") or row.get("nav_missing")
            holdings.append(
                {
                    "canonical_id": row["canonical_id"],
                    "symbol": row["symbol"],
                    "asset_type": row["asset_type"],
                    "markets": row["markets"],
                    "brokers": row["brokers"],
                    **({"nav_as_of": row["nav_as_of"]} if "nav_as_of" in row else {}),
                    **({"spot_times": times} if (times := spot_times.get(row["canonical_id"])) else {}),
                    "market_value_usd": None if incomplete else row["market_value_usd"],
                    "weight": None if incomplete else (_number(market_value / total) if total > 0 else 0.0),
                    "unrealized_pnl_usd": None if incomplete else row["unrealized_pnl_usd"],
                }
            )
        fx = {key: snapshot.get("fx", {}).get(key) for key in ("as_of", "source", "rates", "stale")}
        totals = dict(snapshot["totals"])
        if unavailable := unavailable_currencies(snapshot):
            fx["unavailable_currencies"] = unavailable
            fx["rates"] = {key: value for key, value in fx["rates"].items() if key not in unavailable}
            if "CNY" in unavailable:
                totals["cny"] = None
        return {
            "snapshot_id": snapshot.get("snapshot_id"),
            "as_of": snapshot["created_at"],
            "read_identity": {
                "mode": "latest" if snapshot_id is None else "pinned",
                "snapshot_id": snapshot.get("snapshot_id"),
                "as_of": snapshot["created_at"],
                "valuation_version": snapshot.get("valuation_version"),
            },
            "complete": snapshot["complete"],
            "totals": totals,
            "display_currency": snapshot.get("display_currency", "USD"),
            "fx": fx,
            **valuation_scope(snapshot["accounts"]),
            "account_allocation": [
                {
                    "broker_alias": f"account_{index + 1}",
                    "asset_provider_type": row["broker"],
                    "environment": row.get("environment") or "unknown",
                    **({"valuation_basis": basis} if (basis := partial_valuation_basis(
                        row["broker"], row.get("include_cash", True)
                    )) else {}),
                    "read_origin": row.get("read_origin", "unknown"),
                    "status": row["status"],
                    "total_usd": row.get("total_usd"),
                    "balance_details": row.get("balance_details", []),
                    "source_kind": row.get("source_kind", "connection"),
                    "file_evidence": {
                        key: row["import_metadata"].get(key)
                        for key in ("source_mtime", "as_of_source", "expires_at", "valuation_basis", "cash_included")
                    } if row.get("import_metadata") else None,
                }
                for index, row in enumerate(snapshot["accounts"])
            ],
            "holdings": holdings,
            **({"contract_positions": contracts} if contracts else {}),
            "risk_xray_args": self._risk_xray_args(snapshot.get("positions", [])),
            "warnings": self._analysis_warnings(snapshot),
            "privacy": "No account numbers, credentials, order IDs, names, or local paths included.",
        }

    def rebalance(self, snapshot_id: str, target_weights: dict[str, Any]) -> dict[str, Any]:
        """Return value-only allocation changes against one explicitly pinned snapshot."""
        from src.portfolio.rebalance import propose_rebalance

        snapshot = self.snapshot_by_id(snapshot_id)
        if snapshot is None:
            raise ValueError("Cannot reconcile portfolio snapshot. Refresh and select the new snapshot.")
        currency = self.settings_store.load().display_currency
        if snapshot.get("positions"):
            derived = self._combine_holdings(snapshot["positions"])
            if derived != snapshot.get("combined_holdings"):
                # Retain only exact pre-upgrade captures. The old calculation
                # treated missing P/L as zero, which never affected allocations.
                legacy = self._combine_holdings([
                    dict(row, unrealized_pnl_usd=0) if row.get("unrealized_pnl_usd") is None else row
                    for row in snapshot["positions"]
                ])
                if legacy != snapshot.get("combined_holdings"):
                    raise ValueError("Listing identities changed. Refresh the portfolio and review targets again.")
        view = _display_view(snapshot, currency)
        if view.get("display_currency") != currency:
            raise ValueError(f"Snapshot has no {currency} rate. Select a captured currency or refresh the portfolio.")
        return {
            **propose_rebalance(dict(view, warnings=self._analysis_warnings(snapshot)), target_weights),
            "display_total": view["totals"]["display"],
            "captured_currency": snapshot["display_currency"],
        }

    _risk_xray_symbol = staticmethod(listing_symbol)

    @classmethod
    def _risk_xray_args(cls, positions: list[dict[str, Any]]) -> dict[str, Any]:
        """Build the ``portfolio_risk_xray`` arguments for the held equities.

        Crypto, stablecoin and cash rows are dropped because the risk x-ray
        prices a long-only equity basket through the daily-bar loaders; so are
        unpriced rows and non-positive values, which carry no weight. The
        remaining positions are merged per symbol across sources and their
        weights renormalized to sum to 1.

        Args:
            positions: The valued positions of a stored snapshot.

        Returns:
            ``{"symbols": [...], "weights": {symbol: weight}}``, empty when the
            snapshot holds no priced equity position.
        """
        values: dict[str, Decimal] = {}
        hk_aliases: dict[str, str] = {}
        incomplete = set()
        for position in positions:
            if str(position.get("asset_type") or "").lower() in _NON_EQUITY_ASSET_TYPES:
                continue
            symbol = cls._risk_xray_symbol(position)
            if symbol is None:
                continue
            if symbol.endswith(".HK"):
                symbol = hk_aliases.setdefault(symbol.lstrip("0"), symbol)
            if not position.get("priced"):
                incomplete.add(symbol)
                continue
            value = _decimal(position.get("market_value_usd"))
            if value > 0:
                values[symbol] = values.get(symbol, Decimal("0")) + value
        for symbol in incomplete:
            values.pop(symbol, None)
        ranked = sorted(values.items(), key=lambda item: (-item[1], item[0]))
        ranked = ranked[:_RISK_XRAY_MAX_SYMBOLS]
        total = sum((value for _, value in ranked), Decimal("0"))
        if total <= 0:
            return {"symbols": [], "weights": {}}
        return {
            "symbols": [symbol for symbol, _ in ranked],
            "weights": {symbol: _number(value / total) for symbol, value in ranked},
        }

    @staticmethod
    def _combine_holdings(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge the same instrument held at several sources into one row.

        Args:
            positions: Valued positions from every successfully read source.

        Returns:
            Holdings sorted by USD value, each flagged when it is held at more
            than one broker.
        """
        grouped: dict[str, dict[str, Any]] = {}
        for row in positions:
            canonical = str(row.get("symbol") or "").strip().upper()
            if row.get("instrument_id_kind"):
                key = f"{row['instrument_id_kind'].upper()}:{row['instrument_id']}"
            elif row.get("asset_type") in {"crypto", "stablecoin"}:
                key = f"CRYPTO:{canonical}"
            elif listing := PortfolioService._risk_xray_symbol(row):
                canonical, _, region = listing.rpartition(".")
                if region == "HK":
                    canonical = canonical.lstrip("0") or "0"
                key = f"{region}:{canonical}"
            else:
                currency = row.get("price_currency") or row.get("currency") or "?"
                market = row.get("market") or row.get("broker") or "?"
                key = f"UNRESOLVED:{market}:{currency}:{canonical}".upper()
            item = grouped.setdefault(
                key,
                {
                    "canonical_id": key,
                    "symbol": canonical,
                    "asset_type": row.get("asset_type"),
                    "brokers": [],
                    "sources": [],
                    "markets": [],
                    "market_value_usd": Decimal("0"),
                    "market_value_cny": Decimal("0"),
                    "unrealized_pnl_usd": Decimal("0"),
                },
            )
            # The allocation chart uses the priced subtotal and a separate
            # residual. Never pass that subtotal to research as a full weight.
            if row.get("priced") is False:
                item["valuation_incomplete"] = True
            if row.get("instrument_id_kind") == "longbridge_fund":
                if not row.get("priced"):
                    item["nav_missing"] = True
                dates = item.setdefault("nav_as_of", [])
                if row.get("price_as_of") and row["price_as_of"] not in dates:
                    dates.append(row["price_as_of"])
            if row.get("broker") not in item["brokers"]:
                item["brokers"].append(row.get("broker"))
            source_label = row.get("source_label") or row.get("broker")
            if source_label not in item["sources"]:
                item["sources"].append(source_label)
            if row.get("market") not in item["markets"]:
                item["markets"].append(row.get("market"))
            item["market_value_usd"] += _decimal(row.get("market_value_usd"))
            item["market_value_cny"] += _decimal(row.get("market_value_cny"))
            pnl = _decimal(row.get("unrealized_pnl_usd"), Decimal("NaN"))
            if not pnl.is_finite() or row.get("priced") is False:
                item["unrealized_pnl_usd"] = None
            elif item["unrealized_pnl_usd"] is not None:
                item["unrealized_pnl_usd"] += pnl
        result = []
        for item in grouped.values():
            item["brokers"].sort()
            item["sources"].sort()
            item["markets"] = sorted(str(value) for value in item["markets"] if value)
            item["duplicate_across_brokers"] = len(item["brokers"]) > 1
            for key in ("market_value_usd", "market_value_cny", "unrealized_pnl_usd"):
                if item[key] is not None:
                    item[key] = _number(item[key])
            result.append(item)
        return sorted(result, key=lambda row: _decimal(row["market_value_usd"]), reverse=True)

    def _read_pinned_book(self, source, connection, profile, binding, observe):
        """Read account and positions with one config when rows lack an account ID."""
        from src.trading.service import _sdk_config, _sdk_module, _with_account_read

        module = _sdk_module(profile.connector)
        config = _sdk_config(profile, module, {"connection_id": connection.id})
        alpaca = profile.connector == "alpaca"
        route = module.credential_route() if alpaca else None

        def read(reader):
            if (self._connection_profile(source)[0].binding_key != binding
                    or (alpaca and module.credential_route() != route)):
                raise RuntimeError("Connection changed. Refresh again.")
            data = reader(config)
            if (data.get("profile") != profile.config["profile"]
                    or (alpaca and data.get("is_paper") is not (profile.environment == "paper"))):
                raise RuntimeError("Account environment mismatch. Check the selected profile and refresh.")
            return _with_account_read(profile, data)

        account = read(module.get_account_snapshot)
        observe(account)
        positions = read(module.get_positions)
        # A TAP alias can point to another account without changing locally.
        if alpaca and route != "direct":
            after = read(module.get_account_snapshot)
            if account["account"]["account_number"] != after["account"]["account_number"]:
                raise AccountIdentityConflict("Alpaca account changed during the read. Check the TAP credential and refresh.")
        return account, positions

    def _collect_source(
        self, source: PortfolioSource, rates: Rates, pinned_connection, binding: str | None, observation: dict
    ) -> dict[str, Any]:
        """Read one source's account and positions, pricing what the connector omits.

        Args:
            source: The enabled source to read.
            rates: Currency units per USD available for this refresh.
            pinned_connection: Connection and profile captured before the first read, or None for imports.
            binding: Immutable pre-refresh fingerprint, including fallback settings and proxy route.
            observation: Receives only the login digest if the summary succeeds before a failure.

        Returns:
            ``{"source_id", "profile_id", "label", "broker", "status",
            "account", "positions"}`` for a successful read.

        Raises:
            RuntimeError: If the profile is not read-only, or either connector
                read returns a non-success status.
        """
        if source.source_kind == "extraetf":
            return self.settings_store.import_store.collect(source)
        connection, profile = pinned_connection
        if connection.credentials_pending:
            raise RuntimeError("Credential update incomplete. Save credentials again.")
        if self._connection_profile(source)[0].binding_key != binding:
            raise RuntimeError("Connection changed. Refresh again.")
        if not profile.readonly:
            raise RuntimeError("portfolio sources must use a read-only connector profile")
        broker = profile.connector
        if broker == "toss" and source.include_cash:
            raise RuntimeError("Toss reports holdings only. Turn off cash inclusion for this source and refresh.")
        profile_id = profile.id
        longbridge_batch: dict[str, Any] | None = None
        observed_account = None

        def observe(summary):
            nonlocal observed_account
            observed_account = _summary_login(profile, summary)
            key = _login_key(binding, observed_account)
            if key:
                observation["summary_login_key"] = key

        if broker == "longbridge" and profile_id == "longbridge-live-sdk-readonly" and self._use_longbridge_worker:
            isolated = self._read_longbridge_isolated(connection)
            # A different grant breaks continuity even if the book fails validation.
            observed_account = isolated.get("grant_digest")
            if observed_account:
                observation["summary_login_key"] = _login_key(binding, observed_account)
            if isolated.get("error"):
                raise RuntimeError(
                    "Longbridge isolated reader failed. Check HK/SG account access, "
                    "stock and fund permissions, and the installed SDK."
                )
            account = isolated["account"]
            positions_payload = isolated["positions"]
            longbridge_batch = isolated.get("quotes") or {}
        elif (self._use_connection_scoped_reads and profile.transport == "broker_sdk"
              and broker in {"alpaca", "trading212"}):
            account, positions_payload = self._read_pinned_book(source, connection, profile, binding, observe)
        else:
            read_options: dict[str, Any] = {}
            if profile.transport == "remote_mcp":
                # A dashboard refresh must never open a browser. reconnect_source()
                # is the one explicit interactive path.
                read_options["interactive_oauth"] = False
                if requires_account_selection(profile):
                    # Checked before any call: one OAuth grant serves every
                    # account, so a read without one must not fall back to the
                    # broker's default account.
                    if not connection.account_ref:
                        raise RuntimeError(
                            f"Select a {broker} account for this connection before refreshing"
                        )
                    read_options["account"] = connection.account_ref
            elif profile.transport in {"broker_sdk", "local_plugin", "local_tws"} and (
                profile.transport == "local_plugin" or self._use_connection_scoped_reads
            ):
                read_options["connection_id"] = connection.id
            account = self._get_account(profile_id, **read_options)
            observe(account)
            if self._connection_profile(source)[0].binding_key != binding:
                raise RuntimeError("Connection changed. Refresh again.")
            positions_payload = self._get_positions(profile_id, **read_options)
        for label, payload in (("account", account), ("positions", positions_payload)):
            if str(payload.get("status") or "ok").lower() not in {"ok", "success"}:
                raise RuntimeError(
                    str(payload.get("error") or f"{broker} {label} read failed")
                )
        if broker in {"binance", "mt5", "okx", "toss", "upbit"}:
            left, right = account.get("account_scope"), positions_payload.get("account_scope")
            if left and right and left != right:
                raise AccountIdentityConflict(f"{broker} account changed between reads. Check the connection and refresh.")
        if broker == "futu":
            from src.trading.connectors.futu.sdk import _account_number

            number = int(observed_account)
            if (number != _account_number(positions_payload.get("acc_id"))
                    or (connection.account_ref and str(number) != connection.account_ref)):
                raise AccountIdentityConflict("OpenD account changed between reads. Select the account and refresh again.")
        elif broker == "etoro":
            left, right = account.get("account_scope"), positions_payload.get("account_scope")
            if self._use_connection_scoped_reads or left is not None or right is not None:
                if not left or left != right:
                    raise AccountIdentityConflict("eToro account changed between reads. Check the connection and refresh.")
            _check_etoro_accounts(observed_account, positions_payload.get("positions"), normalized=True)
            if not source.include_cash:
                raise RuntimeError("Include cash to use eToro account equity. Exposure alone is not an asset balance.")
            if any(read.get("profile") != profile.config["profile"] or read.get("environment") != profile.environment
                   for read in (account, positions_payload)):
                raise RuntimeError("eToro environment mismatch. Check the selected profile and refresh.")
        elif broker == "binance":
            if (not isinstance(observed_account, str) or not re.fullmatch("[a-f0-9]{64}", observed_account)
                    or observed_account != positions_payload.get("account_scope")
                    or not account.get("balance_digest")
                    or account["balance_digest"] != positions_payload.get("balance_digest")
                    or any(read.get("profile") != profile.config["profile"]
                           or read.get("is_testnet") is not (profile.environment == "paper")
                           for read in (account, positions_payload))):
                raise RuntimeError("Binance account, balances or environment changed. Refresh both reads.")
        elif broker in {"mt5", "okx"}:
            if (not isinstance(observed_account, str) or not re.fullmatch("[a-f0-9]{64}", observed_account)
                    or observed_account != positions_payload.get("account_scope")
                    or any(read.get("profile") != profile.config["profile"]
                           or read.get("is_demo") is not (profile.environment == "paper")
                           for read in (account, positions_payload))):
                raise RuntimeError(f"{broker.upper()} account or environment changed. Check the connection and refresh.")
        elif broker == "toss":
            if (profile.environment != "live" or observed_account != positions_payload.get("account_scope")
                    or any(read.get("profile") != "live-readonly" for read in (account, positions_payload))):
                raise RuntimeError("Toss account or profile changed. Check the live read-only connection.")
        elif broker == "upbit":
            if (profile.environment != "live" or observed_account != positions_payload.get("account_scope")
                    or any(read.get("is_paper") is not False for read in (account, positions_payload))):
                raise RuntimeError("Upbit pocket or environment changed. Check the live read-only connection.")
        elif broker == "kis":
            expected_paper = profile.environment == "paper"
            if any(read.get("is_paper") is not expected_paper for read in (account, positions_payload)):
                raise RuntimeError("KIS environment mismatch. Check the selected profile and refresh.")
            if observed_account != positions_payload.get("account_scope"):
                raise AccountIdentityConflict("KIS domestic account changed between reads. Check the connection and refresh.")
        elif broker == "tiger":
            if observed_account != positions_payload.get("account"):
                raise AccountIdentityConflict("Tiger account changed between reads. Check the account and refresh again.")
        elif profile.transport == "local_tws":
            if (observed_account != positions_payload.get("account")
                    or (connection.account_ref and observed_account != connection.account_ref)):
                raise AccountIdentityConflict("IBKR account changed between reads. Select the account and refresh.")
        if broker in {"alpaca", "tiger", "futu", "trading212", "kis", "upbit", "mt5", "okx", "binance", "etoro", "toss"} or profile.transport == "local_tws":
            if not isinstance(observed_account, str) or not observed_account.strip():
                raise RuntimeError("Missing broker account identity. Check the connection and refresh.")
            if broker == "alpaca" and "account_digest" in positions_payload:
                from src.trading.verification import alpaca_account_digest

                expected = alpaca_account_digest(observed_account, paper=profile.environment == "paper")
                if positions_payload["account_digest"] != expected:
                    raise AccountIdentityConflict("Alpaca holdings belong to another account. Check the connection and refresh.")
            observed_account = observed_account.strip()
        for label, payload in (("account", account), ("positions", positions_payload)):
            if _unfinished_read(payload):
                raise RuntimeError(f"Incomplete {broker} {label} read. Retry a full refresh.")
        account, positions_payload = adapt_and_validate_payloads(broker, account, positions_payload)
        if broker == "robinhood":
            from src.trading.connectors.robinhood.mcp import check_read_scope

            check_read_scope(account, "account", connection.account_ref)
            check_read_scope(positions_payload, "positions", connection.account_ref)
        if broker == "ibkr" and any(
            raw.get("sec_type") not in {"STK", "ETF"} for raw in positions_payload["positions"]
        ):
            raise RuntimeError("IBKR Portfolio supports stock and ETF books. Check for other instruments.")
        if broker == "ibkr" and profile.transport == "remote_mcp":
            contracts = set()
            for row in positions_payload["positions"]:
                contract = str(row.get("contract_id"))
                if not re.fullmatch(r"[1-9][0-9]*", contract) or contract in contracts:
                    raise ValueError("Missing or duplicate IBKR contract. Check the remote position list.")
                contracts.add(contract)
        if broker == "trading212":
            summary = account["account"]
            book = positions_payload["positions"]
            # Compare broker wallet amounts before applying our own FX rates.
            # A nonempty positions response can still be a partial book.
            invested = _decimal(summary.get("invested"), Decimal("-1"))
            values = [_decimal(raw.get("wallet_value"), Decimal("-1")) for raw in book]
            if (not summary.get("currency") or any(raw.get("wallet_currency") != summary["currency"] for raw in book)
                    or invested < 0 or any(value < 0 for value in values)
                    or (not book and invested != 0) or abs(sum(values, Decimal(0)) - invested) > Decimal("0.01")):
                raise ValueError("Trading 212 positions disagree with the account summary. Refresh both reads.")
        if broker == "mt5":
            tickets = set()
            for raw in positions_payload["positions"]:
                ticket = raw.get("ticket")
                lots = _decimal(raw.get("volume"))
                if (type(ticket) is not int or ticket <= 0 or ticket in tickets
                        or raw.get("side") not in ("buy", "sell") or not lots.is_finite() or lots <= 0):
                    raise ValueError("Invalid MT5 ticket, direction or lot size. Refresh the terminal.")
                tickets.add(ticket)
        normalized_rows = [normalize_position(broker, raw) for raw in positions_payload.get("positions", [])]
        for row in normalized_rows:
            row.update(
                source_id=source.id,
                profile_id=connection.profile_id,
                source_label=source.label,
            )
        longbridge_prices = None
        if broker == "longbridge" and longbridge_batch is not None:
            longbridge_prices = _longbridge_prices(longbridge_batch)
        elif broker == "longbridge" and self._get_longbridge_quotes is not None:
            try:
                symbols = list(dict.fromkeys(row["quote_symbol"] for row in normalized_rows if row.get("quote_symbol")))
                longbridge_prices = _longbridge_prices(self._get_longbridge_quotes(symbols)) if symbols else {}
            except Exception:
                longbridge_prices = {}

        if broker == "binance" and normalized_rows:
            from src.trading.connectors.binance.spot import usdt_reference

            usdt, usdt_at = usdt_reference()
        rows = []
        for normalized in normalized_rows:
            quantity = _decimal(normalized["quantity"])
            if quantity == 0:
                if broker == "binance":
                    raise ValueError("Check Binance balances below the portfolio quantity precision.")
                continue
            try:
                if broker in {"mt5", "etoro"}:
                    normalized["pricing_basis"] = f"{broker.upper()} contract exposure in USD"
                elif broker == "okx":
                    normalized["pricing_basis"] = "OKX USD equity per unit"
                elif broker == "binance" and normalized["symbol"] == "USDT":
                    normalized["market_price"] = 1.0
                    normalized["price_currency"] = "USD"
                elif broker == "longbridge" and normalized["asset_type"] == "fund":
                    normalized["price_currency"] = normalized["currency"]
                    normalized["pricing_basis"] = "Longbridge fund NAV"
                    if not normalized.get("market_price"):
                        normalized["price_error"] = "Longbridge fund NAV unavailable"
                elif _decimal(normalized.get("market_price")) > 0:
                    normalized["price_currency"] = normalized["currency"]
                    normalized["pricing_basis"] = f"{broker} position snapshot"
                elif broker == "longbridge" and longbridge_prices is not None:
                    price = longbridge_prices.get(str(normalized["quote_symbol"]).upper())
                    normalized["market_price"] = price
                    normalized["price_currency"] = normalized["currency"]
                    normalized["pricing_basis"] = (
                        "Longbridge official quote" if longbridge_batch is not None else "Fallback market quote"
                    )
                    if price is None:
                        normalized["price_error"] = "No unique valid Longbridge quote. Check quote permissions and refresh."
                elif profile.transport == "remote_mcp" and "quotes.read" not in profile.capabilities:
                    normalized["market_price"] = None
                    normalized["price_currency"] = normalized["currency"]
                    normalized["price_error"] = f"{broker} quotes are not mapped for this connection"
                else:
                    quote_symbol = normalized["quote_symbol"]
                    quote = self._get_quote(
                        quote_symbol,
                        profile_id,
                        exchange=normalized.get("exchange") or "SMART",
                        currency=normalized["currency"],
                        sec_type="STK",
                        # Same rule as the reads above: a dashboard refresh
                        # must never open a browser (reconnect_source() is the
                        # one explicit interactive path).
                        interactive_oauth=False,
                        **(
                            {"connection_id": connection.id}
                            if profile.transport == "local_plugin"
                            or (profile.transport in {"broker_sdk", "local_tws"} and self._use_connection_scoped_quotes)
                            else {}
                        ),
                    )
                    if profile.transport == "local_tws" and (
                        quote.get("symbol", quote_symbol) != quote_symbol
                        or quote.get("currency", normalized["currency"]) != normalized["currency"]
                    ):
                        raise RuntimeError("IBKR quote symbol or currency differs from the holding. Check TWS.")
                    if (profile.transport == "local_tws" and normalized.get("contract_id")
                            and quote.get("con_id") != normalized["contract_id"]):
                        raise RuntimeError("IBKR quote contract differs from the held instrument. Check TWS.")
                    if broker == "upbit" and (
                        quote.get("status") != "ok" or quote.get("symbol") != quote_symbol
                        or _decimal((quote.get("quote") or {}).get("last")) <= 0
                    ):
                        raise RuntimeError(f"Missing direct Upbit ticker for {quote_symbol}. Check the KRW market.")
                    if broker == "binance" and (quote.get("status") != "ok" or quote.get("symbol") != quote_symbol):
                        raise RuntimeError("Check the Binance spot ticker and refresh.")
                    price = _quote_price(quote)
                    normalized["market_price"] = _number(price) if price else None
                    normalized["price_currency"] = normalized["currency"]
                    quote_view = quote.get("quote") or {}
                    if broker in {"binance", "upbit"} and price and quote_view.get("time") is not None:
                        from src.trading.crypto_reads import valid_ticker_time

                        stamp = quote_view["time"]
                        if not valid_ticker_time(stamp):
                            normalized["market_price"] = None
                            raise RuntimeError("Invalid spot ticker time. Check the clock and refresh.")
                        normalized["price_as_of"] = datetime.fromtimestamp(
                            int(stamp) / 1000, timezone.utc,
                        ).isoformat(timespec="milliseconds")
                    if broker == "robinhood":
                        if quote_view.get("price_as_of"):
                            normalized["price_as_of"] = quote_view["price_as_of"]
                            normalized["pricing_basis"] = f"Robinhood quote as of {quote_view['price_as_of']}"
                        if quote_view.get("price_error"):
                            normalized["price_error"] = str(quote_view["price_error"])[:160]
                    if isinstance(quote, dict) and quote.get("mapping_error"):
                        # The broker answered but the reply did not match its
                        # mapped shape: the row stays unpriced with the reason
                        # on it, never silently.
                        normalized["price_error"] = str(quote["mapping_error"])[:160]
            except Exception as exc:
                normalized["price_error"] = str(exc)[:160]
            if broker == "binance":
                price = _decimal(normalized.get("market_price"))
                normalized["market_price"] = float(price * usdt) if price > 0 and not normalized.get("price_error") else None
                normalized.update(price_currency="USD", pricing_basis="Binance spot · Coinbase USDT/USD",
                                  usdt_usd=str(usdt), usdt_usd_at=usdt_at)
            if broker == "upbit" and (normalized.get("price_error") or _decimal(normalized.get("market_price")) <= 0):
                raise RuntimeError(f"Cannot value {normalized['quote_symbol']}. Check Upbit quotes and refresh.")
            rows.append(normalized)
        ensure_supported_currencies(rows, account, rates)
        return {
            "source_id": source.id,
            "profile_id": connection.profile_id,
            "binding_key": binding,
            "label": source.label,
            "broker": broker,
            "status": "ok",
            "account": account,
            "observed_account": observed_account,
            "positions": rows,
        }

    @staticmethod
    def _read_longbridge_isolated(connection: TradingConnection) -> dict[str, Any]:
        """Read Longbridge in a throwaway subprocess and parse its payload.

        Args:
            connection: Parent process selection pinned before dispatch.

        Returns:
            The worker's account/positions/quotes payload.

        Raises:
            RuntimeError: If the worker emitted no payload, reported an error,
                or returned an incomplete payload.
        """
        marker = "VIBE_PORTFOLIO_JSON="
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "src.portfolio.longbridge_worker",
                connection.id,
            ],
            input=connection.binding_key,
            check=False,
            capture_output=True,
            text=True,
            timeout=40,
        )
        payload: dict[str, Any] | None = None
        for line in reversed(process.stdout.splitlines()):
            if line.startswith(marker):
                parsed = evidence_json(line[len(marker) :])
                if isinstance(parsed, dict):
                    payload = parsed
                break
        if payload is None:
            raise RuntimeError("Longbridge isolated reader returned no payload")
        if payload.get("error") == "ConnectionChanged":
            raise RuntimeError("Longbridge connection changed. Check the environment and refresh again.")
        if not isinstance(payload.get("grant_digest"), str) or not re.fullmatch("[a-f0-9]{64}", payload["grant_digest"]):
            if payload.get("error"):
                raise RuntimeError("Longbridge connection failed. Check credentials and the installed SDK.")
            raise RuntimeError("Longbridge isolated reader returned an incomplete payload")
        if payload.get("error"):
            return {"error": True, "grant_digest": payload["grant_digest"]}
        if "account" not in payload or "positions" not in payload:
            raise RuntimeError("Longbridge isolated reader returned an incomplete payload")
        return payload

    def _rates(self) -> tuple[FxQuote, bool]:
        """Fetch a validated quote or fall back to one coherent cached quote."""
        try:
            result = self._fx_fetcher()
            if isinstance(result, FxQuote):
                quote = result.validated()
            else:
                cny, hkd, fetched = result  # Backwards-compatible injected readers.
                quote = FxQuote(build_rates(cny, hkd), fetched).validated()
            if quote.as_of:
                # Refresh holds the store lock. Allow same-day corrections,
                # but never replace a newer reference table with an older one.
                try:
                    saved = self.store.load_fx_quote()
                    previous = FxQuote(**saved).validated() if saved else None
                    if (previous and previous.source == quote.source and previous.as_of
                            and date.fromisoformat(previous.as_of) > date.fromisoformat(quote.as_of)):
                        return previous, True
                except (PortfolioContractError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
                    # A damaged cache must not prevent a successful refresh.
                    pass
            self.store.save_fx_quote(quote.to_dict())
            return quote, False
        except Exception as failure:
            try:
                cached = self.store.load_fx_quote()
                if cached is not None:
                    return FxQuote(**cached).validated(), True
            except (PortfolioContractError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
                raise RuntimeError("Invalid cached FX table. Refresh when the reference feed recovers.") from None
            cny, hkd = self.store.load_fx("USD", "CNY"), self.store.load_fx("USD", "HKD")
            if cny is None or hkd is None:
                if isinstance(failure, PortfolioContractError):
                    raise RuntimeError(str(failure)) from None
                raise RuntimeError("FX service unavailable and no prior USD/CNY + USD/HKD cache exists")
            try:
                simultaneous = aware_time(cny[1]) == aware_time(hkd[1])
            except (ValueError, OverflowError):
                simultaneous = False
            if not simultaneous:
                raise RuntimeError("No coherent cached FX table. Refresh when the reference feed recovers.") from None
            return FxQuote(build_rates(Decimal(cny[0]), Decimal(hkd[0])), cny[1],
                           source="legacy_cache").validated(), True

    @staticmethod
    @managed_reader
    def _fetch_fx() -> FxQuote:
        """Read Frankfurter v1's dated reference rates; no intraday FX claim."""
        url = "https://api.frankfurter.dev/v1/latest?base=USD"
        request = urllib.request.Request(url, headers={"User-Agent": "Vibe-Trading/portfolio"})
        with urllib.request.urlopen(request, timeout=8) as response:  # noqa: S310 - fixed HTTPS host
            payload = evidence_json(response.read())
        if payload.get("base") != "USD" or isinstance(payload.get("amount"), bool) or payload.get("amount") != 1:
            raise RuntimeError("FX response does not declare a one-USD base")
        fetched = _now()
        observed = payload.get("date")
        if not reference_current(observed, fetched):
            raise PortfolioContractError("FX reference date is missing or outside the publication window. "
                                         "Check the system clock and retry after the reference feed updates.")
        # Request the complete reference table once. No holdings or account
        # currencies are sent to the provider, and missing pairs stay absent.
        table = payload["rates"]
        if not isinstance(table, dict) or "EUR" not in table:
            raise ValueError("FX response missing reference rates")
        rates = {code: Decimal(str(table[code])) for code in DISPLAY_RATE_CURRENCIES
                 if code != "USD" and code in table}
        return FxQuote({"USD": Decimal(1), **rates}, fetched, date.fromisoformat(observed).isoformat(),
                       REFERENCE_SOURCE).validated()

    @staticmethod
    def _warnings(accounts: list[dict[str, Any]], positions: list[dict[str, Any]], fx_stale: bool) -> list[dict[str, Any]]:
        """Describe every reason this snapshot must be read with caution.

        Args:
            accounts: The per-source account rows of this snapshot.
            positions: The valued positions that were actually aggregated.
            fx_stale: Whether cached FX rates were used instead of fresh ones.

        Returns:
            Structured notices with fallback English messages for older clients.
        """
        overlap = _longbridge_overlap(accounts)
        warnings = [overlap] if overlap else []

        def add(code, message, **values):
            warnings.append({"code": code, "message": message, **values})

        for account in accounts:
            metadata = account.get("import_metadata")
            if metadata:
                add("import",
                    f"extraETF file modified {metadata['source_mtime']}; file mtime is not a price observation. "
                    f"Expires {metadata['expires_at']} under your freshness policy. "
                    "Totals cover exported holdings only; cash and unexported assets are not included. "
                    "ISIN/venue identity is unresolved, so these holdings are excluded from risk-series tools.",
                    modified=metadata["source_mtime"], expires=metadata["expires_at"],
                )
        if any(row.get("source_kind") == "extraetf" for row in accounts) and len(accounts) > 1:
            add("overlap", "Imported views may overlap other selected sources; duplicate accounts cannot be detected. Select disjoint sources only.")
        if fx_stale:
            add("cachedFx",
                "Exchange-rate service unavailable; valued with the last "
                "successfully fetched reference rates; see the recorded FX date."
            )
        failures = {
            "IbkrAccountOverlap": IbkrAccountOverlap.message,
            "DuplicateBrokerAccount": "Account already counted through another connection. Select another account or disable this connection.",
            "RobinhoodAccountMismatch": "Robinhood account mismatch. Check the selected account and refresh.",
        }
        failed = []
        for row in accounts:
            if row["status"] == "ok":
                continue
            label = str(row.get("label") or row["broker"])
            code = row.get("error_code")
            if code in failures:
                add(code, f"{label} excluded. {failures[code]}", items=[label])
            else:
                failed.append(label)
        if failed:
            add("failed",
                "These sources failed to refresh and their value is excluded "
                "from the totals, positions and combined holdings, so the "
                "portfolio shown here is incomplete: " + ", ".join(failed) + ".", items=failed,
            )
        unpriced = [
            f"{row['broker']}:{row['symbol']}" for row in positions
            if not row.get("priced") and not (
                row.get("asset_type") == "contract" and row.get("contract_exposure_usd") is not None
            )
        ]
        if unpriced:
            add("unpriced",
                "No price available for these positions: "
                + ", ".join(unpriced[:20]), items=unpriced[:20],
            )
        incomplete_unpriced = [
            f"{row['broker']}:{row['symbol']}"
            for row in positions
            if row.get("broker") == "binance" and not row.get("priced")
        ]
        if incomplete_unpriced:
            add("excluded",
                "Binance account totals are built from priced positions; these "
                "holdings are excluded, so this snapshot is incomplete: "
                + ", ".join(incomplete_unpriced[:20]), items=incomplete_unpriced[:20],
            )
        experimental = [
            str(row.get("label") or row.get("broker"))
            for row in accounts
            if (row.get("portfolio_compatibility") or {}).get("level") == "experimental"
        ]
        if experimental:
            add("experimental",
                "Experimental portfolio connectors require broker-specific "
                "verification: " + ", ".join(experimental) + ".", items=experimental,
            )
        references = sorted({
            (row["usdt_usd"], row["usdt_usd_at"]) for row in positions
            if row.get("broker") == "binance" and row.get("usdt_usd") and row.get("usdt_usd_at")
        })
        for rate, stamp in references:
            add("usdtReference", f"Binance · Coinbase USDT/USD {rate} · {stamp}", rate=rate, observed=stamp)
        return warnings
