"""Resolve one public, issuer-bound SEC financial filing into project facts."""

from datetime import date
import re

from backtest.loaders import sec_edgar_client as sec, sec_frames
from .financial_facts import SCHEMA_VERSION
from .store import now_iso
from .thesis_review import instant


_CONCEPTS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "diluted_shares": ("WeightedAverageNumberOfDilutedSharesOutstanding",),
}

# These are reported points, not inputs inferred for a three-statement model.
# LongTermDebt includes the current portion for some issuers. Keep it distinct
# from the explicitly noncurrent tag so a consumer cannot add it twice.
_INSTANT_CONCEPTS = {
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "short_investments": ("ShortTermInvestments",),
    "short_debt": ("ShortTermBorrowings",),
    "current_debt": ("LongTermDebtCurrent",),
    "long_debt": ("LongTermDebtNoncurrent",),
    "long_term_debt_total": ("LongTermDebt",),
    "ppe": ("PropertyPlantAndEquipmentNet",),
    "accounts_receivable": ("AccountsReceivableNetCurrent",),
    "inventory": ("InventoryNet",),
    "accounts_payable": ("AccountsPayableCurrent",),
    "paid_in_capital": ("CommonStocksIncludingAdditionalPaidInCapital",),
    "retained_earnings": ("RetainedEarningsAccumulatedDeficit",),
    "stockholders_equity": ("StockholdersEquity",),
}


def filing_facts(payload, instruments):
    """Use only current-period USD facts actually filed under the exact original or amended filing accession."""
    from src.tools.sec_filings_tool import _parse_filings
    from requests import RequestException

    required = {"subject", "sec_accession"}
    if not required <= payload.keys() or payload.keys() - required - {"cumulative_income"}:
        raise ValueError("Supply subject, sec_accession and optionally cumulative_income. "
                         "Keep manual facts in a separate revision.")
    cumulative = payload.get("cumulative_income", False)
    if type(cumulative) is not bool:
        raise ValueError("cumulative_income must be true or false")
    symbol, accession = payload["subject"], payload["sec_accession"]
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}\.US", symbol):
        raise ValueError("choose one qualified US listing")
    if instruments and symbol not in instruments:
        raise ValueError("instrument outside idea")
    if not isinstance(accession, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        raise ValueError("choose an SEC accession from the issuer's 10-Q or 10-K list")
    try:
        cik = sec.cik_for(symbol[:-3])
        if not cik:
            raise ValueError("unknown SEC issuer")
        filings = _parse_filings(sec.get_submissions(cik), None, cik, accession_number=accession)
        if len(filings) != 1 or filings[0]["form"] not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
            raise ValueError("choose an indexed 10-Q, 10-K or corresponding /A amendment for this issuer, not an earnings-release 8-K")
        filing = filings[0]
        if not all(filing.get(k) for k in ("accepted_at", "report_date", "document_url")):
            raise ValueError("filing lacks precise SEC acceptance, report date or document URL")
        data = sec.get_company_facts(cik)
    except RequestException as exc:
        raise ValueError("SEC source unavailable. Retry later or import the dated original locally.") from exc
    received = now_iso()
    end, available = filing["report_date"], filing["accepted_at"]
    if (int(data["cik"]) != int(cik) or not date.fromisoformat(end) <= instant(available).date()
            or instant(available) > instant(received)):
        raise ValueError("check SEC issuer and dates")
    source = dict(id=accession, url=filing["document_url"], available_at=available,
                  retrieved_at=received, method="SEC Companyfacts XBRL", cik=cik, form=filing["form"])
    concepts = data["facts"].get("us-gaap", {})
    annual = filing["form"] in ("10-K", "10-K/A")
    facts = []
    for metric, tags in _CONCEPTS.items():
        found = {}
        unit = "shares" if metric == "diluted_shares" else "USD"
        for name in tags:
            for point in concepts.get(name, {}).get("units", {}).get(unit, []):
                if (point.get("accn") != accession or point.get("form") != filing["form"]
                        or point.get("end") != end or not point.get("start")):
                    continue
                days = sec_frames.span_days(point)
                if not days or days <= 0:
                    continue
                if annual and sec_frames.is_annual_span(days) or not annual and sec_frames.is_quarter_span(days):
                    field = metric
                elif not annual and 150 <= days <= 310 and (metric in ("operating_cash_flow", "capex") or (
                    cumulative and metric in ("revenue", "gross_profit", "operating_income", "net_income")
                )):
                    # SEC quarterly cash flows often cover six or nine months. Never label them as one quarter.
                    field = metric + "_ytd"
                else:
                    continue
                pair = point["start"], point["val"]
                if field in found and found[field][:2] != pair:
                    raise ValueError(f"ambiguous {field} in selected filing; review the original XBRL")
                found.setdefault(field, (*pair, name))
        for field, (start, value, tag) in found.items():
            facts.append(dict(metric=field, period_kind="duration", period_start=start, period_end=end,
                              scope="consolidated", definition="us-gaap:" + tag, verification_status="verified",
                              value=value, currency=None if unit == "shares" else "USD", unit=unit, source_id=accession,
                              source_section=f"us-gaap:{tag} / {unit} / {start}..{end}"))
    for metric, tags in _INSTANT_CONCEPTS.items():
        found = None
        for name in tags:
            for point in concepts.get(name, {}).get("units", {}).get("USD", []):
                if (point.get("accn") != accession or point.get("form") != filing["form"]
                        or point.get("end") != end or point.get("start")):
                    continue
                if found is not None and found[0] != point["val"]:
                    raise ValueError(f"ambiguous {metric} in selected filing; review the original XBRL")
                found = point["val"], name
        if found is not None:
            value, tag = found
            facts.append(dict(metric=metric, period_kind="instant", as_of_date=end, scope="consolidated",
                              definition="us-gaap:" + tag, verification_status="verified", value=value,
                              currency="USD", unit="USD", source_id=accession,
                              source_section=f"us-gaap:{tag} / USD / as of {end}"))
    if not facts:
        raise ValueError("no unambiguous current-period USD facts. Import a dated source with explicit units.")
    return dict(schema_version=SCHEMA_VERSION, subject=symbol, sources=[source], facts=facts)
