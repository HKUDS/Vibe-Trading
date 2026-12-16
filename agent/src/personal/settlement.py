"""Normalize explicitly denominated journal cash legs before ledger replay."""

import json
import re
from decimal import Decimal

import pandas as pd

from src.market_data import FIAT_CODES
from src.paper.fees import decimal, money
from src.tools.trade_journal_parsers import _CURRENCY_TOKEN_RE, _DIVIDEND_AMOUNT_KEYS, _fee_columns, _to_float

_GLYPHS = {"€": "EUR", "£": "GBP", "$": "USD", "¥": "CNY", "￥": "CNY"}
_RATE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,12})?")
_PRICE = ("price", "成交均价", "成交价格")
_CREDIT = tuple(dict.fromkeys(k.lower().replace(" ", "_") for k in ("amount", "value", "notional", *_DIVIDEND_AMOUNT_KEYS)))
_ALIASES = {
    "币种": "currency", "货币": "currency", "交易币种": "currency", "ccy": "currency",
    "成交币种": "price_currency", "费用币种": "fee_currency", "手续费币种": "fee_currency",
    "股息币种": "dividend_currency", "amount_currency": "dividend_currency",
}


def journal_json(text):
    """Decode a journal request without overwriting dates or rounding amounts.

    Args:
        text: JSON request or a movement map.

    Returns:
        Decoded values with exact decimal amounts.

    Raises:
        ValueError: JSON is invalid or includes duplicate keys.
    """
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Duplicate journal key. Combine movements for each session before importing.")
        return data

    return json.loads(text, parse_float=Decimal, object_pairs_hook=unique)


def journal_cash(value):
    """Validate an external cash amount before ledger or Shadow conversion.

    Args:
        value: Signed cash amount in the journal currency.

    Returns:
        Exact amount in cents, expressed in the journal currency.

    Raises:
        ValueError: The amount would change when stored or replayed.
    """
    error = "Use a cash amount with at most two decimal places that survives journal replay."
    try:
        amount = decimal(value)
        if amount != money(amount) or decimal(float(amount)) != amount:
            raise ValueError(error)
    except (ValueError, ArithmeticError) as exc:
        raise ValueError(error) from exc
    return money(amount)


def journal_flow(day, inputs, point):
    """Verify the opening cash and securities against a stored journal close.

    Args:
        day: Session date.
        inputs: Original journal transfer instructions.
        point: Reconstructed daily balance with its prior-close marks.

    Returns:
        Exact net transfer in the native currency.

    Raises:
        ValueError: Cash, quantities or the serialized combined amount disagree.
    """
    cash = decimal(inputs["flows"].get(day, 0))
    moves = point.get("transfers", {})
    if {s: v["qty"] for s, v in moves.items()} != inputs.get("transfers", {}).get(day, {}):
        raise ValueError(f"journal_transfer_mismatch: {day}")
    # Match reconstruct's single float conversion after summing all securities.
    total = cash + sum(decimal(move["qty"]) * decimal(move["mark"]) for move in moves.values())
    if (decimal(point["flow"]) != decimal(float(total))
            or ("cash_flow" in point and decimal(point["cash_flow"]) != cash)):
        raise ValueError(f"journal_flow_mismatch: {day}")
    return total


def _key(name):
    key = re.sub(r"\.\d+$", "", str(name).strip().lower()).replace(" ", "_")
    return _ALIASES.get(key, key)


def _code(raw, declared, native, error):
    text = str(raw).strip()
    tokens = list(_CURRENCY_TOKEN_RE.finditer(text))
    if len(tokens) > 1 or any(m.start() and m.end() < len(text) for m in tokens):
        raise ValueError(error)
    tag = tokens[0].group().upper() if tokens else ""
    if tag == "$" and (declared or native) in {"HKD", "USD", "CAD", "SGD", "AUD", "NZD"}:
        tag = declared or native
    elif tag in {"¥", "￥"} and (declared or native) in {"CNY", "JPY"}:
        tag = declared or native
    elif tag in {"$", "¥", "￥"}:
        raise ValueError(error)
    tag = _GLYPHS.get(tag, tag)
    code = declared or tag or native
    if code not in FIAT_CODES or (tag and tag != code):
        raise ValueError(error)
    return code


def settle_record(record, row, native, line):
    """Apply the supplied per-row exchange rates to one personal journal record.

    Args:
        record: Parsed trade in file order, updated in place.
        row: Original export row retaining currency labels.
        native: Ledger currency for the listing market.
        line: One-based row including header.

    Raises:
        ValueError: Inconsistent currency labels or missing conversion rate.
    """
    fields = {}
    for column, value in row.items():
        key = _key(column)
        if key in fields and (key.endswith("currency") or key.startswith("fx_") or key in _PRICE + _CREDIT):
            raise ValueError(f"journal_currency_ambiguous: {line} {key}")
        fields[key] = "" if pd.isna(value) else str(value).strip()
    common = fields.get("currency", "").upper()
    if common and common not in FIAT_CODES:
        raise ValueError(f"journal_currency_invalid: {line} currency")
    unit = fields.get("fx_" + native.lower(), "")
    if unit and (not _RATE.fullmatch(unit) or Decimal(unit) != 1):
        raise ValueError(f"journal_currency_invalid: {line} fx_{native}")
    legs = []
    for name in _fee_columns(row.index, True):
        legs.append(("fee", _key(name)))
    dividend = record["side"] == "dividend"
    keys = _CREDIT if dividend else _PRICE
    present = [key for key in keys if fields.get(key) and _to_float(fields[key])]
    if not present or (not dividend and len(present) != 1):
        raise ValueError(f"journal_currency_ambiguous: {line} {'dividend' if dividend else 'price'}")
    legs.append(("dividend" if dividend else "price", present[0]))
    entries = []
    for kind, field in legs:
        raw = fields[field]
        declared = fields.get(field + "_currency") or fields.get(kind + "_currency") or common
        code = _code(raw, declared.upper(), native, f"journal_currency_invalid: {line} {field}")
        numeric = _CURRENCY_TOKEN_RE.sub("", raw).strip()
        value = decimal(_to_float(raw))
        if re.fullmatch(r"[+]?[0-9]+(?:\.[0-9]+)?", numeric) and decimal(numeric) != value:
            raise ValueError(f"journal_precision_loss: {line} {field}")
        if not value:
            continue
        rate = "1"
        if code != native:
            rate = fields.get("fx_" + code.lower(), "")
            if not _RATE.fullmatch(rate) or Decimal(rate) <= 0:
                raise ValueError(f"journal_rate_required: {line} {field} fx_{code} {native}")
        entries.append(dict(kind=kind, currency=code, value=str(value), rate=rate))
    if all(leg["currency"] == native for leg in entries):
        return
    record["settlement"] = {"currency": native, "legs": entries}
    record.update(_amounts(record, native))
    if not dividend:
        record["amount"] = str(decimal(record["price"]) * record["qty"])


def _amounts(record, native):
    settlement = record["settlement"]
    if settlement["currency"] != native:
        raise ValueError("journal_settlement_currency_mismatch")
    primary = "dividend" if record["side"] == "dividend" else "price"
    totals = {"fee": Decimal(0)}
    for leg in settlement["legs"]:
        kind, code = leg["kind"], leg["currency"]
        value, rate = decimal(leg["value"]), decimal(leg["rate"])
        if (code not in FIAT_CODES or value <= 0 or rate <= 0 or (code == native and rate != 1)
                or (kind != "fee" and (kind != primary or kind in totals))):
            raise ValueError("journal_settlement_invalid")
        totals[kind] = totals.get(kind, Decimal(0)) + value * rate
    return {"fee": str(totals["fee"]), "amount" if primary == "dividend" else "price": str(totals[primary])}


def verify_settlement(record, native):
    """Reconcile recorded source amounts against the ledger.

    Args:
        record: Stored execution or cash dividend.
        native: Ledger currency.

    Returns:
        Foreign currencies used by this record.

    Raises:
        ValueError: Inconsistent settlement evidence.
    """
    if "settlement" not in record:
        return set()
    for key, amount in _amounts(record, native).items():
        if decimal(record[key]) != decimal(amount):
            raise ValueError("journal_settlement_mismatch")
    return {leg["currency"] for leg in record["settlement"]["legs"]} - {native}


def dividend_only_credit(records, native, close):
    """Reconcile dividend cash received with no opening capital.

    Args:
        records: All journal entries on the session, including any trades.
        native: Currency of the journal.
        close: Verified journal cash, positions and net value.

    Returns:
        The exact net credit, zero for an empty day, or None for an
        unsupported close or trading activity without capital.
    """
    if close["positions"]:
        return None
    credit = Decimal(0)
    for record in records:
        if record["side"] != "dividend":
            return None
        verify_settlement(record, native)
        amount, fee = decimal(record["amount"]), decimal(record["fee"])
        if amount <= 0 or fee < 0:
            return None
        credit += amount - fee
    if credit >= 0 and credit == decimal(close["cash"]) == decimal(close["nav"]):
        return credit
    return None
