"""Connector-first trading operations used by CLI, MCP, and agent tools."""

from __future__ import annotations

import math
import sys
from typing import Any

from src.trading.order_terms import order_terms_error
from src.data_gateway.reads import managed_reader
from src.trading.profiles import BUILTIN_PROFILES, list_profiles, profile_by_id
from src.trading.types import TradingProfile

RUNNER_CAPABILITY = "runner.manage.requires_mandate"

#: Only built-in broker SDK profiles select an SDK module. Operator-installed
#: read-only plugins enter through their own transport.
_SDK_CONNECTORS = frozenset(
    profile.connector for profile in BUILTIN_PROFILES if profile.transport == "broker_sdk"
)


def _sdk_module(connector: str):
    """Import the SDK connector module for a ``broker_sdk`` connector key."""
    import importlib

    if connector not in _SDK_CONNECTORS:
        raise ValueError(f"no SDK connector module for '{connector}'")
    return importlib.import_module(f"src.trading.connectors.{connector}.sdk")


#: Where each SDK connector declares which keys a per-call override may set.
#: Two spellings exist (Longbridge calls its narrower set an *overlay*); a
#: module declaring neither gets an EMPTY allowlist, so a connector added
#: without one drops every override rather than passing them all through.
_OVERRIDE_ALLOWLIST_ATTRS = ("_OVERRIDE_KEYS", "_OVERLAY_KEYS")


def _allowed_override_keys(module: Any) -> frozenset[str]:
    """Return the keys ``module`` permits a caller-supplied override to set.

    Args:
        module: A ``src.trading.connectors.<name>.sdk`` module.

    Returns:
        The connector's declared allowlist, or an empty set when it declares
        none (fail closed).
    """
    # Some connectors (etoro, mt5) only re-export ``build_config`` into their
    # ``sdk`` module, leaving the allowlist beside the definition. Follow the
    # function to its defining module before giving up.
    candidates = [module]
    builder = getattr(module, "build_config", None)
    defining = sys.modules.get(getattr(builder, "__module__", ""))
    if defining is not None and defining is not module:
        candidates.append(defining)
    for candidate in candidates:
        for attr in _OVERRIDE_ALLOWLIST_ATTRS:
            keys = getattr(candidate, attr, None)
            if keys:
                return frozenset(str(key) for key in keys)
    return frozenset()


def _sdk_config(
    profile: TradingProfile,
    module: Any,
    overrides: dict[str, Any],
) -> Any:
    """Build an SDK config, preferring one connection's OS-vault credentials.

    A connection-scoped call never receives raw credentials from MCP or Web
    request arguments.  When the vault has a credential set it must contain
    every required field and it replaces the legacy connector JSON. Only
    connections without an explicit vault binding can use legacy fallback.
    """
    from src.trading.connections import (
        ConnectionStore,
        credential_field_catalog,
        credential_fields,
    )
    from src.trading.credentials import KeyringNotInstalled

    options = dict(overrides or {})
    # A caller may select a registered profile, never replace its environment
    # after dispatch has chosen the Paper path or the live mandate gate.
    for key in ("profile", "environment"):
        value = options.pop(key, None)
        expected = profile.environment if key == "environment" else profile.config.get("profile")
        if value not in (None, "", expected):
            raise ValueError("SDK environment override refused. Select the matching connector profile.")
    connection_id = str(options.pop("connection_id", "") or "").strip().lower()
    if not connection_id:
        return module.build_config(profile.config, options)

    store = ConnectionStore()
    connection = store.get(connection_id)
    if connection.profile_id != profile.id:
        raise ValueError("local connection profile does not match the requested SDK profile")

    if profile.connector == "futu" and connection.endpoint is not None:
        options = {**connection.endpoint, **{key: value for key, value in options.items() if value not in (None, "")}}

    if profile.connector == "futu" and connection.account_ref:
        # An explicitly selected account belongs to the saved OpenD endpoint.
        # Do not let an individual read silently redirect that binding.
        bound = module.build_config(profile.config, connection.endpoint or {})
        for key in ("host", "port", "filter_trdmarket", "security_firm", "acc_id"):
            expected = connection.account_ref if key == "acc_id" else getattr(bound, key)
            if options.get(key) not in (None, "") and str(options[key]) != str(expected):
                raise ValueError("Futu account binding mismatch. Update the saved connection first.")
        options["acc_id"] = connection.account_ref

    fields = credential_fields(profile.id)
    direct_secret_fields = set(fields).intersection(options)
    if direct_secret_fields:
        raise ValueError("connection-scoped credentials must come from the OS credential vault")
    if connection.credentials_pending:
        raise ValueError("Credential update incomplete. Save the connection credentials again.")
    if profile.connector == "alpaca" and connection.vault_bound:
        from src.trading import tap_forward

        if tap_forward.tap_enabled():
            raise ValueError(module.TAP_VAULT_CONFLICT)
    binding = connection.binding_key
    try:
        credentials = store.credentials.load(connection.id, fields) if fields else {}
    except KeyringNotInstalled:
        # A base install can still use an unbound legacy connector file.
        credentials = {}
    except Exception:
        # Legacy vault entries predate binding revisions. A failed lookup
        # cannot establish absence and must never switch to a file account.
        raise ValueError("Cannot read saved credentials. Unlock the vault and retry.") from None
    if store.get(connection.id).binding_key != binding:
        raise ValueError("Connection changed. Retry the read.")
    if not credentials:
        if connection.vault_bound or connection.credentials_partial:
            raise ValueError("Saved credentials unavailable. Unlock the vault or save credentials again.")
        return module.build_config(profile.config, options)

    required = {str(field["name"]) for field in credential_field_catalog(profile.id) if field.get("required", True)}
    missing = sorted(required.difference(credentials))
    if missing:
        raise ValueError("OS credential vault entry is incomplete; missing " + ", ".join(missing))

    # Resolve only the config class through the connector's existing builder,
    # then construct a fresh instance so credentials cannot be mixed with a
    # different account's legacy JSON file.
    #
    # Per-call overrides must still pass the connector's own allowlist. Every
    # SDK connector deliberately narrows what a caller may override — OKX and
    # Binance both exclude ``readonly`` and ``timeout``; Longbridge's overlay
    # is ``profile``/``region`` only, precisely so a caller "cannot mix or
    # bypass the shared resolver".
    # ``build_config`` applies that filter; constructing from a raw merged
    # mapping would not, and ``overrides`` is the one part of this payload that
    # reaches us from an MCP tool argument or a REST body.
    allowed = _allowed_override_keys(module)
    clean = {key: value for key, value in options.items() if key in allowed and value not in (None, "")}
    payload = {**dict(profile.config), **credentials, **clean}
    if profile.connector == "longbridge":
        payload["_credential_source"] = "keyring"
    if profile.connector == "alpaca":
        # Legacy vault entries can predate the explicit binding revision.
        # Keep the source on the config through the actual adapter call.
        return module.VaultAlpacaConfig.from_mapping(payload)
    config_type = type(module.build_config(profile.config, clean))
    return config_type.from_mapping(payload)


def _local_plugin_call(
    profile: TradingProfile,
    operation: str,
    overrides: dict[str, Any],
    *args: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    """Call a read operation on a user-installed local connector adapter."""
    from src.trading.connections import ConnectionStore, credential_fields
    from src.trading.local_plugins import load_adapter, plugin_by_profile_id

    store = ConnectionStore()
    connection_id = str(overrides.get("connection_id") or "").strip().lower()
    if not connection_id:
        # CLI/agent flows do not carry a connection id; when the operator has
        # installed exactly one connection for this profile, use it. Explicit
        # ids (Web UI) always win.
        candidates = [row for row in store.list() if row.profile_id == profile.id]
        if len(candidates) == 1:
            connection_id = candidates[0].id
    if not connection_id:
        raise ValueError("local connector plugins require a connection_id")
    connection = store.get(connection_id)
    if connection.profile_id != profile.id:
        raise ValueError("local connection profile does not match the requested plugin")
    plugin = plugin_by_profile_id(profile.id)
    adapter = load_adapter(plugin)
    function = getattr(adapter, operation, None)
    if not callable(function):
        return _unsupported(profile, operation)
    if connection.credentials_pending:
        raise ValueError("Credential update incomplete. Save the connection credentials again.")
    credentials = store.credentials.load(connection.id, credential_fields(profile.id))
    if store.get(connection.id).binding_key != connection.binding_key:
        raise ValueError("Connection changed. Retry the read.")
    if (connection.vault_bound or connection.credentials_partial) and not credentials:
        raise ValueError("Saved credentials unavailable. Unlock the vault or save credentials again.")
    return function(
        *args,
        credentials=credentials,
        config=dict(profile.config),
        **kwargs,
    )


def check_connection(profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Check a connector profile without mutating broker state."""
    profile = profile_by_id(profile_id)
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import check_local_status

        cfg = _ibkr_config(profile, overrides)
        return _with_account_read(profile, check_local_status(cfg))

    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        report = module.check_status(_sdk_config(profile, module, overrides))
        return _with_account_read(profile, report)

    if profile.transport == "local_plugin":
        report = _local_plugin_call(profile, "check_status", overrides)
        return _with_account_read(profile, report)

    return _remote_status(profile)


def _read_profile(profile_id, overrides):
    """Use the named connection's profile before consulting the default."""
    identifier = _clean(overrides.get("connection_id"))
    if identifier and not profile_id:
        from src.trading.connections import ConnectionStore

        profile_id = ConnectionStore().get(identifier).profile_id
    return profile_by_id(profile_id)


def _remote_account_read(profile, operation, overrides):
    """Bind named remote reads and every follow-up page to the saved account."""
    from src.trading.connections import ConnectionStore, requires_account_selection

    identifier = _clean(overrides.get("connection_id"))
    if not identifier:
        selected = requires_account_selection(profile)
        if selected:
            from src.trading.connections import validate_account_ref

            if f"{operation}.read" not in profile.capabilities:
                return _unsupported(profile, f"{operation}.read")
            refs = set()
            for key in ("account", "account_number"):
                value = overrides.get(key)
                if value not in (None, ""):
                    if not isinstance(value, str):
                        raise ValueError("Specify the account as text.")
                    refs.add(validate_account_ref(value))
            if len(refs) > 1:
                raise ValueError("Conflicting account selections. Specify one account.")
            arguments = {"account_number": refs.pop()} if refs else {}
        else:
            arguments = _account_arg(overrides)
        return _call_remote(profile, operation, arguments,
                            interactive_oauth=not selected and bool(overrides.get("interactive_oauth", True)))
    store = ConnectionStore()
    connection = store.get(identifier)
    if connection.profile_id != profile.id or connection.credentials_pending:
        raise ValueError("Check the saved connection profile and credentials before reading.")
    if f"{operation}.read" not in profile.capabilities:
        raise ValueError("Read unavailable on the selected connection profile.")
    arguments = _account_arg(overrides)
    if requires_account_selection(profile):
        if not connection.account_ref:
            raise ValueError("Select an account for this connection before reading.")
        if any(overrides.get(key) not in (None, "", connection.account_ref) for key in ("account", "account_number")):
            raise ValueError("Account mismatch. Select the intended account on the saved connection.")
        arguments = {"account_number": connection.account_ref}
    binding = connection.binding_key

    def check_binding():
        if store.get(identifier).binding_key != binding:
            raise ValueError("Connection changed. Refresh the account selection and retry.")

    result = _call_remote(profile, operation, arguments, interactive_oauth=False, check_binding=check_binding)
    check_binding()
    return result


def get_account(profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Read account summary for a connector profile."""
    profile = _read_profile(profile_id, overrides)
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import get_account_snapshot

        return _with_account_read(profile, get_account_snapshot(_ibkr_config(profile, overrides)))
    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        return _with_account_read(profile, module.get_account_snapshot(_sdk_config(profile, module, overrides)))
    if profile.transport == "local_plugin":
        return _with_account_read(
            profile,
            _local_plugin_call(profile, "get_account_snapshot", overrides),
        )
    return _remote_account_read(profile, "account", overrides)


def get_accounts(profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """List the broker accounts a remote MCP profile can be scoped to.

    Only remote MCP connectors whose account-scoped reads take an account
    (Robinhood) map this operation; every other profile reports it unsupported.

    Args:
        profile_id: Connector profile to read through.
        **overrides: ``interactive_oauth=False`` keeps an expired grant from
            opening a browser.

    Returns:
        The remote envelope; a mapped connector adds an ``accounts`` list.
    """
    profile = profile_by_id(profile_id)
    if profile.transport != "remote_mcp":
        return _unsupported(profile, "accounts.read")
    return _call_remote(
        profile,
        "accounts",
        {},
        interactive_oauth=bool(overrides.get("interactive_oauth", True)),
    )


def get_positions(profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Read positions for a connector profile."""
    profile = _read_profile(profile_id, overrides)
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import get_positions as _get_positions

        return _with_account_read(profile, _get_positions(_ibkr_config(profile, overrides)))
    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        return _with_account_read(profile, module.get_positions(_sdk_config(profile, module, overrides)))
    if profile.transport == "local_plugin":
        return _with_account_read(
            profile,
            _local_plugin_call(profile, "get_positions", overrides),
        )
    return _remote_account_read(profile, "positions", overrides)


def get_open_orders(
    profile_id: str | None = None,
    *,
    include_executions: bool = False,
    execution_cursor: str | None = None,
    symbol: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Read open orders for a connector profile."""
    profile = _read_profile(profile_id, overrides)
    if execution_cursor is not None and (profile.connector != "trading212" or not include_executions):
        raise ValueError("Use execution_cursor only with Trading 212 and include_executions.")
    if symbol is not None and profile.connector != "binance":
        raise ValueError("Order filtering by symbol is available for Binance spot only.")
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import get_open_orders as _get_open_orders

        return _with_account_read(
            profile,
            _get_open_orders(_ibkr_config(profile, overrides), include_executions=include_executions),
        )
    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        config = _sdk_config(profile, module, overrides)
        if profile.local_pending_orders:
            return _with_profile(profile, module.simulated_orders(config, include_executions=include_executions))
        filters = {"symbol": symbol} if symbol is not None else {}
        if execution_cursor is not None:
            filters["execution_cursor"] = execution_cursor
        return _with_account_read(profile, module.get_open_orders(config, include_executions=include_executions, **filters))
    if profile.transport == "local_plugin":
        return _with_account_read(
            profile,
            _local_plugin_call(
                profile,
                "get_open_orders",
                overrides,
                include_executions=include_executions,
            ),
        )
    return _remote_account_read(profile, "orders", overrides)


@managed_reader
def get_quote(
    symbol: str,
    profile_id: str | None = None,
    *,
    exchange: str = "SMART",
    currency: str = "USD",
    sec_type: str = "STK",
    **overrides: Any,
) -> dict[str, Any]:
    """Read a quote for a connector profile.

    Args:
        symbol: Instrument symbol to quote.
        profile_id: Connector profile to read through.
        exchange: IBKR exchange, ignored off the local TWS transport.
        currency: Quote currency, ignored off the local TWS transport.
        sec_type: IBKR security type, ignored off the local TWS transport.
        **overrides: ``interactive_oauth=False`` keeps an expired grant from
            opening a browser, matching the other remote MCP reads.
    """
    profile = profile_by_id(profile_id)
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import get_quote as _get_quote

        return _with_profile(
            profile,
            _get_quote(
                symbol,
                config=_ibkr_config(profile, overrides),
                exchange=exchange,
                currency=currency,
                sec_type=sec_type,
            ),
        )
    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        return _with_market_profile(profile, module.get_quote(symbol, config=_sdk_config(profile, module, overrides)))
    if profile.transport == "local_plugin":
        return _with_profile(
            profile,
            _local_plugin_call(profile, "get_quote", overrides, symbol),
        )
    return _call_remote(
        profile,
        "quote",
        {"symbols": [symbol], "symbol": symbol},
        interactive_oauth=bool(overrides.get("interactive_oauth", True)),
    )


@managed_reader
def search_instruments(
    query: str,
    profile_id: str | None = None,
    *,
    limit: int = 10,
    mode: str = "auto",
    instrument_type_id: int | None = None,
    include_rates: bool = False,
    public_only: bool = False,
    **overrides: Any,
) -> dict[str, Any]:
    """Search the selected connector's own tradable-instrument universe."""
    profile = profile_by_id(profile_id)
    if profile.connector == "okx" or public_only:
        if (profile.connector not in {"binance", "okx"} or profile.transport != "broker_sdk"
                or not profile.readonly or "instruments.search" not in profile.capabilities
                or overrides or mode != "auto" or include_rates or instrument_type_id is not None):
            raise ValueError("Select a read-only spot profile without overrides.")
        module = _sdk_module(profile.connector)
        config_type = module.OKXConfig if profile.connector == "okx" else module.BinanceConfig
        cfg = config_type.from_mapping({"profile": profile.config["profile"]})
        return _with_market_profile(profile, module.search_instruments(query, config=cfg, limit=limit))
    if profile.connector in {"dhan", "upbit", "shoonya", "kis", "zerodha", "mstock"} and profile.transport == "broker_sdk":
        # These directories bypass private configuration and broker login.
        if profile.connector in {"shoonya", "kis", "zerodha", "mstock"} and (not profile.readonly or "instruments.search" not in profile.capabilities):
            raise ValueError("Select a read-only directory profile.")
        if overrides or mode != "auto" or include_rates or instrument_type_id is not None:
            query_kind = {"upbit": "KRW-BTC", "kis": "a six-digit .KS or .KQ listing"}.get(
                profile.connector, "an exact .NS or .BO listing")
            return {"status": "error", "error": f"Use {query_kind} without overrides", "instruments": []}
        module = _sdk_module(profile.connector)
        return _with_market_profile(profile, module.search_instruments(query, limit=limit))
    if profile.connector == "binance" and profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        return _with_market_profile(
            profile,
            module.search_instruments(
                query,
                config=_sdk_config(profile, module, overrides),
                limit=limit,
            ),
        )
    if profile.connector == "mt5" and profile.transport == "broker_sdk":
        if "terminal_path" in overrides:
            return {"status": "error", "error": "MT5 search uses the configured terminal path", "instruments": []}
        module = _sdk_module(profile.connector)
        return _with_market_profile(
            profile,
            module.search_instruments(
                query,
                config=_sdk_config(profile, module, overrides),
                limit=limit,
            ),
        )
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "instruments.search")
    module = _sdk_module(profile.connector)
    return _with_profile(
        profile,
        module.search_instruments(
            query,
            _sdk_config(profile, module, overrides),
            limit=limit,
            mode=mode,
            instrument_type_id=instrument_type_id,
            include_rates=include_rates,
        ),
    )


@managed_reader
def get_history(
    symbol: str,
    profile_id: str | None = None,
    *,
    exchange: str = "SMART",
    currency: str = "USD",
    sec_type: str = "STK",
    duration: str = "30 D",
    bar_size: str = "1 day",
    what_to_show: str = "TRADES",
    use_rth: bool = True,
    period: str = "1d",
    limit: int = 90,
    **overrides: Any,
) -> dict[str, Any]:
    """Read historical bars for a connector profile.

    ``duration``/``bar_size``/``what_to_show``/``use_rth`` are the IBKR
    (``local_tws``) vocabulary. ``period`` (e.g. ``1m``/``5m``/``1h``/``1d``)
    and ``limit`` are the generic vocabulary every ``broker_sdk`` connector
    understands and maps to its own SDK tokens.
    """
    profile = profile_by_id(profile_id)
    if profile.transport == "local_tws":
        from src.trading.connectors.ibkr.local import get_historical_bars

        return _with_profile(
            profile,
            get_historical_bars(
                symbol,
                config=_ibkr_config(profile, overrides),
                exchange=exchange,
                currency=currency,
                sec_type=sec_type,
                duration=duration,
                bar_size=bar_size,
                what_to_show=what_to_show,
                use_rth=use_rth,
            ),
        )
    if profile.transport == "broker_sdk":
        module = _sdk_module(profile.connector)
        return _with_market_profile(
            profile,
            module.get_historical_bars(
                symbol,
                config=_sdk_config(profile, module, overrides),
                period=period,
                limit=limit,
            ),
        )
    if profile.transport == "local_plugin":
        return _with_profile(
            profile,
            _local_plugin_call(
                profile,
                "get_historical_bars",
                overrides,
                symbol,
                period=period,
                limit=limit,
            ),
        )
    return _unsupported(profile, "history.read")


# ---------------------------------------------------------------------------
# Extended read-only data: rehab, capital flow, history deals, earnings
# calendar, financials, and account cash flow. These unlock fundamental
# analysis, attribution, and shadow-account workflows for connectors that
# expose them. Other SDK connectors fall back to a clean "unsupported"
# response when the corresponding SDK function is absent.
# ---------------------------------------------------------------------------


@managed_reader
def get_rehab(symbol: str, profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Dividend / split adjustment factors for ``symbol``."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "rehab.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_rehab", None)
    if fn is None:
        return _unsupported(profile, "rehab.read")
    return _with_profile(
        profile,
        fn(symbol, config=_sdk_config(profile, module, overrides)),
    )


@managed_reader
def get_capital_flow(
    symbol: str,
    profile_id: str | None = None,
    *,
    period_type: str = "INTRADAY",
    **overrides: Any,
) -> dict[str, Any]:
    """Historical main-flow time series for ``symbol``."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "capital_flow.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_capital_flow", None)
    if fn is None:
        return _unsupported(profile, "capital_flow.read")
    return _with_profile(
        profile,
        fn(
            symbol,
            config=_sdk_config(profile, module, overrides),
            period_type=period_type,
        ),
    )


@managed_reader
def get_capital_distribution(symbol: str, profile_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """Latest capital in-flow vs out-flow snapshot for ``symbol``."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "capital_distribution.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_capital_distribution", None)
    if fn is None:
        return _unsupported(profile, "capital_distribution.read")
    return _with_profile(
        profile,
        fn(symbol, config=_sdk_config(profile, module, overrides)),
    )


def get_history_deals(
    start: str,
    end: str,
    profile_id: str | None = None,
    *,
    code: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Historical FILL records for shadow-account analysis."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "history_deals.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_history_deals", None)
    if fn is None:
        return _unsupported(profile, "history_deals.read")
    return _with_profile(
        profile,
        fn(
            start,
            end,
            config=_sdk_config(profile, module, overrides),
            code=code,
        ),
    )


def get_acc_cash_flow(
    clearing_date: str,
    profile_id: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Account cash-flow movements for ``clearing_date`` (YYYY-MM-DD)."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "acc_cash_flow.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_acc_cash_flow", None)
    if fn is None:
        return _unsupported(profile, "acc_cash_flow.read")
    return _with_profile(
        profile,
        fn(
            clearing_date,
            config=_sdk_config(profile, module, overrides),
        ),
    )


@managed_reader
def get_financials(
    symbol: str,
    profile_id: str | None = None,
    *,
    statement_type: str = "INCOME",
    num: int = 20,
    **overrides: Any,
) -> dict[str, Any]:
    """Financial statements (income / balance / cash flow) for ``symbol``."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "financials.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_financials", None)
    if fn is None:
        return _unsupported(profile, "financials.read")
    return _with_profile(
        profile,
        fn(
            symbol,
            config=_sdk_config(profile, module, overrides),
            statement_type=statement_type,
            num=num,
        ),
    )


@managed_reader
def get_earnings_calendar(
    profile_id: str | None = None,
    *,
    market: str = "US",
    begin_date: str = "",
    end_date: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Upcoming earnings calendar for ``market`` (US / HK)."""
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "earnings_calendar.read")
    module = _sdk_module(profile.connector)
    fn = getattr(module, "get_earnings_calendar", None)
    if fn is None:
        return _unsupported(profile, "earnings_calendar.read")
    return _with_profile(
        profile,
        fn(
            config=_sdk_config(profile, module, overrides),
            market=market,
            begin_date=begin_date,
            end_date=end_date,
        ),
    )


# ---------------------------------------------------------------------------
# End extended read-only data section.
# ---------------------------------------------------------------------------


#: Connector → (instrument type, fixed asset class | None). ``None`` asset class
#: means "infer from the symbol's market" (multi-market equity connectors).
#: ``mt5`` is deliberately absent: its symbols split into forex pairs vs CFDs,
#: so classification is per-symbol via ``classify_mt5_symbol`` (see
#: ``_order_classification``).
_CONNECTOR_INSTRUMENT = {
    "okx": ("crypto", "crypto"),
    "binance": ("crypto", "crypto"),
    "alpaca": ("equity", "us_equity"),
    "tiger": ("equity", None),
    "longbridge": ("equity", None),
    "futu": ("equity", None),
    "trading212": ("equity", None),
    "etoro": ("equity", None),
}


def _order_classification(connector: str, symbol: str):
    """Return ``(InstrumentType, AssetClass | None)`` for an order's mandate gate.

    Crypto connectors are unambiguous; multi-market equity connectors infer the
    asset class from the symbol's market tag (``.HK``/``HK.`` → HK, ``.US``/``US.``
    → US, ``.SH``/``.SZ``/``CN.`` → A-share). When the market cannot be inferred
    the asset class is ``None`` and the gate falls back to the US default — which
    only ever DENIES (never silently widens) when the user's mandate permits a
    non-US class, so the unknown case is fail-safe.
    """
    from src.live.mandate.model import AssetClass, InstrumentType

    if connector == "mt5":
        from src.trading.connectors.mt5.symbols import classify_mt5_symbol

        # Forex pairs → (FOREX, FOREX); metals/indices/anything else → (CFD,
        # None), which the mandate admits only via an explicit "cfd" allowance.
        return classify_mt5_symbol(symbol)

    instrument_name, asset_name = _CONNECTOR_INSTRUMENT.get(connector, ("equity", None))
    instrument = InstrumentType(instrument_name)
    if asset_name is not None:
        return instrument, AssetClass(asset_name)

    token = (symbol or "").strip().upper()
    if token.startswith("HK.") or token.endswith(".HK"):
        return instrument, AssetClass.HK_EQUITY
    if token.startswith("US.") or token.endswith(".US"):
        return instrument, AssetClass.US_EQUITY
    if token.startswith(("CN.", "SH.", "SZ.")) or token.endswith((".SH", ".SS", ".SZ")):
        return instrument, AssetClass.CN_EQUITY
    return instrument, None


def _write_config(profile, module, overrides):
    """Bind dispatch to the actual resolved environment before any broker write."""
    config = _sdk_config(profile, module, overrides)
    if getattr(config, "environment", None) != profile.environment:
        raise ValueError("SDK environment mismatch. Check the selected profile and account configuration.")
    return config


def place_order(
    symbol: str,
    profile_id: str | None = None,
    *,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Place an order via a connector profile.

    Paper profiles use a broker sandbox or a local simulation. Live
    profiles route through the direct-SDK mandate gate (mandate + kill switch +
    fail-closed pre-trade checks + audit) before any order reaches the broker.
    Only ``broker_sdk`` connectors are supported here; Robinhood keeps its MCP
    gate and IBKR stays read-only.
    """
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "orders.place")
    if profile.readonly:
        return _unsupported(profile, "orders.place")

    module = _sdk_module(profile.connector)
    config = _write_config(profile, module, overrides)
    place_kwargs = {
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "notional": notional,
        "order_type": order_type,
        "limit_price": limit_price,
        "time_in_force": time_in_force,
    }

    if profile.environment == "paper":
        error = order_terms_error(profile.connector, "paper", order_type, limit_price, time_in_force)
        if error:
            return _with_profile(profile, {"status": "error", "error": error})
        return _with_profile(profile, module.place_order(config, **place_kwargs))

    # Live: pre-trade mandate gate.
    from src.live.enforcement import OrderIntent
    from src.live.sdk_order_gate import execute_live_order

    instrument_type, asset_class = _order_classification(profile.connector, symbol)
    intent = OrderIntent(
        symbol=str(symbol or "").strip().upper(),
        side=str(side or "").strip().lower(),
        notional_usd=float(notional) if notional is not None else None,
        quantity=float(quantity) if quantity is not None else None,
        instrument_type=instrument_type,
        asset_class=asset_class,
        limit_price=float(limit_price) if limit_price is not None else None,
    )
    result = execute_live_order(
        broker=profile.connector,
        connector_module=module,
        config=config,
        intent=intent,
        place_kwargs=place_kwargs,
        session_id=session_id,
    )
    return _with_profile(profile, result)


def cancel_order(
    order_id: str,
    profile_id: str | None = None,
    *,
    symbol: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Cancel an order via a connector profile.

    Cancelling is risk-reducing, so it is not blocked by the mandate or the kill
    switch (a halt should still let the user cancel resting orders). But a live
    cancel IS a live action, so it is written to the audit ledger — every live
    action must be logged (Red Lines).
    """
    profile = profile_by_id(profile_id)
    if profile.transport != "broker_sdk":
        return _unsupported(profile, "orders.cancel")
    if profile.readonly:
        return _unsupported(profile, "orders.cancel")
    module = _sdk_module(profile.connector)
    config = _write_config(profile, module, overrides)
    if profile.environment == "live":
        from src.live.sdk_order_gate import execute_live_action

        result = execute_live_action(
            broker=profile.connector,
            connector_module=module,
            config=config,
            remote_tool="cancel_order",
            risk_reducing=True,
            intent=None,
            execute_fn=lambda bound: module.cancel_order(bound, order_id, symbol=symbol),
            audit_request={"order_id": order_id, "symbol": symbol},
            session_id=session_id,
            audit_kind="order_cancelled",
        )
    else:
        result = module.cancel_order(config, order_id, symbol=symbol)
    return _with_profile(profile, result)


def _unsupported_etoro(profile: TradingProfile, capability: str) -> dict[str, Any]:
    return _unsupported(profile, capability)


def _route_sdk_write(
    profile: TradingProfile,
    *,
    remote_tool: str,
    risk_reducing: bool,
    intent: Any | None,
    audit_request: dict[str, Any],
    execute: Any,
    overrides: dict[str, Any],
    unsupported_capability: str,
    structural_reason: str | None = None,
) -> dict[str, Any]:
    if profile.transport != "broker_sdk":
        return _unsupported(profile, unsupported_capability)
    if profile.readonly:
        return _unsupported(profile, unsupported_capability)
    module = _sdk_module(profile.connector)
    config = _write_config(profile, module, overrides)
    if profile.environment == "paper":
        return _with_profile(profile, execute(config))
    from src.live.sdk_order_gate import execute_live_action

    return _with_profile(
        profile,
        execute_live_action(
            broker=profile.connector,
            connector_module=module,
            config=config,
            remote_tool=remote_tool,
            risk_reducing=risk_reducing,
            intent=intent,
            execute_fn=lambda: execute(config),
            audit_request=audit_request,
            session_id=str(overrides.get("session_id") or ""),
            structural_reason=structural_reason,
        ),
    )


def _etoro_error(message: str) -> dict[str, Any]:
    """Return a connector-shaped fail-closed error before any broker write."""
    return {"status": "error", "error": message}


def _etoro_copy_unavailable_on_paper(profile: TradingProfile) -> dict[str, Any] | None:
    if profile.environment != "paper":
        return None
    from src.trading.connectors.etoro.copy_trading import COPY_TRADING_PAPER_UNSUPPORTED

    return _with_profile(
        profile,
        {
            "status": "error",
            "error": COPY_TRADING_PAPER_UNSUPPORTED,
            "error_code": "copy_unavailable_on_paper",
        },
    )


def _close_etoro_position(
    module: Any,
    config: Any,
    *,
    position_id: str | int,
    instrument_id: int | None,
    units_to_close: float | None,
    request_id: str | None,
) -> dict[str, Any]:
    """Resolve and validate an eToro position before a full or partial close."""
    from src.trading.connectors.etoro.trading import _positive_id

    live = config.environment == "live"
    if live:
        from src.live.mandate.sdk_accounts import consistent_live_read, etoro_live_ref
        from src.live.mandate.store import load_mandate
        from src.trading.connectors.etoro.sdk import _account_scope

        original = load_mandate("etoro")
    requested = _positive_id(position_id)
    if requested is None:
        return _etoro_error("Provide a positive eToro position ID.")
    try:
        snapshot = module.get_positions(config)
    except Exception:
        return _etoro_error("Could not verify open positions. Refresh the selected eToro account.")
    if not isinstance(snapshot, dict) or snapshot.get("status") != "ok":
        return _etoro_error("Could not verify open positions. Refresh the selected eToro account.")
    rows = snapshot.get("positions")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return _etoro_error("Could not verify open positions. Refresh the selected eToro account.")
    matches = [row for row in rows if _positive_id(row.get("position_id")) == requested]
    if len(matches) != 1:
        return _etoro_error("Expected one matching eToro position. Refresh the account before closing.")
    position = matches[0]
    resolved_instrument_id = _positive_id(position.get("instrument_id"))
    if resolved_instrument_id is None or (instrument_id is not None and _positive_id(instrument_id) != resolved_instrument_id):
        return _etoro_error("Check the instrument ID against the open position.")
    raw = position.get("raw", {})
    if not isinstance(raw, dict) or any(
        _positive_id(raw[key]) != expected
        for expected, keys in ((requested, ("positionID", "positionId")),
                               (resolved_instrument_id, ("instrumentID", "instrumentId")))
        for key in keys if key in raw
    ):
        return _etoro_error("Conflicting position identity. Refresh the eToro account.")
    if "amountInUnits" in raw and "units" in raw and raw["amountInUnits"] != raw["units"]:
        return _etoro_error("Conflicting position units. Refresh the eToro account.")
    clean_units = None
    if units_to_close is not None:
        if isinstance(units_to_close, bool) or isinstance(position.get("units"), bool):
            return _etoro_error("Check the requested and open position units.")
        try:
            clean_units = float(units_to_close)
            open_units = abs(float(position.get("units")))
        except (TypeError, ValueError, OverflowError):
            return _etoro_error("position units or units_to_close are invalid")
        if not math.isfinite(clean_units) or clean_units <= 0:
            return _etoro_error("units_to_close must be a finite positive number")
        if not math.isfinite(open_units) or open_units <= 0:
            return _etoro_error("open position units are unavailable (fail-closed)")
        if clean_units > open_units:
            return _etoro_error(f"units_to_close ({clean_units}) exceeds open position units ({open_units})")

    if live:
        # A halt must still permit reducing risk. Check the actual account
        # after reading positions, without requiring a current trading permit.
        try:
            cid = etoro_live_ref(module.get_user_profile(config))
        except Exception:
            cid = None
        if (not cid or not consistent_live_read("etoro", snapshot)
                or snapshot.get("account_scope") != _account_scope(config, cid)
                or (original and original.consent.account_ref != cid)
                or load_mandate("etoro") != original):
            return _etoro_error("Cannot verify the same live eToro account. Check the selected account and permissions.")

    return module.close_position(
        config,
        position_id=position_id,
        instrument_id=resolved_instrument_id,
        units_to_close=clean_units,
        request_id=request_id,
    )


def _etoro_account_currency(snapshot: Any) -> str | None:
    """Extract the account currency from a normalized eToro account snapshot."""
    if not isinstance(snapshot, dict) or snapshot.get("status") != "ok":
        return None
    account = snapshot.get("account")
    if not isinstance(account, dict):
        return None
    pnl = account.get("pnl")
    aggregated = account.get("aggregated_portfolio")
    candidates = [
        pnl.get("account_currency") if isinstance(pnl, dict) else None,
        aggregated.get("accountCurrency") if isinstance(aggregated, dict) else None,
        account.get("accountCurrency"),
    ]
    for value in candidates:
        token = str(value or "").strip().upper()
        if token:
            return token
    return None


def close_position(
    position_id: str | int,
    profile_id: str | None = None,
    *,
    instrument_id: int | None = None,
    units_to_close: float | None = None,
    request_id: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Close or partially close a position (eToro connector)."""
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "positions.close")
    overrides = dict(overrides)
    overrides.pop("session_id", None)
    module = _sdk_module(profile.connector)
    audit = {
        "position_id": str(position_id),
        "instrument_id": instrument_id,
        "units_to_close": units_to_close,
        "request_id": request_id,
    }
    return _route_sdk_write(
        profile,
        remote_tool="close_position",
        risk_reducing=True,
        intent=None,
        audit_request=audit,
        execute=lambda cfg: _close_etoro_position(
            module,
            cfg,
            position_id=position_id,
            instrument_id=instrument_id,
            units_to_close=units_to_close,
            request_id=request_id,
        ),
        overrides={**overrides, "session_id": session_id},
        unsupported_capability="positions.close",
    )


def cancel_close_order(
    order_id: str,
    profile_id: str | None = None,
    *,
    request_id: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Cancel a pending market close order (eToro connector)."""
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "orders.cancel_close")
    overrides = dict(overrides)
    overrides.pop("session_id", None)
    module = _sdk_module(profile.connector)
    audit = {"order_id": order_id, "request_id": request_id}
    return _route_sdk_write(
        profile,
        remote_tool="cancel_close_order",
        risk_reducing=False,
        intent=None,
        audit_request=audit,
        execute=lambda cfg: module.cancel_close_order(cfg, order_id, request_id=request_id),
        overrides={**overrides, "session_id": session_id},
        unsupported_capability="orders.cancel_close",
        structural_reason=(
            "live eToro close-order cancellation is disabled because cancelling "
            "a pending reduction can increase exposure and the reinstated risk "
            "cannot be quantified from the current API response (fail-closed)"
        ),
    )


def edit_position_stops(
    position_id: str | int,
    profile_id: str | None = None,
    *,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    trailing_stop_loss: bool | None = None,
    clear_stop_loss: bool = False,
    clear_take_profit: bool = False,
    request_id: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """Modify SL/TP on an open position (eToro connector)."""
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "positions.edit")
    overrides = dict(overrides)
    overrides.pop("session_id", None)
    module = _sdk_module(profile.connector)
    audit = {
        "position_id": str(position_id),
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "trailing_stop_loss": trailing_stop_loss,
        "clear_stop_loss": clear_stop_loss,
        "clear_take_profit": clear_take_profit,
        "request_id": request_id,
    }
    return _route_sdk_write(
        profile,
        remote_tool="edit_position_stops",
        risk_reducing=False,
        intent=None,
        audit_request=audit,
        execute=lambda cfg: module.edit_position_stops(
            cfg,
            position_id=position_id,
            stop_loss=stop_loss,
            take_profit=take_profit,
            trailing_stop_loss=trailing_stop_loss,
            clear_stop_loss=clear_stop_loss,
            clear_take_profit=clear_take_profit,
            request_id=request_id,
        ),
        overrides={**overrides, "session_id": session_id},
        unsupported_capability="positions.edit",
        structural_reason=(
            "live eToro stop edits are disabled because loosening a stop can "
            "transfer additional account funds into position margin and the "
            "incremental USD funding cannot be quantified before execution "
            "(fail-closed)"
        ),
    )


def etoro_copy_precheck(
    parent_cid: int,
    amount: float,
    profile_id: str | None = None,
    *,
    request_id: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "copy.precheck")
    blocked = _etoro_copy_unavailable_on_paper(profile)
    if blocked is not None:
        return blocked
    module = _sdk_module(profile.connector)
    config = _sdk_config(profile, module, overrides)
    return _with_profile(
        profile,
        module.copy_precheck(
            config,
            parent_cid=parent_cid,
            amount=amount,
            request_id=request_id,
        ),
    )


def etoro_copy_start(
    parent_cid: int,
    amount: float,
    profile_id: str | None = None,
    *,
    reference_id: str,
    request_id: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "copy.start")
    blocked = _etoro_copy_unavailable_on_paper(profile)
    if blocked is not None:
        return blocked
    overrides = dict(overrides)
    overrides.pop("session_id", None)
    module = _sdk_module(profile.connector)
    try:
        amount_value = float(amount)
    except (TypeError, ValueError, OverflowError):
        return _with_profile(
            profile,
            _etoro_error("amount must be a finite non-zero number"),
        )
    if isinstance(amount, bool) or not math.isfinite(amount_value) or amount_value == 0:
        return _with_profile(
            profile,
            _etoro_error("amount must be a finite non-zero number"),
        )
    account_currency: str | None = None
    structural_reason: str | None = None
    if profile.environment == "live" and amount_value > 0:
        config = _sdk_config(profile, module, overrides)
        try:
            account_currency = _etoro_account_currency(module.get_account_snapshot(config))
        except Exception:
            structural_reason = "Check the eToro account currency before copy allocation."
        if structural_reason is None and account_currency != "USD":
            structural_reason = (
                "live eToro copy increases are supported only for verified USD "
                f"accounts; received {account_currency or 'unknown'} (fail-closed)"
            )
    audit = {
        "parent_cid": parent_cid,
        "amount": amount_value,
        "account_currency": account_currency,
        "reference_id": reference_id,
        "request_id": request_id,
    }
    from src.live.enforcement import OrderIntent

    risk_reducing = amount_value < 0
    intent = None
    if not risk_reducing and structural_reason is None:
        instrument_type, asset_class = _order_classification(profile.connector, str(parent_cid))
        intent = OrderIntent(
            symbol=f"COPY:{parent_cid}",
            side="buy",
            notional_usd=abs(amount_value),
            quantity=None,
            instrument_type=instrument_type,
            asset_class=asset_class,
        )
    return _route_sdk_write(
        profile,
        remote_tool="copy_start_or_adjust",
        risk_reducing=risk_reducing,
        intent=intent,
        audit_request=audit,
        execute=lambda cfg: module.copy_start_or_adjust(
            cfg,
            parent_cid=parent_cid,
            amount=amount_value,
            reference_id=reference_id,
            request_id=request_id,
        ),
        overrides={**overrides, "session_id": session_id},
        unsupported_capability="copy.start",
        structural_reason=structural_reason,
    )


def etoro_copy_poll(
    reference_id: str,
    profile_id: str | None = None,
    *,
    request_id: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "copy.poll")
    blocked = _etoro_copy_unavailable_on_paper(profile)
    if blocked is not None:
        return blocked
    module = _sdk_module(profile.connector)
    config = _sdk_config(profile, module, overrides)
    return _with_profile(profile, module.copy_poll(config, reference_id=reference_id, request_id=request_id))


def etoro_copy_close(
    mirror_id: int,
    profile_id: str | None = None,
    *,
    unregister_type: str = "Close",
    request_id: str | None = None,
    session_id: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    profile = profile_by_id(profile_id)
    if profile.connector != "etoro":
        return _unsupported_etoro(profile, "copy.close")
    blocked = _etoro_copy_unavailable_on_paper(profile)
    if blocked is not None:
        return blocked
    overrides = dict(overrides)
    overrides.pop("session_id", None)
    module = _sdk_module(profile.connector)
    audit = {"mirror_id": mirror_id, "unregister_type": unregister_type, "request_id": request_id}
    return _route_sdk_write(
        profile,
        remote_tool="copy_close",
        risk_reducing=True,
        intent=None,
        audit_request=audit,
        execute=lambda cfg: module.copy_close(
            cfg,
            mirror_id=mirror_id,
            unregister_type=unregister_type,
            request_id=request_id,
        ),
        overrides={**overrides, "session_id": session_id},
        unsupported_capability="copy.close",
    )


def profile_supports_live_runner(profile: TradingProfile) -> bool:
    """Return whether a profile can run the managed live runner."""
    return (
        profile.environment == "live"
        and profile.transport == "remote_mcp"
        and RUNNER_CAPABILITY in profile.capabilities
    )


def live_runner_profile_for_broker(broker: str) -> TradingProfile | None:
    """Return the live-runner profile for a broker, if one exists."""
    key = str(broker or "").strip().lower()
    if not key:
        return None
    for profile in list_profiles():
        if profile.connector == key and profile_supports_live_runner(profile):
            return profile
    return None


def broker_supports_live_runner(broker: str) -> bool:
    """Return whether any configured profile exposes live runner management."""
    return live_runner_profile_for_broker(broker) is not None


def connector_profile_id_for_broker(broker: str) -> str:
    """Return the preferred connector profile id for a broker on-ramp."""
    key = str(broker or "").strip().lower()
    if not key:
        raise ValueError("broker must not be blank")

    candidates = [profile for profile in list_profiles() if profile.connector == key and profile.environment == "live"]
    for profile in candidates:
        if profile.transport == "remote_mcp":
            return profile.id
    if candidates:
        return candidates[0].id
    return f"{key}-live-mcp"


def runner_tool_name(connector: str, operation: str) -> str | None:
    """Map a runner operation to a connector-specific remote MCP tool name."""
    if connector == "robinhood":
        from src.trading.connectors.robinhood.mcp import runner_tool_name as _runner_tool_name

        return _runner_tool_name(operation)
    return None


def runner_requires_account(connector: str) -> bool:
    """Return whether a live runner broker's reads and orders must name an account.

    Args:
        connector: Broker key, e.g. ``"robinhood"``.

    Returns:
        True when the broker's live-runner profile declares
        ``account_selection: required``. Such a broker never falls back to a
        default account: a mandate without one cannot trade.
    """
    from src.trading.connections import requires_account_selection

    profile = live_runner_profile_for_broker(connector)
    return profile is not None and requires_account_selection(profile)


def runner_arguments(connector: str, operation: str, account_ref: str = "", **arguments: Any) -> dict[str, Any]:
    """Return the wire arguments for a live-path read, bound to one account.

    Args:
        connector: Broker key.
        operation: Generic operation (``account``, ``positions``, ``orders``).
        account_ref: The mandate's account; empty for a broker that takes none.
        **arguments: Further generic arguments.

    Returns:
        The connector's wire arguments. A connector without a mapping gets
        ``arguments`` unchanged, which is what the live path sent before.
    """
    if connector == "robinhood":
        from src.trading.connectors.robinhood.mcp import remote_arguments

        return remote_arguments(operation, {**arguments, "account": account_ref})
    return dict(arguments)


def runner_records(connector: str, operation: str, envelope: Any) -> list[dict[str, Any]] | None:
    """Unwrap a live-path list read into complete broker records.

    Args:
        connector: Broker key.
        operation: ``positions`` or ``orders``.
        envelope: The adapter's call result.

    Returns:
        The records, or ``None`` when the connector has no mapped reply shape
        (the caller keeps its generic unwrap).

    Raises:
        ValueError: If a mapped reply does not match its shape, is one page of
            several, or is an error envelope.
    """
    if connector != "robinhood":
        return None
    from src.trading.connectors.robinhood import mcp

    if operation == "positions":
        return [{**row, "qty": row["quantity"]} for row in mcp.position_rows(envelope)]
    if operation == "orders":
        return mcp.records(envelope, "orders", "get_equity_orders")
    raise ValueError(f"no record mapping for operation {operation!r}")


def runner_account_summary(connector: str, envelope: Any) -> dict[str, Any] | None:
    """Unwrap a live-path account read into the mapped summary.

    Args:
        connector: Broker key.
        envelope: The adapter's call result.

    Returns:
        The summary, or ``None`` when the connector has no mapped reply shape.

    Raises:
        ValueError: If a mapped reply does not match its shape.
    """
    if connector != "robinhood":
        return None
    from src.trading.connectors.robinhood.mcp import portfolio_summary

    return portfolio_summary(envelope)


def runner_account_choices(connector: str, envelope: Any) -> list[dict[str, Any]] | None:
    """Map a live-path account listing to picker rows.

    Args:
        connector: Broker key.
        envelope: The adapter's ``accounts`` call result.

    Returns:
        The picker rows, or ``None`` when the connector lists no accounts.

    Raises:
        ValueError: If a mapped reply does not match its shape.
    """
    if connector != "robinhood":
        return None
    from src.trading.connectors.robinhood.mcp import account_choices

    return account_choices(envelope)


def _with_account_read(profile: TradingProfile, payload: dict[str, Any]) -> dict[str, Any]:
    """Separate the configured order environment from broker read provenance."""
    from src.trading.verification import consistent_account_read

    # Check adapter identity before stamping request metadata or discarding
    # ambiguous paper markers. Never expose a mismatched account's contents.
    if not consistent_account_read(profile, payload):
        if isinstance(payload, dict) and "connection_state" in payload:
            from src.trading.verification import diagnostic_summary

            # Preserve safe setup diagnostics, never the rejected account data.
            return _with_profile(profile, diagnostic_summary(profile, {**payload, "profile_id": profile.id, "status": "error"}))
        return _with_profile(profile, {
            "status": "error", "connection_state": "error",
            "error_code": "account_scope_mismatch" if isinstance(payload, dict) else "broker_error",
            "error": "Unexpected account response. Check the selected profile and broker environment, then retry.",
        })
    result = _with_profile(profile, payload)
    if profile.paper_reads_unverified:
        result["paper_reads_unverified"] = True
        result.pop("is_paper", None)
        if isinstance(result.get("account"), dict):
            result["account"] = dict(result["account"])
            result["account"].pop("is_paper", None)
    return result


def _with_market_profile(profile, payload):
    """Never overwrite contradictory SDK evidence with the requested market profile."""
    from src.trading.verification import consistent_market_read

    if not isinstance(payload, dict) or (payload.get("status") == "ok" and not consistent_market_read(profile, payload)):
        payload = {"status": "error", "error_code": "market_read_inconsistent",
                   "error": "Market data conflicts with the selected profile or is incomplete. Check the connection and retry."}
    return _with_profile(profile, payload)


def _with_profile(profile: TradingProfile, payload: dict[str, Any]) -> dict[str, Any]:
    """Add connector profile metadata to an operation payload."""
    result = dict(payload)
    result["profile_id"] = profile.id
    result["connector"] = profile.connector
    result["environment"] = profile.environment
    result["transport"] = profile.transport
    return result


def _ibkr_config(profile: TradingProfile, overrides: dict[str, Any]):
    """Build an IBKR local config from a trading profile and call overrides."""
    from src.trading.connectors.ibkr.local import IBKRLocalConfig, config_path, load_config

    default_cfg = IBKRLocalConfig.from_mapping(profile.config)
    base = load_config()
    if config_path().exists() and base.profile == default_cfg.profile:
        cfg = base
    else:
        cfg = default_cfg
    connection_id = _clean(overrides.get("connection_id"))
    if connection_id is not None:
        from src.trading.connections import ConnectionStore

        connection = ConnectionStore().get(connection_id)
        if connection.profile_id != profile.id:
            raise ValueError("local connection profile does not match the requested IBKR profile")
        if connection.endpoint is not None:
            cfg = cfg.with_overrides(**connection.endpoint)
        if connection.account_ref:
            if any(_clean(overrides.get(key)) is not None for key in ("host", "port", "account")):
                raise ValueError("Use the saved IBKR gateway and account or select another connection.")
            cfg = cfg.with_overrides(account=connection.account_ref)
    return cfg.with_overrides(
        host=_clean(overrides.get("host")),
        port=_int_or_none(overrides.get("port")),
        client_id=_int_or_none(overrides.get("client_id")),
        account=_clean(overrides.get("account")),
    )


def _remote_status(profile: TradingProfile) -> dict[str, Any]:
    """Return local authorization/config status for a remote MCP profile."""
    from src.config.loader import load_agent_config
    from src.live.registry import has_cached_oauth_token

    server_name = str(profile.config.get("server") or profile.connector)
    server = (load_agent_config().mcp_servers or {}).get(server_name)
    auth = getattr(server, "auth", None) if server is not None else None
    token_present = False
    if server is not None and auth is not None:
        token_present = has_cached_oauth_token(server.url, auth.cache_dir)
    return {
        "status": "ok" if token_present else "not_authorized",
        "profile_id": profile.id,
        "connector": profile.connector,
        "environment": profile.environment,
        "transport": profile.transport,
        "configured": server is not None,
        "oauth_token_present": token_present,
        "capabilities": list(profile.capabilities),
        "readonly": profile.readonly,
        "notes": profile.notes,
    }


def _account_arg(overrides: dict[str, Any]) -> dict[str, Any]:
    """Build the arguments dict a remote MCP account/positions/orders call needs.

    The CLI ``--account`` flag and the agent-facing tools both surface as an
    ``account`` key in ``overrides``. Remote connectors (e.g. Robinhood) expect
    ``account_number`` on the wire; this normalizes that once here instead of
    duplicating the mapping at each call site.
    """
    account = overrides.get("account") or overrides.get("account_number")
    return {"account_number": account} if account else {}


def _call_remote(
    profile: TradingProfile,
    operation: str,
    arguments: dict[str, Any],
    *,
    interactive_oauth: bool = True,
    check_binding=None,
) -> dict[str, Any]:
    """Call a known read operation on a remote MCP connector profile.

    Args:
        profile: Connector profile whose ``transport`` is a remote MCP server.
        operation: Logical read operation ("account", "positions", "orders",
            "quote"); mapped to a connector-specific remote tool name.
        arguments: Logical arguments for the operation, before the
            connector-specific wire mapping is applied.
        check_binding: Optional saved-account check before each remote request.
        interactive_oauth: When False, an expired or missing OAuth grant raises
            instead of opening a browser on the host. Callers that run without a
            user in front of them (API handlers, schedulers, portfolio refresh)
            pass False.

    Returns:
        The remote tool envelope with profile metadata attached, or an error /
        ``not_authorized`` envelope when the profile cannot be called.
    """
    from src.config.loader import load_agent_config
    from src.live.registry import has_cached_oauth_token
    from src.tools.mcp import MCPServerAdapter

    remote_name = _remote_tool_name(profile.connector, operation)
    if remote_name is None:
        return _unsupported(profile, f"{operation}.read")

    server_name = str(profile.config.get("server") or profile.connector)
    server = (load_agent_config().mcp_servers or {}).get(server_name)
    if server is None:
        return {
            "status": "error",
            "profile_id": profile.id,
            "connector": profile.connector,
            "environment": profile.environment,
            "transport": profile.transport,
            "error": f"remote MCP server '{server_name}' is not configured",
        }

    enabled_tools = list(getattr(server, "enabled_tools", None) or [])
    if "*" not in enabled_tools and remote_name not in enabled_tools:
        return {
            "status": "error",
            "profile_id": profile.id,
            "connector": profile.connector,
            "environment": profile.environment,
            "transport": profile.transport,
            "error": f"remote tool '{remote_name}' is not enabled for connector profile '{profile.id}'",
            "enabled_tools": enabled_tools,
        }

    auth = getattr(server, "auth", None)
    if profile.environment == "live" and auth is None:
        return {
            "status": "error",
            "profile_id": profile.id,
            "connector": profile.connector,
            "environment": profile.environment,
            "transport": profile.transport,
            "error": f"connector profile '{profile.id}' has no OAuth auth configured",
        }
    if auth is not None and not has_cached_oauth_token(server.url, auth.cache_dir):
        return {
            "status": "not_authorized",
            "profile_id": profile.id,
            "connector": profile.connector,
            "environment": profile.environment,
            "transport": profile.transport,
            "error": (
                f"connector profile '{profile.id}' is not authorized. "
                f"Run `vibe-trading connector authorize {profile.id}` from a desktop session."
            ),
        }

    scoped_read = profile.connector == "robinhood" and operation in {"account", "positions", "orders"}
    if scoped_read and not arguments.get("account_number"):
        return _with_profile(profile, {"status": "error", "error": "Select a Robinhood account before reading."})

    # The interactive default is left implicit so the common path keeps the
    # two-positional-argument construction that adapter substitutes rely on.
    adapter = (
        MCPServerAdapter(server_name, server)
        if interactive_oauth
        else MCPServerAdapter(server_name, server, interactive_oauth=False)
    )
    if check_binding:
        check_binding()
    call_result = adapter.call_tool(remote_name, _remote_arguments(profile.connector, operation, arguments))
    call_result = _complete_paginated_reply(
        profile.connector, operation, call_result, adapter, remote_name, arguments, check_binding
    )
    if profile.connector == "robinhood" and operation == "quote":
        from src.trading.connectors.robinhood.mcp import normalize_result

        call_result = normalize_result(operation, call_result, expected_symbol=arguments.get("symbol"))
    else:
        call_result = _normalize_remote_result(profile.connector, operation, call_result)
    account_number = arguments.get("account_number")
    if scoped_read and str(call_result.get("status")).lower() == "ok":
        from src.trading.connectors.robinhood.mcp import check_read_scope

        check_read_scope(call_result, operation, account_number)
        if call_result.get("mapping_error"):
            return _with_profile(profile, {"status": "error", "error": call_result["mapping_error"]})
    if account_number:
        call_result = dict(call_result)
        call_result.setdefault("account_number", account_number)
    return _with_profile(profile, call_result)


def _complete_paginated_reply(
    connector: str,
    operation: str,
    envelope: dict[str, Any],
    adapter: Any,
    remote_name: str,
    arguments: dict[str, Any],
    check_binding=None,
) -> dict[str, Any]:
    """Follow a connector's advertised pagination cursor to the last page.

    Robinhood's list reads answer one page at a time: the reply's ``next`` is
    an opaque cursor the schema directs callers to pass back verbatim as the
    tool's ``cursor`` argument, other arguments unchanged, until it comes back
    empty. The portfolio needs the whole account, so the generic read follows
    the cursor here, before any mapping runs, and hands the mappers one
    complete reply. A connector or operation without a mapped cursor keeps the
    single-page reply, and its mapping refuses a non-empty ``next`` as before.

    Args:
        connector: Broker key the profile selects.
        operation: Generic read operation that produced the reply.
        envelope: The first page's ``MCPServerAdapter.call_tool`` result.
        adapter: The MCP adapter the first call went through.
        remote_name: Remote tool name the first call used.
        check_binding: Optional saved-account check before each follow-up.
        arguments: Wire arguments of the first call, re-sent unchanged (plus
            the cursor) on every follow-up page.

    Returns:
        The first envelope unchanged when there is nothing to follow, else
        the connector's merged whole-account reply.

    Raises:
        ValueError: If a follow-up page fails or breaks shape, per the
            connector's pagination helper. A partial multi-page read is never
            returned.
    """
    if connector != "robinhood" or operation not in ("positions", "orders"):
        return envelope
    from src.trading.connectors.robinhood import mcp

    def refetch(cursor: str) -> dict[str, Any]:
        if check_binding:
            check_binding()
        return adapter.call_tool(
            remote_name, _remote_arguments(connector, operation, {**arguments, "cursor": cursor})
        )

    list_key = "positions" if operation == "positions" else "orders"
    return mcp.with_all_pages(envelope, list_key, remote_name, refetch)


def _remote_tool_name(connector: str, operation: str) -> str | None:
    """Map generic read operations to current remote MCP tool names."""
    if connector == "ibkr":
        from src.trading.connectors.ibkr.mcp import remote_tool_name

        return remote_tool_name(operation)
    if connector == "robinhood":
        from src.trading.connectors.robinhood.mcp import remote_tool_name

        return remote_tool_name(operation)
    if connector == "scalable":
        from src.trading.connectors.scalable.mcp import remote_tool_name

        return remote_tool_name(operation)
    return None


def _remote_arguments(connector: str, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Normalize generic arguments for a remote MCP operation."""
    if connector == "ibkr":
        from src.trading.connectors.ibkr.mcp import remote_arguments

        return remote_arguments(operation, arguments)
    if connector == "robinhood":
        from src.trading.connectors.robinhood.mcp import remote_arguments

        return remote_arguments(operation, arguments)
    if connector == "scalable":
        from src.trading.connectors.scalable.mcp import remote_arguments

        return remote_arguments(operation, arguments)
    return {}


def _normalize_remote_result(connector: str, operation: str, result: dict[str, Any]) -> dict[str, Any]:
    """Map connector-specific MCP envelopes into shared read payloads."""
    if connector == "ibkr":
        from src.trading.connectors.ibkr.mcp import normalize_result

        return normalize_result(operation, result)
    if connector == "robinhood":
        from src.trading.connectors.robinhood.mcp import normalize_result

        return normalize_result(operation, result)
    return result


def _unsupported(profile: TradingProfile, capability: str) -> dict[str, Any]:
    """Return a standard unsupported-capability payload."""
    return {
        "status": "error",
        "profile_id": profile.id,
        "connector": profile.connector,
        "environment": profile.environment,
        "transport": profile.transport,
        "error": f"profile '{profile.id}' does not support {capability} through the generic trading tool yet",
        "capabilities": list(profile.capabilities),
    }


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)
