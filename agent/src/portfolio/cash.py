"""Cash reconciliation shared by account comparisons and historical snapshots."""

from datetime import date
from decimal import Decimal
import math

from src.research_lab.provenance import evidence_json

from src.paper.fees import decimal
from src.portfolio.iso4217 import is_iso_currency


def cash_breakdown(total, base, evidence, *, paper_close=None):
    """Require signed native balances to explain the independent cash mark.

    Args:
        total: Recorded cash in the valuation currency.
        base: Valuation currency.
        evidence: Stored Paper FX JSON or broker account and FX observation.
        paper_close: Date of a Paper settlement, omitted for broker snapshots.

    Returns:
        Independently reconciled currency legs or None for insufficient evidence.
    """
    try:
        if paper_close is not None:
            from src.paper.ledger import closing_cash_legs

            return closing_cash_legs(evidence_json(evidence), total, base, paper_close)
        account, evidence = evidence
        if not account.get("include_cash") or evidence.get("stale") is not False:
            return None
        amounts = account["reported_cash"]
        if not isinstance(amounts, dict) or not amounts or not isinstance(evidence["rates"], dict):
            return None
        legs = []
        converted = Decimal(0)
        for code, raw in sorted(amounts.items()):
            if not is_iso_currency(code) or code.upper() != code:
                return None
            amount = decimal(raw)
            rate = decimal(evidence["rates"][code])
            if rate <= 0 or (code == base and rate != 1):
                return None
            value = amount / rate
            converted += value
            leg = dict(currency=code, amount=float(amount), value=float(value),
                       rate=float(1 / rate))
            if not all(math.isfinite(v) for k, v in leg.items() if k != "currency"):
                return None
            legs.append(leg)
        check = converted.quantize(Decimal("1e-8"))
        if check != decimal(total):
            return None
        day = evidence.get("as_of")
        if day is not None:
            day = date.fromisoformat(day).isoformat()
        result = dict(basis="reported", legs=legs, rate_date=day)
        details = _cash_disclosures(account.get("balance_details") or [])
        if details:
            result["disclosures"] = details
        return result
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        return None


def _cash_disclosures(balances):
    """Keep broker restrictions separate from the cash included in NAV."""
    result = []
    for balance in balances:
        parent = balance["currency"]
        if not is_iso_currency(parent):
            continue
        for info in balance.get("cash_infos") or []:
            code = info.get("currency")
            if not is_iso_currency(code):
                continue
            row = {}
            for key in ("available_cash", "withdraw_cash", "frozen_cash", "settling_cash"):
                raw = info.get(key)
                if raw is not None:
                    value = float(decimal(raw))
                    if math.isfinite(value):
                        row[key] = value
            if row:
                result.append(dict(reporting_currency=parent.upper(), currency=code.upper(), **row))
    return result


def historical_cash(total, base, evidence, *, paper_close=None):
    """Return the reconciled balances of a single historical observation.

    Args:
        total: Recorded cash in the valuation currency.
        base: Valuation currency.
        evidence: Frozen cash and FX evidence for this observation.
        paper_close: Date of a Paper settlement, omitted for broker snapshots.

    Returns:
        Cash by currency and its base value, or no fields for an unverified date.
    """
    detail = cash_breakdown(total, base, evidence, paper_close=paper_close)
    if not detail:
        return {}
    return {"cash": float(total), "cash_by_currency": {r["currency"]: r["amount"] for r in detail["legs"]}}
