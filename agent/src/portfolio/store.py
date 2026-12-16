"""SQLite persistence for immutable portfolio snapshots and FX cache."""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

from src.config.paths import get_runtime_root
from src.research_lab.provenance import evidence_json
from src.portfolio.changes import account_balance, derived_balance_matches, position_receipt_matches, reporting_rate
from src.portfolio.compatibility import PORTFOLIO_VALUATION_VERSION, current_account_valuation, partial_valuation_basis
from src.portfolio.cash import historical_cash
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES, REFERENCE_SOURCE, reference_current
from src.portfolio.imports import aware_time
from src.portfolio.normalization import _number


def _login_key(binding, login):
    """Bind a login to one connection without persisting the broker identifier."""
    if isinstance(login, str) and login.strip():
        return sha256(f"{binding}:{login.strip()}".encode()).hexdigest()
    return None


def _scope_proof(snapshot_id, account, scope):
    """Tie the private overlap key to one public capture without revealing it."""
    identity = [snapshot_id, account["source_id"], account["binding_key"], account["observed_account_key"],
                account.get("broker"), account.get("environment"), scope]
    return sha256(json.dumps(identity).encode()).hexdigest()


def checked_account_scope(snapshot_id, account, row):
    """Cross-check a live account against its separately saved login receipt.

    Args:
        snapshot_id: Snapshot containing the account.
        account: Unique source row from the snapshot.
        row: Matching database record for this snapshot and source, if any.

    Returns:
        Local fingerprint, or None for snapshots predating both records.

    Raises:
        ValueError: A record is missing or conflicts with the account.
    """
    if row is None and "shadow_scope_proof" not in account:
        return None
    if (row is None or account.get("status") != "ok"
            or account.get("binding_key") != row["binding"]
            or account.get("observed_account_key") != row["observed"]
            or not isinstance(row["scope"], str) or len(row["scope"]) != 64
            or any(c not in "0123456789abcdef" for c in row["scope"])
            or account.get("shadow_scope_proof") != _scope_proof(snapshot_id, account, row["scope"])):
        raise ValueError("refresh_selected_portfolio_source")
    return row["scope"]


def needs_observed_account(profile_id: str | None) -> bool:
    """Identify profiles whose reads must establish a specific broker account.

    Args:
        profile_id: Stored or active connector profile.

    Returns:
        Whether the profile uses account identity for historical authorization.
    """
    from src.trading.profiles import BUILTIN_PROFILES

    return any(p.id == profile_id and p.readonly and (
        p.connector in {"longbridge", "futu", "tiger", "alpaca", "trading212", "kis", "upbit", "mt5", "okx", "binance", "etoro", "toss"} or p.transport == "local_tws"
    ) for p in BUILTIN_PROFILES)


def requires_login_evidence(row):
    """Check the account or grant boundary for a saved observation.

    Args:
        row: Stored account observation.

    Returns:
        Whether history must match the newest login or Longbridge grant.
    """
    # Injected Longbridge readers can operate without the native token worker.
    if row.get("profile_id") == "longbridge-live-sdk-readonly" and row.get("read_origin") == "injected":
        return bool(_login_evidence(row))
    return needs_observed_account(row.get("profile_id"))


def _connection_identity(row):
    """Scope even a failed reading to its original connector and valuation settings."""
    return tuple(row.get(key) for key in (
        "source_id", "source_kind", "binding_key", "profile_id", "broker",
        "environment", "include_cash", "read_origin",
    ))


def _account_identity(row):
    """Keep per-account and combined curves on the same read provenance."""
    return _connection_identity(row), row.get("observed_account_key")


def _login_evidence(account):
    """A summary can disprove continuity even when no usable valuation exists."""
    return account.get("observed_account_key") or account.get("summary_login_key")


def _login_changes(accounts, logins):
    """Identify observed login switches, even on incomplete refreshes."""
    changed = set()
    for account in accounts:
        key = account.get("source_id")
        observed = _login_evidence(account)
        if key in logins and (account.get("error_code") == "AccountIdentityConflict"
                              or (observed and observed != logins[key])):
            changed.add(key)
    return changed


def _duplicate_sources(accounts: list[dict[str, Any]]) -> set[str]:
    """Detect conflicting observations before indexing by connection ID."""
    seen = set()
    duplicates = set()
    for account in accounts:
        source = account.get("source_id")
        if source and source in seen:
            duplicates.add(source)
        seen.add(source)
    return duplicates


def _capture(row):
    """Reject payloads whose claimed identity or time differs from the stored capture."""
    try:
        payload = evidence_json(row["payload"])
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("snapshot_id") != row["id"] or payload.get("created_at") != row["created_at"]:
        return None
    fx = payload.get("fx") or {}
    if (fx.get("source") == REFERENCE_SOURCE and fx.get("stale") is False
            and not reference_current(fx.get("as_of"), fx.get("fetched_at"))):
        fx["stale"] = True
    return payload


def _current_snapshot(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Read a stored observation only when every account valuation is compatible."""
    if row is None:
        return None
    return _compatible_snapshot(_capture(row))


def _reconciled_capture(payload, accounts):
    """Rebuild the included balance and verify lot ownership even on partial reads."""
    try:
        complete = payload["complete"]
        if type(complete) is not bool:
            return False
        total = Decimal(0)
        lots = defaultdict(list)
        for lot in payload.get("positions", []):
            lots[lot["source_id"]].append(lot)
        # Early empty snapshots only recorded a zero envelope.
        empty_legacy = ("valuation" not in payload and not lots and all("total_usd" not in a for a in accounts))
        for account in accounts:
            rows = lots.pop(account.get("source_id"), [])
            if account.get("status") == "error":
                if complete or rows or account.get("total_usd") is not None:
                    return False
                continue
            if account.get("status") != "ok":
                return False
            if not empty_legacy:
                total += Decimal(str(account["total_usd"]))
            if ("valuation" in payload or "priced_position_count" in account) and not position_receipt_matches(account, rows):
                return False
        return not lots and total.is_finite() and Decimal(str(_number(total))) == Decimal(str(payload["totals"]["usd"]))
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return False


def _compatible_snapshot(payload: dict[str, Any] | None, *, accounts_only=False) -> dict[str, Any] | None:
    if payload is None:
        return None
    accounts = payload.get("accounts", [])
    environments = {row.get("environment") for row in accounts}
    if "paper" in environments and len(environments) > 1:
        return None
    if _duplicate_sources(accounts):
        return None
    # Older snapshots could count the same grant twice, including through
    # TWS and MCP together. Preserve them only in the unfiltered archive.
    ibkr = [a.get("profile_id") for a in accounts if a.get("status") == "ok" and a.get("broker") == "ibkr"]
    if len(ibkr) > 1 and "ibkr-live-official-mcp-readonly" in ibkr:
        return None
    if not all(current_account_valuation(a) for a in accounts):
        return None
    if accounts_only:
        # The account view checks each balance independently after authorization.
        # A broken derived value must not suppress unrelated accounts.
        return payload
    if payload.get("valuation_version") == PORTFOLIO_VALUATION_VERSION and not _reconciled_capture(payload, accounts):
        return None
    for account in accounts:
        if account.get("status") != "ok":
            continue
        # A partial refresh must still show the actual unpriced lots for diagnosis.
        if (payload.get("complete") is False and account.get("broker") == "binance"
                and account.get("unpriced_position_count")):
            continue
        if not derived_balance_matches(payload, account):
            return None
    return payload


# Snapshots are appended under the refresh lock. Use commit order for
# identity and adjacency, never the workstation clock.
_PRECEDING = """SELECT id, created_at, payload FROM portfolio_snapshots WHERE complete=1
                AND rowid < (SELECT rowid FROM portfolio_snapshots WHERE id=?)
                ORDER BY rowid DESC LIMIT 1"""


def _timeline(rows):
    """Walk backwards only as far as the last clock rollback."""
    newer = None
    for row in rows:
        try:
            instant = aware_time(row["created_at"])
        except (ValueError, OverflowError):
            break
        if newer is not None and instant > newer:
            break
        yield row
        newer = instant


def weight_fingerprint(start: dict, end: dict) -> str:
    """Bind both observations to a compact local inbox key.

    Args:
        start: Opening snapshot.
        end: Closing snapshot.

    Returns:
        Prefix of the canonical pair digest.
    """
    pair = json.dumps([start, end], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(pair.encode()).hexdigest()[:32]


def archived_weight_status(
    identifier: str, fingerprint: str, *, reproduce: Callable[[dict, dict], bool] | None = None,
) -> str:
    """Compare local files only, without opening a connector or initializing a store.

    Args:
        identifier: Closing snapshot identifier from a verified inbox receipt.
        fingerprint: Expected digest of both snapshots.
        reproduce: Optional local observation check on the same verified pair.

    Returns:
        Historical pair integrity under the current valuation contract, without account access.
    """
    path = get_runtime_root() / "portfolio" / "portfolio.sqlite3"
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return "unavailable"
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            end = _current_snapshot(db.execute(
                "SELECT id, created_at, payload FROM portfolio_snapshots WHERE id=? AND complete=1", (identifier,)
            ).fetchone())
            if not end or end.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
                return "unavailable"
            start = _current_snapshot(db.execute(_PRECEDING, (identifier,)).fetchone())
            if not start or start.get("valuation_version") != PORTFOLIO_VALUATION_VERSION:
                return "unavailable"
            if weight_fingerprint(start, end) != fingerprint:
                return "changed"
            if reproduce is not None and not reproduce(start, end):
                return "changed"
            return "matches"
    except (sqlite3.Error, OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError):
        return "unavailable"


def _derived_totals_are_complete(payload: dict[str, Any]) -> bool:
    """Reject snapshots whose derived Binance total omitted an unpriced asset."""
    for account in payload.get("accounts", []):
        if account.get("broker") != "binance":
            continue
        unpriced_count = account.get("unpriced_position_count")
        if unpriced_count is not None:
            if int(unpriced_count or 0) > 0:
                return False
            continue
        # Compatibility for snapshots written before account-level counts were
        # stored: only Binance positions affect a derived account total.
        if any(
            row.get("broker") == "binance" and not row.get("priced")
            for row in payload.get("positions", [])
        ):
            return False
    return True


class RefreshInProgress(RuntimeError):
    """Another process or thread is collecting this portfolio."""


class PortfolioStore:
    """SQLite-backed history of immutable portfolio snapshots plus an FX cache."""

    def __init__(self, path: Path | None = None) -> None:
        """Open (and create when missing) the snapshot database.

        Args:
            path: Database file path. Defaults to
                ``portfolio/portfolio.sqlite3`` under the runtime root
                (``~/.vibe-trading``).
        """
        self.path = path or (get_runtime_root() / "portfolio" / "portfolio.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_schema(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS portfolio_report_scopes (
                    snapshot_id TEXT PRIMARY KEY, bindings TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    complete INTEGER NOT NULL,
                    total_usd TEXT NOT NULL,
                    total_cny TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_portfolio_snapshots_created
                    ON portfolio_snapshots(created_at DESC);
                CREATE TABLE IF NOT EXISTS portfolio_scope_secret (
                    id INTEGER PRIMARY KEY CHECK (id = 1), salt BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_shadow_scopes (
                    snapshot_id TEXT NOT NULL REFERENCES portfolio_snapshots(id),
                    source_id TEXT NOT NULL, binding TEXT NOT NULL, observed TEXT NOT NULL, scope TEXT NOT NULL,
                    PRIMARY KEY(snapshot_id, source_id)
                );
                CREATE TABLE IF NOT EXISTS portfolio_fx_quotes (
                    id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_fx_cache (
                    base TEXT NOT NULL,
                    quote TEXT NOT NULL,
                    rate TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (base, quote)
                );
                """)

    @contextmanager
    def refresh_lock(self):
        """Exclude competing refreshes without blocking snapshot readers.

        Raises:
            RefreshInProgress: If this portfolio is already being refreshed.
        """
        # A separate SQLite file releases the lock on process exit and keeps
        # the snapshot database available during slow connector requests.
        path = self.path.resolve()
        with closing(sqlite3.connect(path.with_name(path.name + ".refresh.lock"), timeout=0)) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                raise RefreshInProgress("Portfolio refresh already running. Reload when it finishes.") from exc
            yield

    def save_snapshot(self, payload: dict[str, Any], *, observed_logins: dict[str, str] | None = None) -> None:
        """Append one immutable snapshot.

        Args:
            payload: The full snapshot envelope produced by
                :meth:`src.portfolio.service.PortfolioService.refresh`.
            observed_logins: Ephemeral broker identities for private Shadow deduplication.
        """
        totals = payload["totals"]
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            scopes = []
            if observed_logins:
                db.execute("INSERT OR IGNORE INTO portfolio_scope_secret VALUES(1,?)", (secrets.token_bytes(32),))
                salt = db.execute("SELECT salt FROM portfolio_scope_secret WHERE id=1").fetchone()[0]
                for row in payload["accounts"]:
                    login = observed_logins.get(row["source_id"])
                    if not login or row["status"] != "ok" or row["environment"] != "live" or row["read_origin"] != "connector":
                        continue
                    observed = _login_key(row["binding_key"], login)
                    if not observed or observed != row["observed_account_key"]:
                        raise ValueError("refresh_selected_portfolio_source")
                    identity = json.dumps([row["broker"], row["environment"], login]).encode()
                    scope = hmac.new(salt, identity, sha256).hexdigest()
                    row["shadow_scope_proof"] = _scope_proof(payload["snapshot_id"], row, scope)
                    scopes.append((payload["snapshot_id"], row["source_id"], row["binding_key"], observed, scope))

            db.execute(
                """
                INSERT INTO portfolio_snapshots
                    (id, created_at, complete, total_usd, total_cny, payload)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["snapshot_id"],
                    payload["created_at"],
                    int(payload["complete"]),
                    str(totals["usd"]),
                    str(totals["cny"]),
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            )

            db.executemany("INSERT INTO portfolio_shadow_scopes VALUES(?,?,?,?,?)", scopes)

    def shadow_scope(self, snapshot: dict, source: str) -> str | None:
        """Get a private overlap key after authorizing a snapshot by ID.

        Args:
            snapshot: Visible snapshot returned by the Portfolio service.
            source: Selected connection in that snapshot.

        Returns:
            Database-local account fingerprint or None for an older observation.

        Raises:
            ValueError: The stored identity disagrees with the selected observation.
        """
        with closing(self._connect()) as db:
            row = db.execute("SELECT binding,observed,scope FROM portfolio_shadow_scopes "
                             "WHERE snapshot_id=? AND source_id=?", (snapshot["snapshot_id"], source)).fetchone()
        accounts = [a for a in snapshot["accounts"] if a.get("source_id") == source]
        if len(accounts) != 1:
            raise ValueError("refresh_selected_portfolio_source")
        return checked_account_scope(snapshot["snapshot_id"], accounts[0], row)

    def report_scope(self, snapshot_id: str):
        """Look up the private binding record without adding it to the payload.

        Args:
            snapshot_id: Persisted snapshot identifier.

        Returns:
            Source digests or None for legacy snapshots.
        """
        with self._connect() as db:
            row = db.execute("SELECT bindings FROM portfolio_report_scopes WHERE snapshot_id=?",
                             (snapshot_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def bind_legacy(self, snapshot: dict, bindings: dict[str, str], *, previous: dict | None = None) -> None:
        """Attach owner-confirmed bindings once, without rewriting a snapshot.

        Args:
            snapshot: Immutable snapshot confirmed by the owner.
            bindings: Confirmed source identities.
            previous: Exact verified pre-upgrade scope, if one was stored.

        Raises:
            ValueError: The snapshot changed or already has a binding.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            key = snapshot["snapshot_id"]
            row = db.execute("SELECT id,created_at,payload FROM portfolio_snapshots WHERE id=?", (key,)).fetchone()
            if row is None or _capture(row) != snapshot:
                raise ValueError("Snapshot changed during confirmation.")
            stored = db.execute("SELECT bindings FROM portfolio_report_scopes WHERE snapshot_id=?", (key,)).fetchone()
            if stored is None and previous is None:
                db.execute("INSERT INTO portfolio_report_scopes VALUES (?, ?)", (key, json.dumps(bindings)))
            elif stored and previous and json.loads(stored[0]) == previous and previous != bindings:
                db.execute("UPDATE portfolio_report_scopes SET bindings=? WHERE snapshot_id=?",
                           (json.dumps(bindings), key))
            else:
                raise ValueError("This snapshot's binding changed during confirmation.")

    def latest(self, *, complete_only: bool = False) -> dict[str, Any] | None:
        """Return the most recent stored snapshot.

        Args:
            complete_only: Restrict the lookup to snapshots in which every
                enabled source refreshed successfully.

        Returns:
            The snapshot envelope, or ``None`` when nothing matches.
        """
        return self._latest(complete_only=complete_only)

    def _latest(self, *, complete_only=False, accounts_only=False):
        where = "WHERE complete = 1" if complete_only else ""
        limit = 2000 if complete_only else 1
        with self._connect() as db:
            rows = db.execute(
                f"SELECT id, created_at, payload FROM portfolio_snapshots {where} ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        for row in rows:
            payload = _compatible_snapshot(_capture(row), accounts_only=accounts_only)
            if payload is None:
                continue
            if not complete_only or _derived_totals_are_complete(payload):
                return payload
        return None

    def get(self, snapshot_id: str, *, before_id: str | None = None) -> dict[str, Any] | None:
        """Return one immutable snapshot by id.

        Args:
            snapshot_id: Exact persisted snapshot identifier.
            before_id: For comparisons, require a capture before this endpoint.

        Returns:
            The stored snapshot envelope, or None when the id is absent.
        """
        return self._get(snapshot_id, before_id=before_id)

    def _get(self, snapshot_id, *, before_id=None, accounts_only=False):
        with self._connect() as db:
            row = db.execute(
                """SELECT id, created_at, payload FROM portfolio_snapshots WHERE id = ?
                   AND (? IS NULL OR rowid < (SELECT rowid FROM portfolio_snapshots WHERE id=?))""",
                (str(snapshot_id), before_id, before_id),
            ).fetchone()
        return _compatible_snapshot(_capture(row), accounts_only=accounts_only) if row else None

    def account_capture(self, snapshot_id: str | None) -> dict[str, Any] | None:
        """Read independent accounts without relying on the combined amount.

        Args:
            snapshot_id: Exact capture or None for the latest observation.

        Returns:
            Account evidence for the account overview only. The service must
            verify active grants and login continuity before exposing it.
        """
        if snapshot_id is None:
            return self._latest(accounts_only=True)
        return self._get(snapshot_id, accounts_only=True)

    def report_candidates(self):
        """Read current snapshots in one pass, including partial valuations.

        Yields:
            Compatible captures within the current observed login boundary.
            The service must still check active source bindings and grants.
        """
        latest, blocked = {}, set()
        with closing(self._connect()) as db:
            for row in db.execute("SELECT id, created_at, payload FROM portfolio_snapshots ORDER BY rowid DESC"):
                capture = _capture(row)
                if capture is None:
                    raise ValueError("Inconsistent portfolio history")
                accounts = capture.get("accounts", [])
                blocked.update(_duplicate_sources(accounts))
                for account in accounts:
                    source = account.get("source_id")
                    current = latest.setdefault(source, account)
                    login = _login_evidence(account)
                    if (account.get("error_code") == "AccountIdentityConflict"
                            or (login and login != current.get("observed_account_key"))):
                        blocked.add(source)
                if not _compatible_snapshot(capture):
                    continue
                # Apply the same newest-login and intervening-switch checks as
                # matches_observed_accounts without rescanning history per row.
                for account in accounts:
                    if not requires_login_evidence(account):
                        continue
                    source = account.get("source_id")
                    current = latest[source]
                    if (source in blocked or current.get("status") != "ok"
                            or not current.get("observed_account_key")
                            or _account_identity(current) != _account_identity(account)):
                        break
                else:
                    yield capture

    def matches_observed_accounts(self, snapshot: dict[str, Any]) -> bool:
        """Check the latest identity and every intervening observed login.

        Args:
            snapshot: Pinned valuation or candidate history point.

        Returns:
            False when a gateway login changed or its identity cannot be confirmed.
            The latest attempt counts even when another source failed valuation.
        """
        pending = {a["source_id"]: a for a in snapshot["accounts"] if requires_login_evidence(a)}
        if not pending:
            return True
        logins = {source: account.get("observed_account_key") for source, account in pending.items()}
        with self._connect() as db:
            rows = db.execute(
                """SELECT id, created_at, payload FROM portfolio_snapshots
                   WHERE rowid >= (SELECT rowid FROM portfolio_snapshots WHERE id=?)
                   ORDER BY rowid DESC""", (snapshot["snapshot_id"],)
            )
            for row in rows:
                captured = _capture(row)
                if captured is None:
                    return False
                latest = captured.get("accounts", [])
                # Partial refreshes can establish a switch even if the same
                # login later returns. A transient outage alone is not a switch.
                if _duplicate_sources(latest).intersection(logins) or _login_changes(latest, logins):
                    return False
                for current in latest:
                    previous = pending.pop(current.get("source_id"), None)
                    if previous is None:
                        continue
                    # An old valuation cannot supply a curve point (_current_snapshot),
                    # but its login still determines which earlier points are visible.
                    if (
                        current.get("status") != "ok"
                        or not current.get("observed_account_key")
                        or _account_identity(current) != _account_identity(previous)
                    ):
                        return False
                if row["id"] == snapshot["snapshot_id"]:
                    return not pending
        return False

    def preceding(self, snapshot: dict[str, Any]) -> dict[str, Any] | None:
        """Read the preceding complete observation without decoding the full history.

        Args:
            snapshot: Persisted ending observation with a snapshot ID.

        Returns:
            The immediately preceding complete observation, if available.
            Callers must verify its scope before using it.
        """
        with self._connect() as db:
            row = db.execute(
                _PRECEDING, (snapshot["snapshot_id"],)
            ).fetchone()
        start = _current_snapshot(row)
        if start and not self.matches_observed_accounts(start):
            return None
        return start

    def account_history(self, snapshot: dict[str, Any], limit: int) -> dict[str, list[dict]]:
        """Read independent USD observations through an authorized snapshot.

        Args:
            snapshot: Authorized endpoint whose bindings and valuation rules must match.
            limit: Number of recent observations to inspect, including failures.

        Returns:
            Chronological balances by source, with gaps for unusable readings.
        """

        allowed = {a["source_id"]: _account_identity(a) for a in snapshot["accounts"]
                   if a.get("source_id") and (a.get("binding_key") or a.get("source_kind") == "extraetf")}
        logins = {key: login for key, (_, login) in allowed.items() if login}
        result = {key: [] for key in allowed}
        if not allowed:
            return result
        with self._connect() as db:
            records = db.execute(
                """SELECT id, created_at, payload FROM portfolio_snapshots
                   WHERE rowid <= (SELECT rowid FROM portfolio_snapshots WHERE id=?)
                   ORDER BY rowid DESC LIMIT ?""",
                (snapshot["snapshot_id"], limit),
            )
            for record in _timeline(records):
                payload = _capture(record)
                if payload is None:
                    break
                for key in _login_changes(payload["accounts"], logins) | _duplicate_sources(payload["accounts"]):
                    allowed.pop(key, None)
                if not allowed:
                    break
                if payload.get("valuation_version") != snapshot["valuation_version"]:
                    continue
                for account in payload["accounts"]:
                    key = account.get("source_id")
                    if key not in allowed:
                        continue
                    if _account_identity(account) != allowed[key]:
                        # A failed read has no authenticated identity. Preserve
                        # only its date, never a balance from a different login.
                        if account.get("status") == "error" and _connection_identity(account) == allowed[key][0]:
                            result[key].append({"at": record["created_at"], "nav": None})
                        continue
                    valid = current_account_valuation(account) and (payload.get("fx") or {}).get("stale") is False
                    nav = account_balance(payload, account) if valid else None
                    point = {"at": record["created_at"], "nav": nav}
                    basis = partial_valuation_basis(account.get("broker", ""), account.get("include_cash", True))
                    if basis:
                        field = "invested" if basis == "holdings_only" else "included_value"
                        point = {"at": record["created_at"], "nav": None, field: nav}
                    elif nav is not None and account.get("broker") not in {"mt5", "etoro"}:
                        point.update(historical_cash(account.get("cash_usd"), "USD", (account, payload["fx"])))
                    result[key].append(point)
        for points in result.values():
            points.reverse()
        return result

    def history(
        self,
        limit: int = 180,
        *,
        complete_only: bool = True,
        valuation_version: int | None = None,
        sources: dict[str, bool] | None = None,
        bindings: dict[str, str] | None = None,
        profiles: dict[str, str] | None = None,
        allow_recovered: Callable | None = None,
    ) -> list[dict[str, Any]]:
        """Return snapshot totals over time, oldest first.

        Args:
            limit: Maximum number of snapshots to read, clamped to 1..2000.
            complete_only: Restrict the series to snapshots in which every
                enabled source refreshed successfully. Charting a mix of
                complete and partial snapshots would draw a value drop that
                never happened.
            allow_recovered: Verify a legacy observation against its separate binding record.
            bindings: Expected connection fingerprints by source id.
            profiles: Active broker profile ids by source id.
            sources: Enabled source ids mapped to their cash inclusion setting.
            valuation_version: Restrict the series to snapshots produced by
                one valuation methodology. Legacy rows are retained but cannot
                create false changes beside a newer methodology.

        Returns:
            One row per snapshot with id, timestamp, completeness and totals.
        """
        row_limit = max(1, min(int(limit), 2000))
        # A partial refresh can still prove a login switch for a healthy source.
        where = "WHERE complete = 1" if complete_only and sources is None else ""
        with self._connect() as db:
            rows = db.execute(
                f"""
                SELECT id, created_at, complete, total_usd, total_cny, payload
                FROM portfolio_snapshots
                {where}
                ORDER BY rowid DESC LIMIT ?
                """,
                (2000 if valuation_version is not None or complete_only or sources is not None else row_limit,),
            ).fetchall()
        history = []
        latest_accounts = None
        logins = {}
        # Only an unscoped archive query may enumerate older valuation contracts.
        archive = valuation_version is None and sources is None and bindings is None
        for row in rows if archive else _timeline(rows):
            try:
                payload = evidence_json(row["payload"]) if archive else _capture(row)
            except (ValueError, TypeError, RecursionError):
                continue
            if payload is None:
                if logins:
                    break
                continue
            if logins:
                captured = payload.get("accounts", [])
                if _duplicate_sources(captured).intersection(logins) or _login_changes(captured, logins):
                    break
            if not archive and _compatible_snapshot(payload) is None:
                continue
            if complete_only and not row["complete"]:
                continue
            if valuation_version is not None or complete_only:
                if valuation_version is not None and payload.get("valuation_version") != valuation_version:
                    continue
                if complete_only and not _derived_totals_are_complete(payload):
                    continue
            if sources is not None:
                accounts = payload.get("accounts", [])
                environments = {a.get("environment") for a in accounts}
                if profiles is not None and any(
                    a.get("profile_id") != profiles.get(a.get("source_id")) for a in accounts
                ):
                    continue
                if bindings is not None and any(
                    a.get("binding_key") != bindings.get(a.get("source_id")) for a in accounts
                ):
                    if allow_recovered is None or not allow_recovered(payload):
                        continue
                observed = {
                    account.get("source_id") or account.get("broker"): account.get("include_cash", True)
                    for account in accounts
                }
                if not sources or observed != sources or len(accounts) != len(sources):
                    continue
                # Do not join two broker logins or pre-identity snapshots on one curve.
                current = {
                    a.get("source_id") or a.get("broker"): _account_identity(a) for a in accounts
                }
                if latest_accounts is None:
                    if not self.matches_observed_accounts(payload):
                        break
                    latest_accounts = current
                    logins = {key: login for key, (_, login) in current.items() if login}
                elif current != latest_accounts:
                    break
            fx = payload.get("fx") or {}
            # Account totals themselves can contain FX conversions. Do not
            # revalue stale observations, even for the USD display.
            if sources is not None:
                totals = payload.get("totals") or {}
                if (payload.get("complete") is not True or any(a.get("status") != "ok" for a in accounts)
                        or any(str(totals.get(code)) != row["total_" + code] for code in ("usd", "cny"))):
                    continue
            gap = sources is not None and fx.get("stale") is not False
            rates = fx.get("rates") or {}
            converted = {}
            cny = None if gap else row["total_cny"]
            if sources is not None and not gap:
                try:
                    reporting_rate(payload, "CNY")
                except ValueError:
                    cny = None
            for code in (() if gap else DISPLAY_RATE_CURRENCIES):
                if code in ("USD", "CNY"):
                    continue
                try:
                    if sources is None:
                        raw = fx.get("usd_hkd", rates.get(code)) if code == "HKD" else rates.get(code)
                        if raw is None:
                            continue
                        rate = Decimal(str(raw))
                    else:
                        if not isinstance(rates, dict) or code not in rates:
                            continue
                        rate = reporting_rate(payload, code)
                    usd = Decimal(row["total_usd"])
                    if rate.is_finite() and rate > 0 and usd.is_finite():
                        converted[code] = str(usd * rate)
                except (InvalidOperation, ValueError, TypeError):
                    continue  # Leave the gap in this currency's series.
            history.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "complete": row["complete"],
                    "total_usd": None if gap else row["total_usd"],
                    "total_cny": cny,
                    **({
                        "fx_stale": gap,
                        "fx_as_of": fx.get("as_of"),
                        "includes_test_data": any(a.get("read_origin") == "injected" for a in accounts),
                        "environments": sorted(e for e in environments if e in ("paper", "live", "import")),
                        "partial_valuation": any(partial_valuation_basis(
                            a.get("broker", ""), a.get("include_cash", True)
                        ) for a in accounts),
                    } if sources is not None else {}),
                    "total_hkd": converted.get("HKD"),
                    "total_eur": converted.get("EUR"),
                    "converted_totals": converted,
                }
            )
            if len(history) >= row_limit:
                break
        return list(reversed(history))

    def latest_successful_source(self, source_id: str, *, summary_key: str | None = None) -> dict[str, Any] | None:
        """Return the newest successfully read payload for one configured source.

        Only accounts with status ``ok`` qualify, so a run of failed refreshes
        keeps pointing back at the original successful observation and its real
        ``last_success_at`` timestamp. The payload is used to report *when* a
        failed source was last healthy; it is never added back into a snapshot's
        totals.

        Args:
            source_id: The configured source id (the local connection id).
            summary_key: Optional login digest from the current incomplete refresh.

        Returns:
            A dict with ``created_at``, ``account`` and ``positions`` for the
            newest successful observation, or ``None`` if there is none.
        """
        with self._connect() as db:
            rows = db.execute("""
                SELECT id, created_at, payload
                FROM portfolio_snapshots
                ORDER BY rowid DESC LIMIT 2000
                """).fetchall()
        for row in rows:
            payload = _capture(row)
            if payload is None:
                return None
            accounts = payload.get("accounts", [])
            if source_id in _duplicate_sources(accounts):
                return None
            account = next((a for a in accounts if (a.get("source_id") or a.get("broker")) == source_id), None)
            if account is None:
                continue
            login = _login_evidence(account)
            if (account.get("error_code") == "AccountIdentityConflict"
                    or (summary_key and login and login != summary_key)):
                return None
            summary_key = summary_key or login
            if (payload.get("valuation_version") != PORTFOLIO_VALUATION_VERSION
                    or account.get("status") != "ok" or not current_account_valuation(account)):
                continue
            if summary_key and account.get("observed_account_key") != summary_key:
                return None
            return {
                "created_at": row["created_at"],
                "account": account,
                "positions": [
                    item
                    for item in payload.get("positions", [])
                    if (item.get("source_id") or item.get("broker")) == source_id
                ],
            }
        return None

    def save_fx(self, base: str, quote: str, rate: str, fetched_at: str) -> None:
        """Cache one FX rate so a later outage still has a usable number.

        Args:
            base: Base currency code, e.g. ``USD``.
            quote: Quote currency code, e.g. ``CNY``.
            rate: The rate, stored as text to avoid binary float drift.
            fetched_at: ISO-8601 timestamp of the successful fetch.
        """
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO portfolio_fx_cache (base, quote, rate, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(base, quote) DO UPDATE SET
                    rate = excluded.rate, fetched_at = excluded.fetched_at
                """,
                (base, quote, rate, fetched_at),
            )

    def load_fx(self, base: str, quote: str) -> tuple[str, str] | None:
        """Read the last cached rate for one currency pair.

        Args:
            base: Base currency code, e.g. ``USD``.
            quote: Quote currency code, e.g. ``CNY``.

        Returns:
            ``(rate, fetched_at)`` or ``None`` when the pair was never cached.
        """
        with self._connect() as db:
            row = db.execute(
                "SELECT rate, fetched_at FROM portfolio_fx_cache WHERE base = ? AND quote = ?",
                (base, quote),
            ).fetchone()
        return (str(row["rate"]), str(row["fetched_at"])) if row else None


    def save_fx_quote(self, payload: dict[str, Any]) -> None:
        """Atomically cache a whole observation, preserving its rate date."""
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO portfolio_fx_quotes VALUES (1, ?)", (json.dumps(payload),))

    def load_fx_quote(self) -> dict[str, Any] | None:
        """Read one complete cached observation, never a mixture of rate dates."""
        with self._connect() as db:
            row = db.execute("SELECT payload FROM portfolio_fx_quotes WHERE id = 1").fetchone()
        return evidence_json(row[0]) if row else None
