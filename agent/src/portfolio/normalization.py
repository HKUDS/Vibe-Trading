"""Normalization and valuation helpers for connector payloads.

The generic path is the default: any connector whose account and position rows
use the common field names is handled without a line of code here. Two
connectors ship payload shapes the generic reader cannot express and therefore
have dedicated branches:

* ``ibkr`` — the account is a tag/value ``summary`` list, and positions carry
  ``position``/``avg_cost`` with an IB ``sec_type``.
* ``longbridge`` — the account is a per-currency ``balances`` list, and
  positions are market-suffixed symbols with a ``symbol_name``.

Inside the generic path, ``binance`` and ``okx`` additionally classify holdings
as crypto/stablecoin and quote against USDT. Futu uses its explicit
average_cost, because its securities cost_price includes realized gains.
Other connectors fall through unchanged when their field semantics match.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from src.portfolio.wire import wire_number
from src.portfolio.fx import Rates, from_usd, to_usd
from src.trading.types import MARGIN_LIMITS_ONLY, TradingProfile

STABLECOINS = frozenset({"USDT", "USDC", "FDUSD", "TUSD", "BUSD"})

_TRANSPORT_AUTH = {
    "remote_mcp": ("OAuth", "automatic"),
    "local_tws": ("Local broker session", "session"),
    "broker_sdk": ("API credentials", "provider_managed"),
    "local_plugin": ("Local connector", "provider_managed"),
}


_VENUE_SUFFIX = {
    "NYSE": "US", "NASDAQ": "US", "ARCA": "US", "AMEX": "US",
    "SEHK": "HK", "HKEX": "HK", "TSX": "TO", "TSXV": "V", "LSE": "L",
    "NSE": "NS", "BSE": "BO", "SSE": "SH", "SZSE": "SZ",
}
_LOADER_MARKET_SUFFIXES = frozenset("US HK SZ SH BJ KS KQ NS BO TO V T L BA SA VN TW TWO DE PA AS MI SW WA ST".split())
# Futu reports codes market-first (``HK.00700``, ``US.AAPL``); the rest of the
# portfolio layer and the loaders use the suffix form (``00700.HK``).
_PREFIX_MARKETS = ("US", "HK", "SH", "SZ", "BJ")


def _suffix_form(symbol: str) -> str:
    """Rewrite a market-prefixed code (``HK.00700``) to suffix form (``00700.HK``).

    Args:
        symbol: Upper-cased connector symbol.

    Returns:
        The suffix-form symbol, or ``symbol`` unchanged when it carries no
        market prefix.
    """
    prefix, dot, code = symbol.partition(".")
    if dot and prefix in _PREFIX_MARKETS and code:
        return f"{code}.{prefix}"
    return symbol


def listing_symbol(position: dict[str, Any]) -> str | None:
    """Map one held position onto a symbol the market-data loaders accept.

    The loader chain routes on the market suffix, so the connector-reported
    ticker is used as-is when it already carries one (``700.HK``,
    ``600519.SH``) and is qualified from the position's currency/market
    otherwise (IBKR reports a bare ``AAPL``, which would be read as an
    A-share code). A symbol whose market cannot be established is not
    guessed at.

    Args:
        position: A valued position row from a stored snapshot.

    Returns:
        A loader-routable symbol, or ``None`` when the market is unknown.
    """
    if position.get("instrument_id_kind") or position.get("source_kind") == "extraetf":
        return None  # An ISIN or exported pair is not an observed listing/venue.
    symbol = _suffix_form(str(position.get("symbol") or "").strip().upper())
    if not symbol:
        return None
    from backtest.engines._market_hooks import code_currency, matched_market

    currency = str(position.get("price_currency") or position.get("currency") or "").strip().upper()
    market = str(position.get("market") or "").strip().upper()
    venue = _VENUE_SUFFIX.get(market, market if market in _LOADER_MARKET_SUFFIXES else None)
    head, _, suffix = symbol.rpartition(".")
    if head and suffix in _LOADER_MARKET_SUFFIXES:
        if venue and venue != suffix:
            return None
    else:
        if not venue and market in {"", "SMART", "IBKR", "ALPACA", "ROBINHOOD", "TIGER", "LONGBRIDGE", "FUTU"}:
            if currency == "USD" and symbol.isalpha():
                venue = "US"
            elif currency == "HKD" and symbol.isdigit():
                venue = "HK"
        if not venue or (venue == "US" and "." in symbol and suffix not in {"A", "B"}):
            return None
        if venue == "HK" and symbol.isdigit():
            symbol = symbol.zfill(4)
        symbol = f"{symbol}.{venue}"
    if not matched_market(symbol) or (currency and code_currency(symbol) != currency):
        return None
    return symbol


def unresolved_ticker(position: dict[str, Any]) -> str:
    """Extract a possible ticker only for suppressing ambiguous change alerts.

    Args:
        position: One holding whose listing or asset class was not established.

    Returns:
        Ticker without a known exchange suffix. It cannot establish a listing.
    """
    raw = _suffix_form(str(position.get("symbol") or "").strip().upper())
    head, _, suffix = raw.rpartition(".")
    return head if suffix in _LOADER_MARKET_SUFFIXES else raw


def _decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        if value is None or value == "":
            return default
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def _optional_cost(value: Any) -> float | None:
    """Keep an explicitly reported zero separate from absent or unusable cost."""
    cost = _decimal(value, Decimal("NaN"))
    if not cost.is_finite():
        return None
    try:
        return wire_number(cost)
    except InvalidOperation:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_position(broker: str, row: dict[str, Any]) -> dict[str, Any]:
    """Convert a connector position row to the portfolio wire shape.

    Args:
        broker: The connector key, used only to select a dedicated payload
            shape; unknown connectors take the generic path.
        row: One raw position row as the connector reported it.

    Returns:
        A position dict in the portfolio wire shape, unpriced fields left as
        ``None`` rather than guessed.
    """
    if broker == "etoro" and "contract_exposure_usd" in row:
        units, exposure = wire_number(row["quantity"]), wire_number(row["contract_exposure_usd"])
        if not units or not exposure:
            raise ValueError("eToro exposure is below portfolio precision. Review the position separately.")
        return {
            "broker": broker, "symbol": row["symbol"], "name": row["symbol"],
            "instrument_id": row["instrument_id"], "instrument_id_kind": "etoro",
            "market": "ETORO", "asset_type": "contract", "currency": "USD",
            "quantity": units, "cost_price": None, "market_price": None,
            "contract_exposure_usd": exposure, "updated_at": _now(),
        }
    if broker == "mt5":
        if "ticket" not in row or row.get("side") not in ("buy", "sell"):
            raise ValueError("MT5 requires a position ticket and direction. Refresh positions.")
        lots = _decimal(row["volume"])
        sign = -1 if row["side"] == "sell" else 1
        notional = _decimal(row.get("market_value"))
        return {
            "broker": broker, "symbol": row["symbol"], "name": row["symbol"],
            "market": "MT5", "asset_type": "contract", "currency": "USD",
            "quantity": wire_number(sign * lots), "cost_price": None, "market_price": None,
            "contract_exposure_usd": wire_number(sign * notional) if notional.is_finite() and notional > 0 else None,
            "updated_at": _now(),
        }
    if broker == "ibkr":
        symbol = str(row.get("symbol") or row.get("local_symbol") or "").upper()
        sec_type = str(row.get("sec_type") or "STK").upper()
        market_price = _decimal(row.get("market_price", row.get("current_price")))
        return {
            "broker": broker,
            "symbol": symbol,
            "quote_symbol": symbol,
            "name": symbol,
            "asset_type": "etf" if sec_type == "ETF" else "stock",
            "market": str(row.get("exchange") or ""),
            "exchange": row.get("exchange"),
            "currency": str(row.get("currency") or "USD").upper(),
            "quantity": wire_number(_decimal(row.get("position", row.get("quantity")))),
            "cost_price": _optional_cost(row.get("avg_cost", row.get("average_cost"))),
            "market_price": wire_number(market_price) if market_price > 0 else None,
            "source_market_value": row.get("market_value"),
            "source_unrealized_pnl": row.get("unrealized_pnl"),
            "contract_id": row.get("contract_id") or row.get("con_id"),
            "updated_at": _now(),
        }
    if broker == "longbridge":
        symbol = str(row.get("symbol") or "").upper()
        market = str(row.get("market") or symbol.rsplit(".", 1)[-1]).upper()
        if row.get("asset_type") == "fund":
            return {
                "broker": broker, "symbol": symbol, "name": str(row.get("symbol_name") or symbol),
                "instrument_id_kind": "longbridge_fund", "instrument_id": symbol,
                "asset_type": "fund", "market": "FUND", "currency": str(row["currency"]).upper(),
                "quantity": wire_number(_decimal(row["quantity"])), "cost_price": row["cost_price"],
                "market_price": row.get("market_price"), "price_as_of": row.get("price_as_of"),
                "updated_at": _now(),
            }
        return {
            "broker": broker,
            "symbol": symbol,
            "quote_symbol": symbol,
            "name": str(row.get("symbol_name") or symbol),
            "asset_type": "stock",
            "market": market,
            "currency": str(row.get("currency") or "USD").upper(),
            "quantity": wire_number(_decimal(row.get("quantity"))),
            "cost_price": _optional_cost(row.get("cost_price")),
            "updated_at": _now(),
        }

    symbol = str(row.get("symbol") or row.get("code") or row.get("ticker") or "").upper()
    source = str(row.get("source") or ("spot" if broker == "binance" else "account"))
    market = str(row.get("market") or row.get("exchange") or broker).upper()
    currency = str(row.get("currency") or "").upper()
    if not currency:
        currency = (
            "HKD"
            if symbol.endswith(".HK") or symbol.startswith("HK.")
            else "CNY"
            if symbol.startswith(("SH.", "SZ.", "BJ."))
            else "USD"
        )
    quantity = _decimal(
        row.get(
            "quantity",
            row.get(
                "qty",
                row.get(
                    "position",
                    row.get("position_qty", row.get("volume", row.get("units"))),
                ),
            ),
        )
    )
    cost = _decimal(
        row.get(
            "cost_price",
            row.get(
                "average_cost",
                row.get(
                    "avg_cost",
                    row.get(
                        "avg_entry_price",
                        row.get(
                            "average_price",
                            row.get("price_open", row.get("open_rate")),
                        ),
                    ),
                ),
            ),
        )
    )
    if broker == "futu":
        # Futu's cost_price is diluted by realized gains, not the remaining
        # position's purchase cost. Never derive unrealized P&L from it.
        # If neither average_cost nor unrealized_pl was reported, P&L stays
        # unavailable; the connector still preserves both raw cost bases.
        cost = _decimal(row.get("average_cost"))
    market_price = _decimal(
        row.get(
            "market_price",
            row.get("current_price", row.get("ltp", row.get("price_current"))),
        )
    )
    source_market_value = row.get("market_value", row.get("market_val", row.get("value")))
    if broker == "okx" and (wire_number(quantity) == 0 or wire_number(_decimal(source_market_value)) == 0):
        raise ValueError("OKX spot units or USD value exceed portfolio precision. Check the balance detail.")
    signed_short = broker == "futu" and quantity < 0 and _decimal(source_market_value) < 0
    if market_price <= 0 and quantity != 0 and (_decimal(source_market_value) > 0 or signed_short):
        market_price = abs(_decimal(source_market_value) / quantity)
    sec_type = str(row.get("sec_type") or "").upper()
    declared_asset_type = str(row.get("asset_type") or "").strip().lower()
    crypto = broker in {"binance", "okx"} or declared_asset_type in {
        "crypto",
        "stablecoin",
    }
    asset_type = declared_asset_type or (
        "stablecoin" if symbol in STABLECOINS else "crypto" if crypto else "etf" if sec_type == "ETF" else "stock"
    )
    return {
        "broker": broker,
        "symbol": symbol,
        "quote_symbol": str(row.get("quote_symbol") or (f"{symbol}/USDT" if broker == "binance" else symbol)),
        "name": str(
            row.get("name")
            or row.get("symbol_name")
            or (f"{symbol} (Simple Earn)" if source == "simple_earn_flexible" else symbol)
        ),
        "asset_type": asset_type,
        "market": market,
        "currency": currency,
        "quantity": wire_number(quantity),
        "cost_price": wire_number(cost) if cost > 0 else None,
        "market_price": wire_number(market_price) if market_price > 0 else None,
        "price_currency": str(row.get("price_currency") or currency).upper(),
        "source_market_value": source_market_value,
        **({"wallet_currency": row["wallet_currency"]} if broker == "trading212" and row.get("wallet_currency") else {}),
        "source_unrealized_pnl": row.get(
            "unrealized_pnl",
            row.get("unrealized_pl", row.get("pnl", row.get("profit"))),
        ),
        "free": row.get("free"),
        "used": row.get("used"),
        "source": source,
        "updated_at": _now(),
    }


def value_position(row: dict[str, Any], *, rates: Rates, include_cny: bool = True) -> dict[str, Any]:
    """Calculate USD/CNY market value and unrealized P/L.

    Args:
        include_cny: Omit the CNY figure on a local Paper view without a verified cross.
        row: A normalized position row; it is updated in place.
        rates: Currency units per USD used to convert non-USD rows. A row in a
            valid ISO currency without a rate fails closed here instead of
            being priced as USD.

    Returns:
        The same row, with ``priced``, ``market_value_usd``,
        ``market_value_cny`` and ``unrealized_pnl_usd`` filled in and the
        connector-only fields dropped.
    """
    price = _decimal(row.get("market_price"))
    quantity = _decimal(row.get("quantity"))
    currency = str(row.get("price_currency") or row.get("currency") or "USD").upper()
    priced = price > 0
    market_usd = to_usd(quantity * price, currency, rates) if priced else Decimal("0")
    if row.get("broker") == "okx":
        market_usd = _decimal(row["source_market_value"])
        if quantity <= 0 or market_usd <= 0:
            raise ValueError("Check OKX spot units and USD equity precision.")
        row["market_price"] = float(market_usd / quantity)
        priced = True
    cost = _decimal(row.get("cost_price"))
    source_pnl = row.get("source_unrealized_pnl")
    pnl_usd = None
    if priced:
        if source_pnl is None or (isinstance(source_pnl, str) and not source_pnl.strip()):
            if cost > 0:
                pnl_usd = to_usd((price - cost) * quantity, currency, rates)
        else:
            # A malformed broker result cannot establish a zero gain or a
            # reliable currency basis for a replacement calculation.
            reported = _decimal(source_pnl, Decimal("NaN"))
            if reported.is_finite():
                pnl_usd = to_usd(reported, row.get("wallet_currency") or currency, rates)
    row.update(
        priced=priced,
        market_value_usd=wire_number(market_usd),
        market_value_cny=wire_number(from_usd(market_usd, "CNY", rates)) if include_cny else None,
        unrealized_pnl_usd=wire_number(pnl_usd) if pnl_usd is not None else None,
    )
    for key in (
        "quote_symbol",
        "exchange",
        "source_market_value",
        "source_unrealized_pnl",
        "wallet_currency",
        "contract_id",
    ):
        row.pop(key, None)
    return row


def _to_usd(value: Decimal, currency: str, rates: Rates) -> Decimal:
    return to_usd(value, currency, rates)


def account_total_usd(
    broker: str,
    account: dict[str, Any],
    rates: Rates,
    fallback: Decimal = Decimal("0"),
) -> Decimal:
    """Extract a connector-reported net liquidation value.

    Args:
        broker: The connector key selecting the account payload shape.
        account: The raw account payload.
        rates: Currency units per USD for non-USD balances.
        fallback: Value returned when the connector reports no total, so a
            missing figure never silently becomes zero.

    Returns:
        The account's total value in USD.
    """
    if broker in MARGIN_LIMITS_ONLY:
        raise ValueError("Margin limits cannot establish account equity. Read positions separately.")
    if broker == "futu":
        assets = account.get("assets")
        if not isinstance(assets, list) or len(assets) != 1 or not isinstance(assets[0], dict):
            raise ValueError("Expected one consolidated OpenD funds row. Check the selected account.")
        value = _decimal(assets[0].get("total_assets"), Decimal("NaN"))
        currency = str(assets[0].get("currency") or "").upper()
        if not value.is_finite() or not currency:
            raise ValueError("Missing OpenD net assets or currency. Refresh the selected account.")
        return _to_usd(value, currency, rates)
    if broker == "longbridge":
        total = Decimal("0")
        for row in account.get("balances", []):
            total += _to_usd(
                _decimal(row.get("net_assets")),
                str(row.get("currency") or "USD").upper(),
                rates,
            )
        return total
    if broker == "ibkr":
        # Local TWS and official MCP each return one base-currency NAV.
        summary = [row for row in account.get("summary", []) if row.get("tag") == "NetLiquidation"]
        if len(summary) != 1 or not summary[0].get("currency"):
            raise ValueError("Check the IBKR account net liquidation and currency.")
        value = Decimal(str(summary[0]["value"]))
        if not value.is_finite():
            raise ValueError("IBKR net liquidation must be finite.")
        return _to_usd(value, summary[0]["currency"], rates)
    nested = account.get("account") if isinstance(account.get("account"), dict) else {}
    currency = str(nested.get("currency") or "USD").upper()
    if broker == "upbit":
        return fallback + _to_usd(_decimal(nested["cash"]), "KRW", rates)
    if broker == "etoro":
        aggregate = nested.get("aggregated_portfolio") or {}
        value = _decimal((aggregate.get("accountTotals") or {}).get("accountTotalValue"), Decimal("NaN"))
        if aggregate.get("accountCurrency") != "USD" or not value.is_finite():
            raise ValueError("Missing eToro USD equity. Refresh the aggregate portfolio.")
        return value
    if broker == "mt5":
        equity = _decimal(nested.get("equity"), Decimal("NaN"))
        if not equity.is_finite() or not str(nested.get("currency") or "").strip():
            raise ValueError("Missing MT5 equity or deposit currency. Check the terminal and refresh.")
        return _to_usd(equity, currency, rates)
    if broker == "kis":
        equity = _decimal(nested.get("equity"), Decimal("NaN"))
        if not equity.is_finite() or currency != "KRW":
            raise ValueError("Missing KIS domestic net assets. Check the balance response and refresh.")
        return _to_usd(equity, currency, rates)
    if broker in {"alpaca", "trading212"}:
        raw = nested.get("equity")
        if raw is None:
            raw = nested.get("portfolio_value")
        value = _decimal(raw, Decimal("NaN"))
        if not value.is_finite() or not str(nested.get("currency") or "").strip():
            label = "Alpaca" if broker == "alpaca" else "Trading 212"
            raise ValueError(f"Missing or invalid {label} equity or currency. Check the account and refresh.")
        return _to_usd(value, currency, rates)
    for key in ("portfolio_value", "total_equity", "equity"):
        value = _decimal(nested.get(key))
        if value > 0:
            return _to_usd(value, currency, rates)
    total = Decimal("0")
    for row in account.get("assets", []):
        value = _decimal(row.get("net_liquidation", row.get("total_assets", row.get("equity"))))
        total += _to_usd(value, str(row.get("currency") or currency).upper(), rates)
    # A Tiger summary has a validated net liquidation value. Zero or debt
    # must not turn into the gross value of the priced holdings.
    if broker == "tiger" and account.get("assets"):
        return total
    return total if total > 0 else fallback


def account_balance_details(broker: str, account: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose reported cash legs and financing without adding them to totals.

    Args:
        broker: Connector whose balance schema is being read.
        account: Connector-reported account payload.

    Returns:
        Balance disclosures in their original currencies; unavailable amounts
        remain None, and negative balances retain their sign.
    """
    if broker == "futu":
        return [
            {"currency": row["currency"], "cash_infos": row["cash_infos"],
             "max_finance_amount": None, "remaining_finance_amount": None}
            for row in account["assets"] if row.get("cash_infos")
        ]
    if broker != "longbridge":
        return []

    def amount(value: Any) -> float | None:
        parsed = _decimal(value, Decimal("NaN"))
        return float(parsed) if parsed.is_finite() else None

    details = []
    for row in account.get("balances", []):
        details.append({
            "currency": row.get("currency"),
            "max_finance_amount": amount(row.get("max_finance_amount")),
            "remaining_finance_amount": amount(row.get("remaining_finance_amount")),
            "cash_infos": [
                {
                    "currency": cash.get("currency"),
                    **{key: amount(cash.get(key)) for key in (
                        "available_cash", "withdraw_cash", "frozen_cash", "settling_cash"
                    )},
                }
                for cash in row.get("cash_infos") or []
            ],
        })
    return details


def reported_cash(broker: str, account: dict[str, Any]) -> dict[str, str] | None:
    """Capture explicit cash amounts by reporting currency before USD conversion.

    Args:
        broker: Connector selecting the account schema.
        account: Connector account payload used in valuation.

    Returns:
        Exact decimal amounts or None for missing or ambiguous disclosures.
        A reporting currency need not be the underlying deposit currency.
    """
    nested = account.get("account")
    if broker == "longbridge":
        rows = [(r.get("currency"), r.get("total_cash")) for r in account.get("balances", [])]
    elif broker == "futu":
        # A consolidated HKD amount cannot explain FX on native cash.
        # The change analysis checks that the disclosed legs reconcile.
        rows = [(leg.get("currency"), leg.get("balance"))
                for asset in account.get("assets", []) for leg in asset.get("cash_infos", [])]
    elif broker == "ibkr":
        rows = [(r.get("currency"), r.get("value")) for r in account.get("summary", [])
                if str(r.get("tag")).lower() in {"totalcashvalue", "cashbalance"}]
        # A USD summary may already consolidate the foreign legs.
        if len(rows) > 1 and any(str(code).upper() == "USD" for code, _ in rows):
            return None
    elif isinstance(nested, dict) and "cash" in nested:
        rows = [(nested.get("currency"), nested["cash"])]
        if account.get("assets") and _decimal(nested["cash"]) <= 0:
            return None
    else:
        rows = [(r.get("currency"), r.get("cash", r.get("cash_balance"))) for r in account.get("assets", [])]
    amounts = {}
    for code, value in rows:
        unit = str(code or "").upper()
        amount = _decimal(value, Decimal("NaN"))
        if not unit or unit in amounts or not amount.is_finite():
            return None
        amounts[unit] = str(amount)
    return amounts or None


def account_cash_usd(broker: str, account: dict[str, Any], rates: Rates) -> Decimal:
    """Return broker-reported cash without guessing from missing quotes.

    Args:
        broker: The connector key selecting the account payload shape.
        account: The raw account payload.
        rates: Currency units per USD for non-USD balances.

    Returns:
        Cash in USD, never negative and never inferred from an unpriced
        position.
    """
    rows = account.get("balances", []) if broker == "longbridge" else []
    if rows:
        return max(
            Decimal("0"),
            sum(
                (
                    _to_usd(
                        _decimal(row.get("total_cash")),
                        str(row.get("currency") or "USD").upper(),
                        rates,
                    )
                    for row in rows
                ),
                Decimal("0"),
            ),
        )
    if broker == "ibkr":
        candidates: dict[str, Decimal] = {}
        for row in account.get("summary", []):
            if str(row.get("tag") or "").lower() in {"totalcashvalue", "cashbalance"}:
                currency = str(row.get("currency") or "USD").upper()
                candidates[currency] = max(candidates.get(currency, Decimal("0")), _decimal(row.get("value")))
        if "USD" in candidates:
            return max(Decimal("0"), candidates["USD"])
        return max(
            Decimal("0"),
            sum(
                (_to_usd(value, currency, rates) for currency, value in candidates.items()),
                Decimal("0"),
            ),
        )
    nested = account.get("account") if isinstance(account.get("account"), dict) else {}
    currency = str(nested.get("currency") or "USD").upper()
    nested_cash = _decimal(nested.get("cash"))
    if nested_cash > 0:
        return _to_usd(nested_cash, currency, rates)
    return max(
        Decimal("0"),
        sum(
            (
                _to_usd(
                    _decimal(row.get("cash", row.get("cash_balance"))),
                    str(row.get("currency") or currency).upper(),
                    rates,
                )
                for row in account.get("assets", [])
            ),
            Decimal("0"),
        ),
    )


def auth_metadata(profile: TradingProfile) -> dict[str, Any]:
    """Return public profile metadata without inferring broker-side key permissions.

    Args:
        profile: The connector profile backing a portfolio source.

    Returns:
        The authentication method, renewal model, read-only flag and the
        profile's own notes.
    """
    method, renewal = _TRANSPORT_AUTH.get(
        profile.transport,
        (profile.transport.replace("_", " ").title(), "provider_managed"),
    )
    return {
        "method": method,
        "renewal": renewal,
        "readonly": profile.readonly,
        "detail": profile.notes or "Read-only connector profile.",
    }
