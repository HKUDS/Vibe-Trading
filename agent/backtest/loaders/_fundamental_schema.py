"""Unified fundamental field schema and SEC XBRL concept aliases.

This module is deliberately metadata-only. Callers use ``SEC_CONCEPT_MAP`` to
extract sparse reported facts; when no concept hits, the caller must emit NaN
for that field and log the missing alias coverage. This module does not log or
fabricate fallback values.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from typing import Literal

import pandas as pd

FieldKind = Literal["raw", "derived"]
RawFieldSpec = dict[str, object]
DerivedCompute = Callable[[dict[str, pd.Series]], pd.Series]
DerivedFieldSpec = dict[str, object]


def _safe_divide(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Divide two aligned series, returning NaN where the denominator is zero."""
    clean_denominator = denominator.astype("float64").mask(denominator == 0)
    return numerator.astype("float64") / clean_denominator


def _lag_365d(series: pd.Series) -> pd.Series:
    """Look up each row's value from ~1 year earlier via an as-of match.

    A row-positional .shift(1) only reproduces a year-over-year lag when
    every row already sits exactly one annual period apart. The real pipeline
    (backtest.loaders.fundamentals_loader.load_fundamental_panel) densifies
    every dependency to the daily price index before a derived field runs, so
    a positional shift there compares yesterday to today, not this year to
    last -- reading as a flat 0% on ordinary days and a spurious one-day spike
    whenever a new filing updates the forward-filled value.
    """
    shifted_index = series.index - pd.Timedelta(days=365)
    lagged = series.reindex(shifted_index, method="ffill")
    lagged.index = series.index
    return lagged


RAW_FIELDS: dict[str, RawFieldSpec] = {
    "revenue": {
        "statement": "IS",
        "description": "Revenue / net sales.",
    },
    "cogs": {
        "statement": "IS",
        "description": "Cost of goods sold or cost of revenue.",
    },
    "gross_profit": {
        "statement": "IS",
        "description": "Gross profit; derived as revenue minus cogs when not directly reported.",
        "dependencies": ["revenue", "cogs"],
        "compute": lambda data: data["revenue"] - data["cogs"],
    },
    "operating_income": {
        "statement": "IS",
        "description": "Operating income or loss.",
    },
    "net_income": {
        "statement": "IS",
        "description": "Net income or loss attributable to the reporting entity.",
    },
    "total_assets": {
        "statement": "BS",
        "description": "Total assets.",
    },
    "total_equity": {
        "statement": "BS",
        "description": "Total shareholders' equity.",
    },
    "total_debt": {
        "statement": "BS",
        "description": "Interest-bearing debt; aggregate debt concept when present, otherwise loader may union current and noncurrent debt concepts.",
    },
    "cash": {
        "statement": "BS",
        "description": "Cash and cash equivalents.",
    },
    "shares_diluted": {
        "statement": "IS/cover",
        "description": "Weighted-average diluted shares outstanding.",
    },
    "cfo": {
        "statement": "CF",
        "description": "Net cash provided by or used in operating activities.",
    },
    "capex": {
        "statement": "CF",
        "description": "Capital expenditures for property, plant, equipment, and similar productive assets.",
    },
}


# Ordered by priority. SEC extraction should union concepts across aliases, then
# keep the first filed value per period_end for PIT safety. The revenue order is
# intentionally new-standard first: recent AAPL filings report revenue under
# RevenueFromContractWithCustomer... rather than the old Revenues concept.
SEC_CONCEPT_MAP: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ],
    "cogs": [
        "CostOfGoodsAndServicesSold",
        "CostOfRevenue",
        "CostOfGoodsSold",
    ],
    "gross_profit": [
        "GrossProfit",
    ],
    "operating_income": [
        "OperatingIncomeLoss",
    ],
    "net_income": [
        "NetIncomeLoss",
        "ProfitLoss",
    ],
    "total_assets": [
        "Assets",
    ],
    "total_equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    # US-GAAP has both aggregate and split debt concepts. Prefer aggregate debt
    # when reported; otherwise a future loader should combine current and
    # noncurrent concepts instead of treating one leg as total debt.
    "total_debt": [
        "LongTermDebtAndFinanceLeaseObligations",
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebt",
        "LongTermDebtNoncurrent",
        "LongTermDebtCurrent",
        "DebtCurrent",
        "ShortTermBorrowings",
    ],
    # Cash concept choice varies by industry and restricted-cash presentation.
    # The first concept is the common operating-company aggregate; the rest keep
    # banks and restricted-cash filers from hard-missing in Phase 1.
    "cash": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "Cash",
        "CashAndDueFromBanks",
    ],
    # Basic shares are not diluted shares, even when rounded EPS values match.
    # Missing diluted counts remain unavailable instead of guessing dilution.
    "shares_diluted": [
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "WeightedAverageDilutedSharesOutstanding",
    ],
    "cfo": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    # Capex is usually reported as PPE purchases. Some filers include broader
    # productive-asset or PPE-plus-intangibles concepts; they are lower priority
    # because they may not be strictly comparable to plain PPE capex.
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets",
        "CapitalExpendituresIncurredButNotYetPaid",
    ],
}


DERIVED_FIELDS: dict[str, DerivedFieldSpec] = {
    "roe": {
        "dependencies": ["net_income", "total_equity"],
        "compute": lambda data: _safe_divide(data["net_income"], data["total_equity"]),
    },
    "roa": {
        "dependencies": ["net_income", "total_assets"],
        "compute": lambda data: _safe_divide(data["net_income"], data["total_assets"]),
    },
    "gross_profitability": {
        "dependencies": ["gross_profit", "total_assets"],
        "compute": lambda data: _safe_divide(data["gross_profit"], data["total_assets"]),
    },
    # Year-over-year growth, looked up by calendar lag (see _lag_365d) rather
    # than row position, since the real pipeline feeds this a daily-densified
    # panel, not one row per annual period_end.
    "asset_growth": {
        "dependencies": ["total_assets"],
        "compute": lambda data: _safe_divide(
            data["total_assets"].astype("float64"),
            _lag_365d(data["total_assets"].astype("float64")),
        )
        - 1,
    },
    # Year-over-year revenue growth, looked up by the same calendar lag as
    # asset_growth (see _lag_365d) rather than row position, since the real
    # pipeline feeds this a daily-densified panel, not one row per annual
    # period_end.
    "revenue_growth": {
        "dependencies": ["revenue"],
        "compute": lambda data: _safe_divide(
            data["revenue"].astype("float64"),
            _lag_365d(data["revenue"].astype("float64")),
        )
        - 1,
    },
    # Year-over-year earnings growth, sign-safe: the denominator is the
    # ABSOLUTE value of the lagged net_income, so a negative prior year does
    # not flip the growth sign (NI -10 -> +5 must read as positive growth).
    # A zero or NaN lag yields NaN via _safe_divide's zero-masking. Calendar
    # lag for the same daily-densified-panel reason as asset_growth above.
    "earnings_growth": {
        "dependencies": ["net_income"],
        "compute": lambda data: _safe_divide(
            data["net_income"].astype("float64")
            - _lag_365d(data["net_income"].astype("float64")),
            _lag_365d(data["net_income"].astype("float64")).abs(),
        ),
    },
    "accruals": {
        "dependencies": ["net_income", "cfo", "total_assets"],
        "compute": lambda data: _safe_divide(
            data["net_income"] - data["cfo"],
            data["total_assets"],
        ),
    },
    "leverage": {
        "dependencies": ["total_debt", "total_equity"],
        "compute": lambda data: _safe_divide(data["total_debt"], data["total_equity"]),
    },
}

# Price-dependent value factors need market_cap = price * shares and therefore
# live in factor files after fundamental and price panels have been aligned.
# Do not add earnings_yield or book_to_market to DERIVED_FIELDS here.


# Names callers commonly reach for that are not schema fields. Each maps to
# the supported field to use instead, or to how to build it from supported
# fields. Price-dependent ratios are not computable here at all (see the note
# above about market_cap), so their hint says so instead of pointing nowhere.
_FIELD_HINTS: dict[str, str] = {
    "equity": "use total_equity",
    "shareholders_equity": "use total_equity",
    "stockholders_equity": "use total_equity",
    "book_value": "use total_equity",
    "assets": "use total_assets",
    "debt": "use total_debt",
    "sales": "use revenue",
    "net_sales": "use revenue",
    "total_revenue": "use revenue",
    "cost_of_revenue": "use cogs",
    "operating_profit": "use operating_income",
    "ebit": "use operating_income",
    "net_profit": "use net_income",
    "operating_cash_flow": "use cfo",
    "cash_from_operations": "use cfo",
    "capital_expenditure": "use capex",
    "cash_and_equivalents": "use cash",
    "shares_outstanding": "use shares_diluted",
    "diluted_shares": "use shares_diluted",
    "free_cash_flow": "derive as cfo - capex",
    "fcf": "derive as cfo - capex",
    "eps": "derive as net_income / shares_diluted",
    "diluted_eps": "derive as net_income / shares_diluted",
    "book_value_per_share": "derive as total_equity / shares_diluted",
    "bvps": "derive as total_equity / shares_diluted",
    "gross_margin": "derive as gross_profit / revenue",
    "operating_margin": "derive as operating_income / revenue",
    "net_margin": "derive as net_income / revenue",
    "debt_to_equity": "use leverage",
}
_PRICE_DEPENDENT = (
    "pe_ratio", "pe", "pb_ratio", "pb", "ps_ratio", "peg", "peg_ratio",
    "dividend_yield", "market_cap", "earnings_yield", "book_to_market", "ev_ebitda",
)
for _name in _PRICE_DEPENDENT:
    _FIELD_HINTS[_name] = (
        "price-dependent, not a filed fundamental; combine market data with "
        "net_income / total_equity / shares_diluted, or read it from a stock profile"
    )


def suggest_field(field: str) -> str | None:
    """Return a hint for an unsupported field name, or None if none applies.

    Args:
        field: A field name that ``resolve_field`` does not recognize.

    Returns:
        A short hint such as ``"use total_equity"``, or None.
    """
    key = field.strip().lower().removeprefix("fund:")
    if key in _FIELD_HINTS:
        return _FIELD_HINTS[key]
    close = difflib.get_close_matches(key, list_supported_fields(), n=1, cutoff=0.75)
    return f"use {close[0]}" if close else None


def unknown_field_message(field: str) -> str:
    """Build the error text for an unsupported field, with a hint and the valid names."""
    hint = suggest_field(field)
    hint_text = f" ({hint})" if hint else ""
    return (
        f"unknown fundamental field: {field}{hint_text}. "
        f"Supported fields: {', '.join(list_supported_fields())}"
    )


def resolve_field(field: str) -> tuple[FieldKind, RawFieldSpec | DerivedFieldSpec]:
    """Resolve a supported fundamental field to its schema entry.

    Args:
        field: Unified fundamental field name.

    Returns:
        A ``("raw", spec)`` or ``("derived", spec)`` tuple.

    Raises:
        ValueError: If ``field`` is not part of the unified schema.
    """
    if field in RAW_FIELDS:
        return "raw", RAW_FIELDS[field]
    if field in DERIVED_FIELDS:
        return "derived", DERIVED_FIELDS[field]
    raise ValueError(unknown_field_message(field))


def list_supported_fields() -> list[str]:
    """Return all supported raw and schema-derived fundamental field names."""
    return sorted(set(RAW_FIELDS) | set(DERIVED_FIELDS))


__all__ = [
    "DERIVED_FIELDS",
    "RAW_FIELDS",
    "SEC_CONCEPT_MAP",
    "list_supported_fields",
    "resolve_field",
    "suggest_field",
    "unknown_field_message",
]
