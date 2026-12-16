"""Inspect local adapter bindings and dated portfolio reads without broker I/O."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
import sqlite3
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import re

from src.research_lab.provenance import evidence_json
from src.trading.order_terms import limit_policies
from src.trading.onboarding import onboarding_for_profile
from src.trading.profiles import BUILTIN_PROFILES

_METHODS = {
    "account.read": "get_account_snapshot",
    "positions.read": "get_positions",
    "orders.read": "get_open_orders",
    "quotes.read": "get_quote",
    "history.read": "get_historical_bars",
    "instruments.search": "search_instruments",
    "instruments.read": "get_instrument_metadata",
    "orders.place": "place_order",
    "orders.place.requires_mandate": "place_order",
    "orders.cancel": "cancel_order",
    "positions.close": "close_position",
    "positions.edit": "edit_position_stops",
    "orders.cancel_close": "cancel_close_order",
    "copy.start": "copy_start_or_adjust",
}
_REMOTE = {"account.read": "account", "positions.read": "positions",
           "orders.read": "orders", "quotes.read": "quote"}


@lru_cache(maxsize=None)
def _adapter(connector, transport):
    from src.trading.service import _sdk_module

    if transport == "local_tws" and connector == "ibkr":
        from src.trading.connectors.ibkr import local
        return local
    if transport == "broker_sdk":
        return _sdk_module(connector)
    return None


def _handler(profile, operation):
    from src.trading.service import _remote_tool_name

    try:
        if profile.transport == "remote_mcp":
            if operation in _REMOTE:
                return _remote_tool_name(profile.connector, _REMOTE[operation])
            if profile.connector == "robinhood":
                from src.trading.connectors.robinhood.mcp import runner_tool_name
                if operation == "runner.manage.requires_mandate":
                    from src.live.runtime.runner import LiveRunner

                    return "LiveRunner.run_loop" if callable(getattr(LiveRunner, "run_loop", None)) else None
                if operation == "orders.place.requires_mandate":
                    return runner_tool_name("submit_order")
                if operation == "orders.cancel":
                    return runner_tool_name("cancel_order")
            return None
        method = _METHODS.get(operation)
        if profile.local_pending_orders and operation == "orders.read":
            method = "simulated_orders"
        if not method:
            method = "get_" + operation[:-5] if operation.endswith(".read") else operation.replace(".", "_")
        module = _adapter(profile.connector, profile.transport)
        return method if callable(getattr(module, method, None)) else None
    except (ImportError, ValueError, OSError, RuntimeError):
        return None


def _portfolio_observations():
    from src.config.paths import get_runtime_root
    from src.portfolio.compatibility import PORTFOLIO_VALUATION_VERSION, current_account_valuation
    from src.portfolio.config import CONFIG_FILENAME, validate_scope_flags
    from src.portfolio.store import checked_account_scope, needs_observed_account
    from src.portfolio.changes import position_receipt_matches
    from src.trading.connections import ConnectionStore

    observations = defaultdict(list)
    database = get_runtime_root() / "portfolio" / "portfolio.sqlite3"
    settings = get_runtime_root() / CONFIG_FILENAME
    if not database.is_file() or not settings.is_file():
        return observations
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        latest = db.execute(
            "SELECT id, created_at, payload FROM portfolio_snapshots ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        scopes = {}
        if latest and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='portfolio_shadow_scopes'"
        ).fetchone():
            scopes = {r["source_id"]: r for r in db.execute(
                "SELECT source_id,binding,observed,scope FROM portfolio_shadow_scopes WHERE snapshot_id=?",
                (latest[0],),
            )}
    if not latest:
        return observations
    # Refreshes append under the portfolio lock. A clock correction cannot
    # turn a previous login or a previous success into the latest attempt.
    snapshot = evidence_json(latest[2])
    if snapshot.get("snapshot_id") != latest[0] or snapshot.get("created_at") != latest[1]:
        raise ValueError("Inconsistent snapshot identity")
    if snapshot.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
        return observations
    # A second result for one source cannot establish which account was read.
    rows = defaultdict(list)
    for account in snapshot["accounts"]:
        rows[account["source_id"]].append(account)
    positions = defaultdict(list)
    if not isinstance(snapshot.get("positions"), list):
        raise ValueError("Missing saved position list")
    for lot in snapshot["positions"]:
        positions[lot["source_id"]].append(lot)
    # Match against one registry snapshot. A removed connection can still
    # appear in the last portfolio refresh, and duplicate IDs are ambiguous.
    registry = defaultdict(list)
    for connection in ConnectionStore().list():
        registry[connection.id].append(connection)
    sources = evidence_json(settings.read_text(encoding="utf-8"))["sources"]
    validate_scope_flags(sources)
    counts = Counter(str(source.get("connection_id") or "").strip().lower() for source in sources)
    for source in sources:
        identifier = source.get("connection_id")
        if (source.get("enabled", True) is not True or source.get("source_kind", "connection") != "connection"
                or counts[identifier] != 1 or len(registry.get(identifier, ())) != 1
                or len(rows.get(identifier, ())) != 1):
            continue
        row = rows[identifier][0]
        if (row.get("read_origin") != "connector" or row.get("status") not in ("ok", "error")
                or not current_account_valuation(row)):
            continue
        try:
            checked_account_scope(latest[0], row, scopes.get(identifier))
        except ValueError:
            continue
        if row["status"] == "ok" and (
            row.get("last_success_at") != snapshot["created_at"] or not position_receipt_matches(row, positions[identifier])
        ):
            continue
        connection = registry[identifier][0]
        if connection.credentials_pending or row.get("binding_key") != connection.binding_key:
            continue
        profile = next((p for p in BUILTIN_PROFILES if p.id == connection.profile_id), None)
        if (not profile or profile.paper_reads_unverified or row.get("profile_id") != profile.id or row.get("broker") != profile.connector
                or row.get("environment") != profile.environment or not profile.readonly):
            continue
        if needs_observed_account(profile.id) and row.get("status") == "ok" and not row.get("observed_account_key"):
            continue
        observed = datetime.fromisoformat(snapshot["created_at"])
        if observed.tzinfo is None or observed > datetime.now(timezone.utc):
            continue
        observations[connection.profile_id].append({
            "connection_id": identifier, "at": observed.isoformat(),
            "result": "read" if row.get("status") == "ok" else "refresh_failed",
        })
    return observations


PUBLIC_PROBES = {
    "alpaca": ("BTC/USD", "httpx", ("quotes.read", "history.read")),
    "mstock": ("RELIANCE.NS", "httpx", ("instruments.search",)),
    "zerodha": ("RELIANCE.NS", "requests", ("instruments.search",)),
    "kis": ("005930.KS", "requests", ("instruments.search",)),
    "shoonya": ("RELIANCE.NS", "requests", ("instruments.search",)),
    "dhan": ("RELIANCE.NS", "requests", ("instruments.search",)),
    "binance": ("BTC-USDT", "ccxt", ("quotes.read", "history.read", "instruments.search")),
    "okx": ("BTC-USDT", "python-okx", ("quotes.read", "history.read", "instruments.search")),
    "upbit": ("KRW-BTC", "requests", ("quotes.read", "history.read", "instruments.search")),
}


# The secondary market is a separate lookup, never inferred from the first.
SECONDARY_LISTINGS = {
    "kis": "247540.KQ", "dhan": "500325.BO", "mstock": "500325.BO",
    "shoonya": "500325.BO", "zerodha": "500325.BO",
}


def public_source_hash(connector: str) -> str:
    """Fingerprint the public market adapter and dispatch files for a named probe.

    Args:
        connector: Built-in public probe key.

    Returns:
        SHA-256 of named, length-independent source digests.

    Raises:
        ValueError: No public probe exists for this connector.
        OSError: A required source file is unavailable.
    """
    if connector not in PUBLIC_PROBES:
        raise ValueError("No public probe")
    root = Path(__file__).parent
    files = ["service.py", "verification.py", "evidence.py", "order_terms.py", f"connectors/{connector}/profiles.py", f"connectors/{connector}/sdk.py"]
    if connector == "kis":
        files.extend(["connectors/kis/directory.py", "../portfolio/extraetf.py"])
    elif connector in {"shoonya", "zerodha", "mstock"}:
        files.append(f"connectors/{connector}/directory.py")
    elif connector != "dhan":
        files.insert(1, "crypto_reads.py")
    if connector == "alpaca":
        files.append("connectors/alpaca/crypto.py")
    if connector == "binance":
        files.append("connectors/binance/shaping.py")
    digest = sha256()
    for name in files:
        digest.update(name.encode())
        digest.update(sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).digest())
    return digest.hexdigest()


def _dependency(package):
    """Inspect distribution metadata without importing SDKs or opening sessions."""
    try:
        installed = version(package)
    except PackageNotFoundError:
        return {"package": package, "version": None, "status": "missing"}
    except (OSError, ValueError, KeyError, TypeError):
        installed = None
    if not installed or not re.fullmatch(r"[0-9][0-9a-zA-Z.+_!-]{0,127}", installed):
        return {"package": package, "version": None, "status": "unknown"}
    return {"package": package, "version": installed, "status": "present"}


_SPOT_PERIODS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1M")
_PERIODS = {
    "alpaca": _SPOT_PERIODS,
    "binance": _SPOT_PERIODS,
    "okx": _SPOT_PERIODS,
    "upbit": ("1m", "3m", "5m", "15m", "30m", "60m", "240m", "1d", "1w", "1M"),
}


def _public_session(stamp, connector, period):
    """Return the exchange calendar bucket and its exact opening instant."""
    local = stamp.astimezone(timezone(timedelta(hours=8 if connector == "okx" else 0)))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "1M":
        return local.year * 12 + local.month, midnight.replace(day=1)
    if period == "1w":
        monday = midnight - timedelta(days=local.weekday())
        return monday.toordinal() // 7, monday
    minutes = int(period[:-1]) * {"m": 1, "h": 60, "d": 1440}[period[-1]]
    index = (local.hour * 60 + local.minute) // minutes
    return local.toordinal() * (1440 // minutes) + index, midnight + timedelta(minutes=index * minutes)


def public_market_clock(connector: str, operation: str, observed: datetime, market_at: str | None, *, period="1d") -> dict:
    """Validate the market timestamp against the original keyless check.

    Args:
        period: Case-sensitive history interval requested from the venue.
        connector: Public probe connector.
        operation: Declared market read.
        observed: Time the probe received the response.
        market_at: ISO ticker timestamp or latest daily bar open.

    Returns:
        UTC metadata for a quote or bar, or no clock for a listing.

    Raises:
        ValueError: Missing, stale, future or misaligned market timestamp.
    """
    if period != "1d" and (operation != "history.read" or period not in _PERIODS.get(connector, ())):
        raise ValueError("Unsupported public period")
    if operation == "instruments.search" and market_at is None:
        return {}
    if operation not in {"history.read", "quotes.read"} or not isinstance(market_at, str):
        raise ValueError("Unexpected public market timestamp")
    stamp = datetime.fromisoformat(market_at)
    if stamp.tzinfo is None or observed.tzinfo is None:
        raise ValueError("Missing public timestamp offset")
    stamp = stamp.astimezone(timezone.utc)
    if operation == "history.read":
        _, expected = _public_session(observed, connector, period)
        if connector == "alpaca" and period != "1d":
            _, expected = _public_session(expected - timedelta(seconds=1), connector, period)
        if stamp != expected:
            raise ValueError("Unexpected exchange session")
    elif not timedelta(0) <= observed - stamp < timedelta(days=1):
        raise ValueError("Public data outside the probe's daily window")
    return {"market_at": stamp.isoformat()}


def _public_failures(public, dependency):
    """Keep only a later, scoped failure alongside the last successful public read."""
    try:
        rows = evidence_json(Path(__file__).with_name("public_failures.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(rows, list):
        return {}
    profiles = {p.id: p for p in BUILTIN_PROFILES if p.readonly and p.transport == "broker_sdk"}
    failures = {}
    hashes = {}
    for row in rows:
        try:
            profile = profiles[row["profile_id"]]
            connector = profile.connector
            primary, package, operations = PUBLIC_PROBES[connector]
            op, symbol, reason = row["operation"], row["symbol"], row["failure"]
            period = row.get("period", "1d")
            observed = datetime.fromisoformat(row["at"])
            if (row["connector"] != connector or row["environment"] != profile.environment
                    or row["transport"] != profile.transport or op not in operations or op not in profile.capabilities
                    or observed.tzinfo is None or observed > datetime.now(timezone.utc)
                    or not re.fullmatch(re.escape(package) + r" [0-9][0-9a-zA-Z.+_-]*", row["client"])
                    or not re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"])):
                continue
            key = (profile.id, connector, profile.environment, profile.transport, op)
            if symbol != primary:
                if op != "instruments.search" or not symbol or symbol != SECONDARY_LISTINGS.get(connector):
                    continue
                key += (symbol,)
            if "period" in row:
                if op != "history.read" or period not in _PERIODS.get(connector, ()):
                    continue
                if period != "1d":
                    key += (period,)
            if not (reason in ("request", "payload", "market_clock")
                    or re.fullmatch(r"http_status=(?!200)[1-5][0-9]{2}", reason)
                    or (op == "history.read" and re.fullmatch(
                        r"history_(?:count=[012]/3|count_mismatch|envelope|window)", reason))):
                continue
            if key in public and datetime.fromisoformat(public[key]["at"]) >= observed:
                continue
            if key in failures and datetime.fromisoformat(failures[key]["at"]) >= observed:
                continue
            if connector not in hashes:
                hashes[connector] = public_source_hash(connector)
            installed = dependency(package)["version"]
            failures[key] = dict(symbol=symbol, reason=reason, at=observed.isoformat(), client=row["client"],
                                 source_match=hashes[connector] == row["source_sha256"],
                                 client_match=row["client"] == f"{package} {installed}" if installed else None)
            raw, adapted = row.get("endpoint_count"), row.get("adapter_count")
            # Keep the failed check visible even if its optional diagnostics are inconsistent.
            if (type(raw) is int and type(adapted) is int and min(raw, adapted) >= 0
                    and ((reason == "history_count_mismatch" and raw != adapted)
                         or (raw == adapted and reason == f"history_count={raw}/3"))):
                failures[key].update(endpoint_count=raw, adapter_count=adapted)
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            continue
    return failures


def _public_reads(dependency):
    """Load historical unauthenticated probes without inferring account access."""
    try:
        entries = evidence_json(Path(__file__).with_name("public_reads.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(entries, list):
        return {}
    profiles = {p.id: p for p in BUILTIN_PROFILES if p.readonly and p.transport == "broker_sdk"}
    current = {}
    public = {}
    seen = set()
    for row in entries:
        try:
            profile = profiles[row["profile_id"]]
            if (row["environment"] != profile.environment or row["connector"] != profile.connector
                    or row["transport"] != profile.transport or row["operation"] not in profile.capabilities
                    or "failure" in row):
                continue
            connector = row["connector"]
            symbol, package, operations = PUBLIC_PROBES[connector]
            secondary = (row["operation"] == "instruments.search" and connector in SECONDARY_LISTINGS
                         and row["symbol"] == SECONDARY_LISTINGS[connector])
            observed = datetime.fromisoformat(row["at"])
            if (observed.tzinfo is None or observed > datetime.now(timezone.utc)
                    or row["operation"] not in operations or (row["symbol"] != symbol and not secondary)
                    or not re.fullmatch(re.escape(package) + r" [0-9][0-9a-zA-Z.+_-]*", row["client"])
                    or not re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"])):
                continue
            if connector not in current:
                installed = dependency(package)["version"]
                client = f"{package} {installed}" if installed else None
                try:
                    source = public_source_hash(connector)
                except OSError:
                    source = None
                current[connector] = (source, client)
            source, client = current[connector]
            key = (row["profile_id"], connector, row["environment"], row["transport"], row["operation"])
            if secondary:
                key += (row["symbol"],)
            period = row.get("period", "1d")
            if "period" in row and row["operation"] != "history.read":
                continue
            clock = public_market_clock(connector, row["operation"], observed, row.get("market_at"), period=period)
            if row["operation"] == "history.read":
                opens = row.get("bar_opens")
                if not isinstance(opens, list) or len(opens) != 3:
                    continue
                # Walk back through exchange sessions, including variable-length months.
                expected = datetime.fromisoformat(clock["market_at"])
                window = []
                for _ in range(3):
                    window.append(expected.astimezone(timezone.utc).isoformat())
                    _, expected = _public_session(expected - timedelta(seconds=1), connector, period)
                if opens != window[::-1]:
                    continue
                clock["bar_opens"] = opens
            elif "bar_opens" in row:
                continue
            if period != "1d":
                key += (period,)
            if key in seen:
                public.pop(key, None)
                continue
            seen.add(key)
            public[key] = {
                **clock,
                "symbol": row["symbol"], "client": row["client"], "at": row["at"],
                "source_match": source == row["source_sha256"] if source else None,
                "client_match": client == row["client"] if client else None,
            }
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return public


def _directory(profile):
    # Only these SDK routes bypass configuration and fetch a fixed
    # public directory. A search capability alone is insufficient.
    if (profile.readonly and profile.transport == "broker_sdk" and profile.connector in PUBLIC_PROBES
            and "instruments.search" in profile.capabilities):
        return PUBLIC_PROBES[profile.connector][0]
    return None


def public_listing(profile_id: str, symbol: str) -> dict:
    """Resolve a single exact public listing without any private account checks.

    Args:
        profile_id: Explicit built-in read-only profile.
        symbol: Exact spot pair, Indian NSE/BSE or Korean KOSPI/KOSDAQ listing.

    Returns:
        Profile, normalized query, and zero or one exact listing.

    Raises:
        ValueError: Unsupported profile, invalid query or unavailable directory.
    """
    from src.trading.service import search_instruments

    profile = next((p for p in BUILTIN_PROFILES if p.id == profile_id), None)
    if profile is None or not _directory(profile):
        raise ValueError("Choose a read-only Binance, OKX, Upbit, KIS, Zerodha, Shoonya, mStock or Dhan SDK profile.")
    query = symbol.strip().upper()
    pattern = r"KRW-[A-Z0-9]{1,20}" if profile.connector == "upbit" else r"[A-Z0-9][A-Z0-9&_-]{0,39}\.(NS|BO)"
    if profile.connector == "kis":
        pattern = r"[0-9]{6}\.(KS|KQ)"
    spot = profile.connector in {"okx", "binance"}
    if spot:
        pattern = r"[A-Z0-9]{1,20}-[A-Z0-9]{1,20}"
    if not re.fullmatch(pattern, query):
        raise ValueError(f"Use an exact listing such as {_directory(profile)}.")
    try:
        result = search_instruments(query, profile.id, limit=1, public_only=spot)
        rows = result["instruments"]
        if profile.connector == "kis" and rows:
            from src.portfolio.extraetf import isin_checksum_ok

            row = rows[0]
            venue = "KOSPI" if query.endswith(".KS") else "KOSDAQ"
            if (row["native_symbol"] != query[:6] or row["exchange"] != venue
                    or row["market"] != "kr_equity" or row["currency"] != "KRW"
                    or not re.fullmatch(r"KR[0-9A-Z]{9}[0-9]", row["isin"]) or not isin_checksum_ok(row["isin"])):
                raise ValueError
        if profile.connector == "mstock" and rows:
            row = rows[0]
            ticker, suffix = query.rsplit(".", 1)
            token, native = row["instrument_token"], row["native_symbol"]
            if (row["market"] != "india_equity" or not re.fullmatch(r"[1-9][0-9]{0,14}", token)
                    or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,39}", native)
                    or (native != ticker and not (suffix == "BO" and token == ticker))
                    or (suffix == "NS" and (row["exchange"], row["series"]) != ("NSE", "EQ"))
                    or (suffix == "BO" and (row["exchange"] != "BSE" or row["series"] not in {"A", "B"}))):
                raise ValueError
        if profile.connector == "zerodha" and rows:
            row = rows[0]
            ticker, suffix = query.rsplit(".", 1)
            exchange = row["exchange_token"]
            native = row["native_symbol"]
            if (row["exchange"] != ("NSE" if suffix == "NS" else "BSE")
                    or row["market"] != "india_equity" or row["series"] != "EQ"
                    or not re.fullmatch(r"[1-9][0-9]{0,14}", row["instrument_token"])
                    or not re.fullmatch(r"[1-9][0-9]{0,14}", exchange)
                    or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,39}", native)
                    or (native != ticker and not (suffix == "BO" and exchange == ticker))):
                raise ValueError
        if profile.connector == "shoonya" and rows:
            row = rows[0]
            ticker, suffix = query.rsplit(".", 1)
            token = row["instrument_token"]
            native = row["native_symbol"]
            if (not re.fullmatch(r"[1-9][0-9]{0,14}", token)
                    or not re.fullmatch(r"[A-Z0-9][A-Z0-9&_-]{0,42}", native)
                    or row["market"] != "india_equity"):
                raise ValueError
            if suffix == "NS":
                if (row["exchange"], row["series"], native) != ("NSE", "EQ", ticker + "-EQ"):
                    raise ValueError
            elif row["exchange"] != "BSE" or row["series"] not in {"A", "B"} or ticker not in {token, native}:
                raise ValueError
        if spot and rows:
            row = rows[0]
            native = query.replace("-", "/") if profile.connector == "binance" else query
            code = query.replace("-", "") if profile.connector == "binance" else query
            if (row["exchange"] != profile.connector.upper() or row["active"] is not True
                    or row["native_symbol"] != native or row["exchange_symbol"] != code
                    or [row["base"], row["quote"]] != query.split("-")):
                raise ValueError
        if (result["status"] != "ok" or result["profile_id"] != profile.id
                or result["environment"] != profile.environment or result["connector"] != profile.connector
                or result["query"] != query or not isinstance(rows, list) or len(rows) > 1
                or any(row["symbol"] != query for row in rows)):
            raise ValueError
    except Exception:
        raise ValueError("Public directory unavailable. Check connectivity and retry.") from None
    return result


def capability_evidence(profile_id: str | None = None) -> list[dict]:
    """Inspect declared operations separately for each built-in profile.

    Args:
        profile_id: Optional exact built-in profile identifier.

    Returns:
        Local callable names or remote tool mappings and the latest observed
        account/position read for enabled connections. No execution grants.
    """
    try:
        observations = _portfolio_observations()
        readable = True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error):
        observations = {}
        readable = False
    dependency = lru_cache(maxsize=None)(_dependency)
    public = _public_reads(dependency)
    failures = _public_failures(public, dependency)
    results = []
    for profile in BUILTIN_PROFILES:
        if profile_id is not None and profile.id != profile_id:
            continue
        setup = onboarding_for_profile(profile)
        execution_scope = {
            "binance": "recent_spot_pair", "upbit": "upbit_order_totals", "mt5": "mt5_pending_lots",
            "etoro": "etoro_closed_trades", "okx": "okx_recent_fills",
            "kis": "kis_order_totals",
            "trading212": "trading212_page",
            **{name: f"{name}_today" for name in ("dhan", "longbridge", "shoonya", "zerodha")
               if not profile.local_pending_orders},
            "toss": "toss_order_totals", "ibkr": "ibkr_session_fills",
            "openalgo": "openalgo_today",
            "tiger": "us_stock_limit_buys", "futu": "us_stock_limit_buys", "alpaca": "us_stock_limit_buys",
        }.get(profile.connector)
        cancel_receipt = {
            "tiger": "id", "futu": "order_id + trd_env", "okx": "ordId + sCode",
            "alpaca": "DELETE", "etoro": "DELETE", "kis": "ODNO + KRX_FWDG_ORD_ORGNO",
        }.get(profile.connector)
        secondary = public.get((profile.id, profile.connector, profile.environment, profile.transport,
                                "instruments.search", SECONDARY_LISTINGS.get(profile.connector))) if _directory(profile) else None
        operations = list(profile.capabilities)
        if ((not profile.local_orders or profile.local_pending_orders)
                and any(c.startswith("orders.place") for c in operations)
                and "orders.cancel" not in operations):
            operations.append("orders.cancel")
        periods = []
        if profile.readonly and "history.read" in profile.capabilities:
            key = (profile.id, profile.connector, profile.environment, profile.transport, "history.read")
            for period in _PERIODS.get(profile.connector, ()):
                if period != "1d":
                    failed = failures.get((*key, period))
                    periods.append({"period": period, "read": public.get((*key, period)),
                                    **({"failure": failed} if failed else {})})
        issues = defaultdict(list)
        for key, failure in failures.items():
            if key[0] == profile.id and (len(key) == 5 or key[4] == "instruments.search"):
                issues[key[4]].append(failure)
        policies = limit_policies(profile.connector, profile.environment)
        results.append({
            "profile_id": profile.id, "connector": profile.connector, "environment": profile.environment,
            "transport": profile.transport, "readonly": profile.readonly,
            "paper_reads_unverified": profile.paper_reads_unverified,
            "local_orders": profile.local_orders,
            "local_pending_orders": profile.local_pending_orders,
            "local_dependency": dependency(setup.dependency) if setup.dependency else None,
            "test_operation": setup.test_operation,
            "public_listing_example": _directory(profile),
            "operations": [
                {"name": op, "declared": op in profile.capabilities, "handler": _handler(profile, op),
                 "public_read": public.get((profile.id, profile.connector, profile.environment, profile.transport, op))
                 if profile.readonly and op in profile.capabilities else None,
                 **({"public_failures": issues[op]} if issues.get(op) else {}),
                 **({"history_periods": periods} if periods and op == "history.read" else {}),
                 **({"additional_public_reads": [secondary]} if secondary and op == "instruments.search" else {}),
                 **({"execution_scope": execution_scope} if execution_scope
                    and op == "orders.read" and op in profile.capabilities else {}),
                 **({"sell_scope": "covered_stock_limits"} if execution_scope == "us_stock_limit_buys"
                    and op == "orders.read" and op in profile.capabilities else {}),
                 **({"limit_time_in_force": list(policies)}
                    if policies and profile.transport == "broker_sdk" and not profile.readonly
                    and op in ("orders.place", "orders.place.requires_mandate") and op in profile.capabilities else {}),
                 **({"cancel_scope": "pending_only", "cancel_receipt": "TRADE_RETCODE_DONE + request.action + request.order"}
                    if op == "orders.cancel" and profile.connector == "mt5" and not profile.readonly else {}),
                 **({"cancel_scope": "request_only", "cancel_receipt": cancel_receipt}
                    if op == "orders.cancel" and cancel_receipt and not profile.readonly else {}),
                 "broker_verified": False} for op in operations
            ],
            "portfolio_readable": readable,
            "portfolio_reads": observations.get(profile.id, []),
        })
    return results
