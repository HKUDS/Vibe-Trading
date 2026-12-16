"""Bound read-only checks and a shared, non-sensitive status response."""

from __future__ import annotations

import inspect
from hashlib import sha256
from datetime import datetime, timezone
from typing import Any, Optional

from src.trading.profiles import BUILTIN_PROFILES, profile_by_id


class ConnectionChanged(RuntimeError):
    """The checked connection is no longer the selected local binding."""


def _verification_scope(profile_id: str) -> tuple:
    """Identify the effective route and local settings without opening the vault."""
    from src.config.accessor import env_config_generation
    from src.config.paths import get_runtime_root

    return (env_config_generation(), get_runtime_root().absolute(), *settings_file_scope(profile_id))


def _slot_generation(profile, info):
    """Keep rotations stable only where reads require an explicit account."""
    from src.trading.connections import requires_account_selection

    if requires_account_selection(profile):
        return ()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _oauth_scope(profile):
    """Bind remote reads to the configured server and local token collection generation."""
    from pathlib import Path
    from stat import S_ISREG

    from src.config.loader import load_agent_config
    from src.live.registry import _OAUTH_TOKEN_COLLECTION

    name = profile.config.get("server") or profile.connector
    server = (load_agent_config().mcp_servers or {}).get(name)
    directory = getattr(getattr(server, "auth", None), "cache_dir", None)
    if not directory:
        return ("oauth", name, "unconfigured")
    collection = Path(directory).expanduser().absolute() / _OAUTH_TOKEN_COLLECTION
    entries = []
    try:
        generation = collection.stat()
        for path in sorted(collection.iterdir()):
            if path.suffix == ".tmp":
                continue
            info = path.stat()
            if S_ISREG(info.st_mode):
                entries.append((path.name, generation.st_dev, generation.st_ino, *_slot_generation(profile, info)))
    except FileNotFoundError:
        # The collection or one of its entries disappeared during observation.
        entries = []
    except OSError:
        raise ValueError("Cannot inspect the OAuth cache. Check access and reconnect.") from None
    return ("oauth", str(server.url), getattr(server.auth, "client_id", None),
            getattr(server.auth, "client_metadata_url", None), str(collection), tuple(entries))


def settings_file_scope(profile_id: str, *, vault: bool = False) -> tuple:
    """Identify the local settings or the effective remote credential route.

    Args:
        profile_id: Registered connector profile.
        vault: Ignore settings files superseded by saved credentials.

    Returns:
        Path and file generation, or an empty tuple for fileless transports.
    """
    from src.trading.service import _sdk_module

    profile = profile_by_id(profile_id)
    prefix = ()
    if profile.transport == "broker_sdk" and profile.connector == "alpaca":
        # Pre-route bindings could have read through TAP even with a vault
        # entry. Require a fresh observation on both transports.
        route = _sdk_module(profile.connector).credential_route()
        prefix = ("alpaca", route)
        if route != "direct":
            return prefix
    if vault:
        # Old Longbridge snapshots could include a second copy of the
        # same grant under a different keyring entry.
        return ("longbridge", "vault-grant-v1") if profile.connector == "longbridge" else prefix
    if profile.transport == "remote_mcp":
        return _oauth_scope(profile)
    if profile.transport == "broker_sdk" and profile.connector in {"longbridge", "etoro"}:
        # Both readers can select a different account without a file edit.
        # Include the empty route too: pre-upgrade reads have unknown origin.
        import hashlib
        import json

        if profile.connector == "longbridge":
            from src.trading.connectors.longbridge.credentials import _environment_values
        else:
            from src.trading.connectors.etoro.client import _environment_values

        encoded = json.dumps(_environment_values(), sort_keys=True).encode()
        prefix = (profile.connector, hashlib.sha256(encoded).hexdigest())
    # Some SDKs re-export a config builder defined in a separate client module.
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import config_path as path_for
    elif profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        owner = inspect.getmodule(module.build_config)
        path_for = getattr(module, "config_path", None) or getattr(owner, "config_path", None)
    else:
        path_for = None
    if path_for is None:
        return ()
    path = path_for().absolute()
    try:
        info = path.stat()
    except FileNotFoundError:
        return prefix or (str(path), None)
    return (*prefix, str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def bound_check(check, profile_id, *, registry=None, **options):
    """Read one connector and reject a change of binding during the check.

    Args:
        check: Connector status reader.
        profile_id: Explicit profile or None for the default selection.
        registry: Optional connection store used for both binding observations.
        **options: Existing connector overrides including a named connection.

    Returns:
        Resolved profile and raw adapter diagnostics for local display or filtering.

    Raises:
        ConnectionChanged: The selected account, credentials or endpoint changed.
        ValueError: The profile does not own the requested connection.
    """
    identifier = options.get("connection_id")
    if identifier:
        from src.trading.connections import ConnectionStore

        registry = registry or ConnectionStore()
        before = registry.get(identifier)
        if before.credentials_pending:
            raise ConnectionChanged("Credential update incomplete. Save credentials again and retry.")
        if profile_id and profile_id != before.profile_id:
            raise ValueError("Select the profile belonging to this connection.")
        profile_id = before.profile_id
        options["connection_id"] = before.id
    profile = profile_by_id(profile_id)
    scope = _verification_scope(profile.id)
    report = check(profile.id, **options)
    try:
        unchanged = scope == _verification_scope(profile.id)
    except (OSError, ValueError, ImportError):
        unchanged = False
    if not unchanged:
        raise ConnectionChanged("Connector settings changed during verification. Refresh and retry.")
    if identifier:
        try:
            current = registry.get(before.id)
        except (ValueError, OSError, RuntimeError):
            current = None
        if current is None or current.credentials_pending or current.binding_key != before.binding_key:
            raise ConnectionChanged("Connection changed during verification. Refresh connections and retry.")
    return profile, report


_CREDENTIAL_SOURCES = frozenset({"environment", "runtime_file"})
_ENVIRONMENT_IDENTITIES = frozenset(
    {
        "config_declared",
        "config_declared_live",
        "config-declared",
        "header_flag",
        "host_separated",
        "read_only_no_runtime_discriminator",
        "simulated_locally",
        "path_separated_key_bound",
        "trd_env_acc_list",
    }
)
_CONNECTION_STATES = frozenset({
    "connected", "error", "not_configured", "ready", "setup_checked", "account_checked", "positions_checked",
    "sandbox_positions_checked",
})
_ERROR_CODES = frozenset(
    {
        "account_scope_mismatch",
        "authentication_failed",
        "broker_error",
        "credentials_conflict",
        "credentials_missing",
        "credentials_partial",
        "openalgo_mode_unconfirmed",
        "network_unreachable",
        "sdk_missing",
    }
)


def _closed_vocabulary(value: Any, allowed: frozenset[str]) -> Optional[str]:
    """Return a known diagnostic label, never arbitrary report-controlled text."""
    return value if type(value) is str and value in allowed else None


def _canonical_utc_timestamp(value: Any) -> Optional[str]:
    """Validate an ISO-8601 timestamp and emit one canonical UTC representation."""
    if type(value) is not str:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, ValueError):
        return None


def _matches_profile(profile, report):
    """Reject contradictory adapter markers even when dispatch stamps the requested profile."""
    paper = profile.environment == "paper"
    expected = {"profile_id": profile.id, "connector": profile.connector,
                "environment": profile.environment, "transport": profile.transport}
    if profile.config.get("profile"):
        expected["profile"] = profile.config["profile"]
    if not profile.paper_reads_unverified:
        expected["is_paper"] = paper
    if profile.connector == "alpaca":
        expected.update(is_demo=paper, is_testnet=paper)
    elif profile.connector == "okx":
        expected.update(is_demo=paper, flag="1" if paper else "0")
    elif profile.connector == "mt5":
        expected["is_demo"] = paper
    elif profile.connector == "binance":
        expected["is_testnet"] = paper
    elif profile.connector == "futu":
        expected["trd_env"] = "SIMULATE" if paper else "REAL"
    for section in (report, report.get("config"), report.get("account")):
        if not isinstance(section, dict):
            continue
        for key, value in expected.items():
            if key in section and (type(section[key]) is not type(value) or section[key] != value):
                return False
    return True


def _complete_read(item):
    """Check adapter control fields without interpreting order or account lifecycle status."""
    return (all(item.get(key, True) is True for key in ("ok", "success", "complete"))
            and not any(item.get(key) for key in (
                "error", "error_code", "errors", "partial", "truncated", "has_more", "hasMore",
                "next_cursor", "nextCursor", "next_page_token", "nextPageToken",
            )))


def _book_sections(payload, *, diagnostic=False):
    """Include scope markers carried by individual rows, even after pagination."""
    for section in (payload, payload.get("account")):
        if not isinstance(section, dict):
            continue
        yield section
        for key in ("positions", "balances", "orders", "open_orders", "executions", "fills", "trades", "assets", "details"):
            rows = section.get(key)
            if isinstance(rows, list):
                for row in rows:
                    # Diagnostic assets can be display labels. Actual account
                    # balances and pre-trade books must always be structured.
                    if diagnostic and key == "assets" and isinstance(row, str):
                        continue
                    yield row
                    if isinstance(row, dict):
                        for name in ("config", "account"):
                            if isinstance(row.get(name), dict):
                                yield row[name]


def consistent_account_read(profile, payload, *, diagnostic=False) -> bool:
    """Reject mixed scopes and partial results before exposing private rows.

    Args:
        profile: Requested read profile.
        payload: Unmodified adapter result.
        diagnostic: Only returning a redacted connection check.

    Returns:
        Whether all normalized account sections agree with the request.
    """
    if not isinstance(payload, dict) or not _matches_profile(profile, payload):
        return False
    if payload.get("status") != "ok":
        return True  # Preserve the adapter's own failure diagnostics.
    identity = {"futu": "acc_id", "alpaca": "account_number", "tiger": "account"}.get(profile.connector, "account_scope")
    bound = None

    def matches(item):
        nonlocal bound
        if not _complete_read(item) or not _matches_profile(profile, item):
            return False
        marker = item.get(identity)
        if marker is not None and not isinstance(marker, dict):
            if bound is None:
                bound = marker
            elif type(marker) is not type(bound) or marker != bound:
                return False
        return True

    return all(isinstance(section, dict) and matches(section) for section in _book_sections(payload, diagnostic=diagnostic))


def consistent_market_read(profile, payload) -> bool:
    """Check optional market-data markers before dispatch adds its own labels.

    Args:
        profile: Selected SDK profile.
        payload: Adapter response before enrichment.

    Returns:
        Whether the response and its individual rows agree with the profile.
    """
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return False

    def matches(item):
        return isinstance(item, dict) and _matches_profile(profile, item) and _complete_read(item)

    if not matches(payload) or ("quote" in payload and not matches(payload["quote"])):
        return False
    for key in ("bars", "instruments"):
        if key in payload and (not isinstance(payload[key], list) or not all(map(matches, payload[key]))):
            return False
    return True


def alpaca_account_digest(ref: str, *, paper: bool = False) -> str:
    """Bind evidence to one Alpaca environment without retaining the account number.

    Args:
        ref: Exact account number.
        paper: Use the separate namespace for the sandbox.

    Returns:
        Digest compatible with pending live actions.
    """
    environment = "paper" if paper else "live"
    return sha256(f"alpaca/{environment}/{ref}".encode()).hexdigest()


def consistent_live_scope(broker, payload, *, account_ref=None, write=False) -> bool:
    """Check optional SDK markers before normalization discards them.

    Args:
        broker: Expected connector.
        payload: Raw or normalized broker dictionary.
        account_ref: Bound identity, if available.
        write: Require a trading profile for any explicit profile markers.

    Returns:
        Whether all supplied markers agree with one live profile. The caller
        must still verify operation status and positive account evidence.
    """
    sections = list(_book_sections(payload))
    if not all(isinstance(item, dict) for item in sections):
        return False
    sections.extend(payload[key] for key in ("config", "order", "order_evidence")
                    if isinstance(payload.get(key), dict))
    if not any(profile.connector == broker and profile.environment == "live"
               and profile.transport == "broker_sdk" and (not write or profile.config.get("profile") == "live")
               and all(_matches_profile(profile, item) for item in sections)
               for profile in BUILTIN_PROFILES):
        return False
    for item in sections:
        if (not _complete_read(item)
                or any(item.get(key, False) is not False for key in ("is_demo", "is_paper", "is_testnet"))):
            return False
        if account_ref is None:
            continue
        if broker == "alpaca" and "account_digest" in item and item["account_digest"] != alpaca_account_digest(account_ref):
            return False
        if broker in ("alpaca", "tiger"):
            if (item.get("account_number", account_ref) != account_ref
                    or isinstance(item.get("account"), str) and item["account"] != account_ref):
                return False
        if broker in ("binance", "okx", "mt5") and item.get("account_scope", account_ref) != account_ref:
            return False
        if broker == "futu" and "acc_id" in item:
            if type(item["acc_id"]) is not int or str(item["acc_id"]) != account_ref:
                return False
    return True


def diagnostic_summary(profile, report) -> dict[str, Any]:
    """Keep only known diagnostic fields for the requested profile.

    Args:
        profile: Resolved trading profile.
        report: Untrusted connector status response.

    Returns:
        Status without account data, credentials or broker error text.
    """
    profile_id = profile.id
    if not isinstance(report, dict) or report.get("profile_id") != profile_id:
        report = {}
    # SDK health checks may contain account numbers, balances, private
    # gateway settings or raw API errors. Never cache or return those fields.
    sdk = report.get("sdk")
    flags = [value for value in (report.get("sdk_installed"), sdk.get("installed") if isinstance(sdk, dict) else None)
             if value is not None]
    installed = flags[0] if flags and all(value is flags[0] and type(value) is bool for value in flags) else None
    state = _closed_vocabulary(report.get("connection_state"), _CONNECTION_STATES)
    # Redaction must not erase a failure signal or resolve contradictory SDK flags.
    ok = (
        report.get("status") == "ok" and consistent_account_read(profile, report, diagnostic=True)
        and report.get("error_code") in (None, "") and report.get("error") in (None, "")
        and (report.get("connection_state") is None or state is not None)
        and (report.get("configured") is None or type(report["configured"]) is bool)
        and (not flags or installed is not None)
    )
    # These checks stop before login. Even an account-shaped payload cannot
    # establish a remote read or a successful connection.
    if profile.transport == "broker_sdk" and profile.connector in {"shoonya", "zerodha"}:
        ok = ok and state == "setup_checked" and installed is True
        if profile.connector == "zerodha":
            ok = ok and report.get("configured") is True
    positions_check = profile.transport == "broker_sdk" and profile.connector in {"mstock", "openalgo"}
    if state in {"positions_checked", "sandbox_positions_checked"} and not positions_check:
        ok = False
    if positions_check:
        # Both adapters check positions only. Verify the underlying scope before
        # redaction drops the mode and read flags from the public summary.
        sandbox = state == "sandbox_positions_checked"
        ok = ok and report.get("read_verified") is True and (state == "positions_checked" or sandbox)
        if profile.connector == "openalgo":
            ok = (ok and report.get("analyze_mode") is sandbox
                  and report.get("openalgo_mode") == ("analyze" if sandbox else "live"))
        else:
            ok = ok and not sandbox
    if state in {"account_checked", "connected"} and profile.transport == "broker_sdk":
        ok = ok and report.get("read_verified", True) is True
        if state == "account_checked" or "account" in report:
            account = report.get("account")
            ok = (ok and isinstance(account, dict) and bool(account)
                  and account.get("read_verified", True) is True
                  and account.get("status", "ok") == "ok" and account.get("error") in (None, "")
                  and account.get("error_code") in (None, ""))
    if state in {"not_configured", "error"} or installed is False:
        ok = False
    if profile.transport == "remote_mcp":
        ok = ok and report.get("oauth_token_present") is True and report.get("configured") is True
        state = None
    elif profile.transport == "local_tws" and ok:
        from src.trading.connectors.ibkr.local import matches_checked_account

        config = report.get("config")
        ok = (isinstance(config, dict) and config.get("profile") == profile.config["profile"]
              and matches_checked_account(report.get("account"), config["profile"], config.get("account")))
        state = "account_checked" if ok else "error"
    if report.get("configured") is False:
        ok, state = False, "not_configured"
    if not ok and state != "not_configured":
        state = "error"
    return {
        "status": "ok" if ok else "error",
        "profile_id": profile_id,
        "connector": profile.connector,
        "transport": profile.transport,
        "connection_state": state,
        "configured": report.get("configured") if type(report.get("configured")) is bool else None,
        "credential_source": _closed_vocabulary(report.get("credential_source"), _CREDENTIAL_SOURCES),
        "sdk_installed": installed if type(installed) is bool else None,
        "environment_identity": (
            _closed_vocabulary(report.get("environment_identity"), _ENVIRONMENT_IDENTITIES)
            or _closed_vocabulary(report.get("paper_guard"), _ENVIRONMENT_IDENTITIES)
        ),
        "error_code": _closed_vocabulary(report.get("error_code"), _ERROR_CODES)
        or ("sdk_missing" if installed is False else None),
        "last_checked_at": _canonical_utc_timestamp(report.get("last_checked_at"))
        or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def _gateway_override(profile, options):
    """An ad hoc gateway check cannot attest to the saved endpoint or account."""
    if profile.transport == "local_tws":
        keys = ("host", "port", "account", "client_id")
    elif profile.connector == "futu":
        keys = ("host", "port", "filter_trdmarket", "security_firm", "acc_id")
    else:
        return False
    return any(options.get(key) not in (None, "") for key in keys)


def check_summary(check, profile_id, *, registry=None, **options) -> dict[str, Any]:
    """Check the specified connection without disclosing raw diagnostics.

    Args:
        check: Read-only broker status function.
        profile_id: Requested profile identifier.
        registry: Optional local connection store.
        **options: Existing connector options.

    Returns:
        Diagnostic fields for the exact check, with no inferred order access.

    Raises:
        ConnectionChanged: The connection changed before publication.
    """
    profile, raw = bound_check(check, profile_id, registry=registry, **options)
    result = diagnostic_summary(profile, raw)
    result.update(environment=profile.environment, order_access_verified=False)
    identifier = options.get("connection_id")
    if _gateway_override(profile, options):
        result["check_scope"] = "override"
    elif identifier:
        result["connection_id"] = identifier.strip().lower()
    if profile.paper_reads_unverified:
        result["paper_reads_unverified"] = True
    if profile.transport == "remote_mcp":
        result["oauth_token_present"] = result["status"] == "ok"
    if result["status"] != "ok":
        result["error"] = (
            "Check the OpenAlgo analyzer mode and retry with the server mode unchanged."
            if result["error_code"] == "openalgo_mode_unconfirmed"
            else "Check the selected account, saved credentials and broker connection, then retry."
        )
    return result
