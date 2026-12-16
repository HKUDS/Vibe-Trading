"""Portfolio compatibility metadata and connector payload contracts.

The trading layer exposes a deliberately broad connector interface.  The
portfolio page has a narrower contract: account and position reads must be
read-only, position rows must identify a symbol and quantity, and every value
must be convertible without guessing.  This module keeps that distinction
explicit so a newly registered connector is shown as experimental until its
portfolio payload has dedicated or fixture-backed coverage.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, DecimalException, InvalidOperation
from typing import Any, Literal, Mapping

from src.portfolio.iso4217 import is_iso_currency
from src.trading.profiles import BUILTIN_PROFILES
from src.trading.types import MARGIN_LIMITS_ONLY, TradingProfile

# Version 3 makes all valuation use an explicit FX rates map. Existing v2
# snapshots/history are intentionally hidden after upgrade, including
# USD/HKD/CNY snapshots whose numeric values would otherwise remain valid.
# Version 4 rebuilds persisted holdings after market-prefix normalization;
# old snapshots may have split one instrument into separate broker holdings.
PORTFOLIO_VALUATION_VERSION = 4

CompatibilityLevel = Literal["native", "contract_tested", "experimental"]
_SYMBOL_FIELDS = ("symbol", "code", "ticker")
_QUANTITY_FIELDS = (
    "quantity",
    "qty",
    "position",
    "position_qty",
    "volume",
    "units",
)


@dataclass(frozen=True)
class PortfolioCompatibility:
    """Public, credential-free compatibility metadata for one connector."""

    level: CompatibilityLevel
    contract_version: int
    asset_scope: str
    note: str

    def to_dict(self) -> dict[str, Any]:
        """Return the metadata in its API wire shape."""
        return asdict(self)


_CONNECTOR_COMPATIBILITY: dict[str, PortfolioCompatibility] = {
    "ibkr": PortfolioCompatibility("native", 1, "stocks_etfs", "Dedicated IBKR account and position mapping."),
    "longbridge": PortfolioCompatibility(
        "native",
        1,
        "stocks_etfs_funds",
        "Longbridge HK/SG stock quotes and fund NAVs. Both position reads are required.",
    ),
    "binance": PortfolioCompatibility("native", 3, "spot", "Spot and identified Flexible holdings use a public USDT/USD reference."),
    "alpaca": PortfolioCompatibility(
        "contract_tested",
        4,
        "stocks_etfs",
        "USD account and position reads check any echoed holdings account against the summary.",
    ),
    "okx": PortfolioCompatibility(
        "contract_tested",
        2,
        "spot",
        "OKX spot mode requires USD equity for each currency. Margin and derivative books are unsupported.",
    ),
    "dhan": PortfolioCompatibility("experimental", 1, "positions", "Margin limits and net positions do not establish account equity."),
    "shoonya": PortfolioCompatibility("experimental", 1, "positions", "Margin limits and net positions do not establish account equity."),
    "zerodha": PortfolioCompatibility("experimental", 1, "positions", "Margin limits and net positions do not establish account equity."),
    "futu": PortfolioCompatibility(
        "experimental",
        2,
        "stocks_etfs",
        "Multi-market currency metadata still requires live verification.",
    ),
    "tiger": PortfolioCompatibility(
        "experimental",
        2,
        "stocks_etfs",
        "Multi-market account totals still require live verification.",
    ),
    "trading212": PortfolioCompatibility(
        "experimental",
        4,
        "stocks_etfs",
        "Account summary and positions mapped separately. Authenticated reads still require verification.",
    ),
    "mt5": PortfolioCompatibility(
        "experimental",
        3,
        "open_positions",
        "Terminal equity and gross contract exposure are separate. Private reads remain unverified.",
    ),
    "etoro": PortfolioCompatibility(
        "experimental",
        4,
        "open_positions",
        "Direct USD equity and signed exposure. No copied or offsetting positions. Private reads unverified.",
    ),
    "kis": PortfolioCompatibility(
        "experimental", 2, "krx", "Domestic KRW net assets and holdings. Authenticated reads unverified.",
    ),
    "upbit": PortfolioCompatibility(
        "experimental", 3, "spot", "One pocket with explicit KRW cash and direct KRW prices. Authenticated reads unverified.",
    ),
    "toss": PortfolioCompatibility("experimental", 2, "positions", "KRW and USD holdings only. Exclude cash. No account equity or buying power."),
    "robinhood": PortfolioCompatibility(
        "experimental",
        4,
        "stocks_etfs",
        "Equity positions for one selected account, priced through get_equity_quotes.",
    ),
    # No "scalable" entry: its profile does not declare account.read /
    # positions.read, so it is not a portfolio-eligible connection. The
    # holdings reply shape is unverified (no published tool argument schemas),
    # so a portfolio read could not be mapped; add the entry with the
    # normalisation once a live tools/list settles the shape (#1367).
}

# TWS does not share the OAuth reader or its pagination contract.
_PROFILE_COMPATIBILITY = {
    "ibkr-live-official-mcp-readonly": PortfolioCompatibility(
        "experimental", 2, "stocks_etfs",
        "Single-account MCP reads require a complete response. Authenticated reads remain unverified.",
    ),
}

_EXPERIMENTAL_DEFAULT = PortfolioCompatibility(
    "experimental",
    1,
    "declared_by_connector",
    "The connector declares portfolio reads but has no built-in contract fixture.",
)


class PortfolioContractError(RuntimeError):
    """Raised when a connector payload cannot be aggregated without guessing."""


def partial_valuation_basis(broker: str, include_cash: bool) -> str | None:
    """Classify partial totals consistently across current and legacy snapshots.

    Args:
        broker: Source connector or import type.
        include_cash: Whether the source includes its reported cash.

    Returns:
        The scope of a partial total, or None for an unfiltered account.
    """
    if broker in {"toss", "extraetf"}:
        return "holdings_only"
    # Margin accounts use reported equity without a separable cash leg.
    if not include_cash and broker not in {"mt5", "etoro"}:
        return "cash_excluded"
    return None


_BUILTIN_BY_ID = {profile.id: profile for profile in BUILTIN_PROFILES}


def valuation_scope(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Describe all sources contributing to a total before pagination.

    Args:
        accounts: Snapshot rows, including excluded refresh errors.

    Returns:
        Distinct profile environments and whether test data contributed.
    """
    included = [row for row in accounts if row.get("status") == "ok"]
    return {
        "environments": sorted({row.get("environment") or "unknown" for row in included}),
        "includes_test_data": any(row.get("read_origin") == "injected" for row in included),
    }


def reconciled_account_value(account: Mapping[str, Any]) -> bool:
    """Check both signs of a full account's USD valuation gap.

    Args:
        account: Saved account with separate cash and marked position values.

    Returns:
        Whether the two finite subtotals exactly explain the saved NAV.
    """
    try:
        cash, holdings, total = (
            Decimal(str(account[key])) for key in ("cash_usd", "priced_value_usd", "total_usd")
        )
        return all(v.is_finite() for v in (cash, holdings, total)) and cash + holdings == total
    except (KeyError, DecimalException, ValueError, TypeError):
        return False


def current_account_valuation(account: Mapping[str, Any]) -> bool:
    """Check whether a saved account used the current valuation contract.

    Args:
        account: Saved account row with its original compatibility metadata.

    Returns:
        False for old valuations with incompatible account scope or totals.
    """
    if type(account.get("include_cash", True)) is not bool:
        return False
    broker = account.get("broker")
    profile = _BUILTIN_BY_ID.get(account.get("profile_id"))
    if profile and (
        account.get("environment", profile.environment) != profile.environment
        or account.get("broker", profile.connector) != profile.connector
        or account.get("source_kind", "connection") != "connection"
    ):
        return False
    if broker == "extraetf" and account.get("environment", "import") != "import":
        return False
    if account.get("status") != "ok":
        return True
    if broker in MARGIN_LIMITS_ONLY:
        return False
    return current_read_contract(account)


def current_read_contract(account: Mapping[str, Any]) -> bool:
    """Check the saved read format even when the account failed to refresh.

    Args:
        account: Account row before any fallback metadata is attached.

    Returns:
        Whether its reader contract is compatible with the current profile.
    """
    contract = _PROFILE_COMPATIBILITY.get(account.get("profile_id")) or _CONNECTOR_COMPATIBILITY.get(account.get("broker"))
    if contract is None or contract.contract_version == 1:
        return True
    metadata = account.get("portfolio_compatibility")
    return isinstance(metadata, Mapping) and metadata.get("contract_version") == contract.contract_version


def profile_compatibility(profile: TradingProfile) -> dict[str, Any]:
    """Return compatibility metadata for a built-in or local profile."""
    contract = _PROFILE_COMPATIBILITY.get(profile.id) or _CONNECTOR_COMPATIBILITY.get(profile.connector)
    return (contract or _EXPERIMENTAL_DEFAULT).to_dict()


def adapt_and_validate_payloads(
    connector: str,
    account_payload: dict[str, Any],
    positions_payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Adapt connector-specific reads and validate the portfolio contract.

    The returned payloads are shallow copies.  Connector responses are never
    mutated because the trading service may reuse them for another consumer.
    """
    if not isinstance(account_payload, dict):
        raise PortfolioContractError("account read must return an object")
    if not isinstance(positions_payload, dict):
        raise PortfolioContractError("positions read must return an object")

    for label, payload in (("account", account_payload), ("positions", positions_payload)):
        if payload.get("mapping_error"):
            raise PortfolioContractError(f"{label} read could not be mapped: {payload['mapping_error']}")
    account = dict(account_payload)
    positions = dict(positions_payload)
    if connector == "robinhood":
        _require_equity_only_robinhood_account(account)
    # No default: a read that never produced a positions list (an unmapped MCP
    # envelope, a text-only reply) is not an empty portfolio. Reading it as one
    # would store a complete snapshot of a source that holds nothing.
    raw_rows = positions.get("positions")
    if not isinstance(raw_rows, list):
        raise PortfolioContractError("positions payload must contain a list")
    rows = [dict(row) if isinstance(row, dict) else row for row in raw_rows]

    if connector == "etoro":
        rows = _etoro_exposures(account, positions, rows)

    if connector == "okx":
        if rows or account.get("spot_mode") is not True or positions.get("spot_mode") is not True:
            raise PortfolioContractError("Use an OKX spot account without margin or derivative positions.")
        rows = _okx_spot_rows(account)

    default_currency = _account_currency(account)
    if connector == "kis" and default_currency != "KRW":
        raise PortfolioContractError("KIS domestic valuation requires a KRW balance.")
    if connector == "upbit":
        wallet = account.get("account")
        if (default_currency != "KRW" or not account.get("balance_digest")
                or account["balance_digest"] != positions.get("balance_digest")
                or not isinstance(wallet, dict)):
            raise PortfolioContractError("Upbit KRW account equity requires matching balance reads. Refresh the pocket.")
        try:
            free, locked, cash = (Decimal(str(wallet.get(key))) for key in ("balance", "locked", "cash"))
        except InvalidOperation:
            raise PortfolioContractError("Missing Upbit KRW balance. Refresh the pocket.") from None
        if not all(x.is_finite() and x >= 0 for x in (free, locked, cash)) or free + locked != cash:
            raise PortfolioContractError("Inconsistent Upbit KRW cash. Refresh the pocket.")
    if connector == "toss":
        _toss_holdings(account, positions, rows)
    validated: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PortfolioContractError(f"position {index} must be an object")
        if not any(str(row.get(field) or "").strip() for field in _SYMBOL_FIELDS):
            raise PortfolioContractError(f"position {index} has no symbol")
        if not any(field in row and row.get(field) is not None for field in _QUANTITY_FIELDS):
            raise PortfolioContractError(f"position {index} has no quantity")
        if any(str(row.get(key) or "").strip() == "GBp" for key in ("currency", "price_currency")):
            raise PortfolioContractError("Pence quotes require conversion to pounds before GBP valuation.")
        if connector == "upbit":
            if row.get("currency") != "KRW" or row.get("asset_type") != "crypto":
                raise PortfolioContractError("Upbit requires KRW cost units and a direct KRW market for each holding.")
            row["quote_symbol"] = f"KRW-{row['symbol']}"
        if connector == "kis" and (row.get("currency") != "KRW" or row.get("market") != "KRX"):
            raise PortfolioContractError("KIS domestic positions require KRX and KRW.")
        if default_currency and not row.get("currency"):
            row["currency"] = default_currency
        validated.append(row)
    positions["positions"] = validated
    return account, positions


def _toss_holdings(account, positions, rows):
    """Reconcile native holdings without treating either currency subtotal as account equity."""
    if not account.get("balance_digest") or account["balance_digest"] != positions.get("balance_digest"):
        raise PortfolioContractError("Toss KRW account equity is unavailable. Refresh for matching holdings reads.")
    totals = ((account.get("account") or {}).get("market_value") or {}).get("amount")
    if not isinstance(totals, dict) or not totals or set(totals) - {"krw", "usd"}:
        raise PortfolioContractError("Check Toss holdings totals by currency and refresh.")
    seen = set()
    values = {"krw": Decimal(0), "usd": Decimal(0)}
    for row in rows:
        if not isinstance(row, dict):
            raise PortfolioContractError("Missing Toss holding. Refresh the book.")
        market, currency, symbol = row.get("market"), row.get("currency"), row.get("symbol")
        if ((market, currency) not in (("KR", "KRW"), ("US", "USD"))
                or not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.strip().upper()
                or (market, symbol) in seen):
            raise PortfolioContractError("Check Toss symbols, markets and currencies for duplicate or missing entries.")
        seen.add((market, symbol))
        units, price, amount = (_decimal(row.get(field)) for field in ("quantity", "current_price", "market_value"))
        if (min(units, price, amount) <= 0 or units * price != amount
                or any(Decimal(str(round(float(x), 8))) != x for x in (units, price))):
            raise PortfolioContractError("Check Toss units, prices and gross market values before refreshing.")
        values[currency.lower()] += amount
        if market == "KR":
            row["market"] = "KRX"
    for currency, value in values.items():
        reported = totals.get(currency)
        if reported is None and not value:
            continue
        try:
            if Decimal(str(reported)) == value:
                continue
        except InvalidOperation:
            pass
        raise PortfolioContractError("Toss holding values differ from currency totals. Refresh both reads.")


def _etoro_exposures(account, positions, rows):
    """Reconcile both direct position reads with each USD instrument aggregate."""
    message = "Check eToro USD equity, direct positions and instrument totals. Refresh both reads."
    detail = account.get("account") or {}
    aggregate = detail.get("aggregated_portfolio") or {}
    book = (detail.get("portfolio") or {}).get("clientPortfolio") or {}
    cid = aggregate.get("cid")
    if (type(cid) is not int or cid <= 0 or aggregate.get("accountCurrency") != "USD"
            or aggregate.get("mirrors") != [] or book.get("mirrors") != []
            or positions.get("mirrors_empty") is not True):
        raise PortfolioContractError(message)
    first = book.get("positions")
    totals = aggregate.get("instrumentAggregates")
    if not isinstance(first, list) or not isinstance(totals, list):
        raise PortfolioContractError(message)

    def inventory(items):
        by_ticket = {}
        for item in items:
            if not isinstance(item, dict):
                raise PortfolioContractError(message)
            ticket, instrument = item.get("positionID"), item.get("instrumentID")
            units = _decimal(item.get("units"))
            if (type(ticket) is not int or ticket <= 0 or ticket in by_ticket
                    or type(instrument) is not int or instrument <= 0
                    or type(item.get("CID")) is not int or item["CID"] != cid
                    or type(item.get("isBuy")) is not bool or units <= 0):
                raise PortfolioContractError(message)
            by_ticket[ticket] = (instrument, units if item["isBuy"] else -units)
        return by_ticket

    opening = inventory(first)
    if opening != inventory(row.get("raw") if isinstance(row, dict) else None for row in rows):
        raise PortfolioContractError(message)
    quantities, labels = {}, {}
    for row in rows:
        instrument, amount = opening[row["raw"]["positionID"]]
        name = row.get("symbol")
        if not isinstance(name, str) or not name.strip() or labels.setdefault(instrument, name) != name:
            raise PortfolioContractError(message)
        previous = quantities.get(instrument, Decimal(0))
        if previous * amount < 0:
            raise PortfolioContractError("Offsetting eToro positions hide gross exposure. Review the book separately.")
        quantities[instrument] = previous + amount

    result = []
    for total in totals:
        if not isinstance(total, dict):
            raise PortfolioContractError(message)
        instrument = total.get("instrumentId")
        units = _decimal(total.get("netUnits"))
        exposure = _decimal(total.get("netCurrentExposureAccountCurrency"))
        if (type(instrument) is not int or quantities.pop(instrument, None) != units
                or units * exposure <= 0):
            raise PortfolioContractError(message)
        result.append({"symbol": labels[instrument], "instrument_id": str(instrument),
                       "quantity": units, "currency": "USD", "contract_exposure_usd": exposure})
    if quantities:
        raise PortfolioContractError(message)
    return result


def _require_equity_only_robinhood_account(account_payload: dict[str, Any]) -> None:
    """Refuse a Robinhood account whose holdings reach beyond equities.

    ``get_equity_positions`` lists equities only, while ``get_portfolio`` reports
    options, crypto, futures, event contracts, mutual funds and fixed income as
    separate values. Showing the equity rows for an account that also holds any
    of those would be a quietly shorter portfolio, so the source fails instead,
    naming what it cannot list. An omitted value is unknown, not zero.

    Args:
        account_payload: The mapped ``get_portfolio`` read.

    Raises:
        PortfolioContractError: If the mapped summary is missing, or any
            non-equity value is non-zero or not reported.
    """
    summary = account_payload.get("account")
    values = summary.get("non_equity_values") if isinstance(summary, dict) else None
    if not isinstance(values, dict):
        raise PortfolioContractError("Robinhood account read carries no mapped portfolio summary")
    unreported = sorted(field for field, value in values.items() if value is None)
    held = sorted(field for field, value in values.items() if value is not None and _decimal(value) != 0)
    if unreported:
        raise PortfolioContractError(
            "Robinhood did not report " + ", ".join(unreported) + ", so an equity-only view cannot be shown as complete"
        )
    if held:
        raise PortfolioContractError(
            "this Robinhood account holds " + ", ".join(held) + ", which equity positions do not cover; "
            "an equity-only view would be incomplete"
        )


def ensure_supported_currencies(
    rows: list[dict[str, Any]],
    account_payload: dict[str, Any] | None = None,
    rates: Mapping[str, Decimal] | None = None,
) -> None:
    """Validate currency identity separately from current FX availability.

    A real ISO-4217 currency is valid portfolio metadata even when the current
    rates map cannot convert it. Valuation callers pass a rates map to fail
    closed on such gaps instead of silently assuming a 1:1 USD rate.
    """
    currencies = {
        str(row.get("price_currency") or row.get("currency") or "USD").upper()
        for row in rows
    }
    account_currency = _account_currency(account_payload or {})
    if account_currency:
        currencies.add(account_currency)

    invalid = sorted(code for code in currencies if not is_iso_currency(code))
    if invalid:
        raise PortfolioContractError(
            "portfolio currency is not a valid ISO-4217 code: " + ", ".join(invalid)
        )

    if rates is not None:
        missing = sorted(code for code in currencies if rates.get(code) is None)
        if missing:
            raise PortfolioContractError(
                "portfolio FX conversion is not available for: " + ", ".join(missing)
            )


def _account_currency(payload: dict[str, Any]) -> str | None:
    account = payload.get("account")
    if isinstance(account, dict):
        currency = account.get("currency")
        if currency:
            return str(currency).upper()
        aggregate = account.get("aggregated_portfolio")
        if isinstance(aggregate, dict) and aggregate.get("accountCurrency"):
            return str(aggregate["accountCurrency"]).upper()
    cash = payload.get("cash")
    if isinstance(cash, dict):
        currency = cash.get("currencyCode") or cash.get("currency")
        if currency:
            return str(currency).upper()
    return None


def _okx_spot_rows(account_payload: dict[str, Any]) -> list[dict[str, Any]]:
    from src.trading.connectors.okx.spot import spot_wallet

    account = account_payload.get("account")
    try:
        wallet = spot_wallet(account)
    except ValueError as exc:
        raise PortfolioContractError(str(exc)) from exc
    result = []
    stablecoins = {"USDT", "USDC", "FDUSD", "TUSD", "BUSD"}
    for detail in account["details"]:
        symbol = detail["currency"]
        if symbol not in wallet:
            continue
        quantity, value = wallet[symbol]
        result.append(
            {
                "symbol": symbol,
                "quantity": str(quantity),
                "market_value": str(value),
                "currency": "USD",
                "quote_symbol": symbol if symbol in stablecoins else f"{symbol}-USDT",
                "asset_type": "stablecoin" if symbol in stablecoins else "crypto",
                "free": detail.get("available"),
                "used": detail.get("frozen"),
                "source": "spot",
            }
        )
    return result


def _decimal(value: Any) -> Decimal:
    try:
        result = Decimal(str(value or "0"))
        return result if result.is_finite() else Decimal("0")
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")
