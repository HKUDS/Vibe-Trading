"""Explicit field and unit contracts for three synthetic exports and a separate ledger."""

import csv
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import io
import re

from .review_trades import _US_SYMBOL
from .strategy_card import digest
from .strategy_overview import _decimal

BASE = ("account", "execution_id", "datetime", "symbol", "side", "quantity", "price", "amount", "currency")
PROFILES = {
    "north": dict(
        version="north.equity.v1",
        asset_class="equity",
        offset=0,
        time_format="%Y-%m-%d %H:%M:%S",
        sides={"B": "buy", "S": "sell"},
        fee_rule="total",
        columns=dict(
            zip(
                (*BASE, "fee"),
                (
                    "Account",
                    "Fill ID",
                    "Time UTC",
                    "Ticker",
                    "Action",
                    "Shares",
                    "Fill Price",
                    "Gross",
                    "CCY",
                    "Total Fees",
                ),
                strict=True,
            )
        ),
    ),
    "harbor": dict(
        version="harbor.equity.v1",
        asset_class="equity",
        offset=8,
        time_format="%Y/%m/%d %H:%M:%S",
        sides={"买入": "buy", "卖出": "sell"},
        fee_rule="sum",
        columns=dict(
            zip(
                (*BASE, "commission", "venue_fee"),
                (
                    "资金账户",
                    "成交编号",
                    "成交时间",
                    "证券代码",
                    "买卖",
                    "成交数量",
                    "成交价",
                    "成交毛额",
                    "币种",
                    "佣金",
                    "场地费",
                ),
                strict=True,
            )
        ),
    ),
    "orbit": dict(
        version="orbit.spot.v1",
        asset_class="spot",
        offset=0,
        time_format="%Y-%m-%dT%H:%M:%SZ",
        sides={"BUY": "buy", "SELL": "sell"},
        fee_rule="balance_change",
        columns=dict(
            zip(
                (*BASE, "fee_change", "fee_asset"),
                (
                    "wallet",
                    "trade_id",
                    "executed_at",
                    "market",
                    "direction",
                    "base_size",
                    "rate",
                    "quote_value",
                    "quote_asset",
                    "fee_change",
                    "fee_asset",
                ),
                strict=True,
            )
        ),
    ),
}
LEDGER = {
    k: k
    for k in (
        "venue",
        "account",
        "month_utc",
        "statement_id",
        "execution_id",
        "fee_asset",
        "total_fee",
        "status",
        "fill_count",
    )
}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ASSET = re.compile(r"[A-Z][A-Z0-9]{1,11}")


def decimal(value):
    if not re.fullmatch(r"[+-]?[0-9]{1,24}(?:\.[0-9]{1,18})?", value):
        raise ValueError("invalid_decimal")
    return Fraction(value)


def exact(amount):
    return ("-" if amount < 0 else "") + _decimal(abs(amount))


def _mapped(rows, columns, issues):
    if not rows:
        issues.append(dict(code="empty_file", line=None))
        return
    header = rows[0]["values"]
    if not header or any(not c.strip() for c in header) or len(set(header)) != len(header):
        issues.append(dict(code="invalid_header", line=1))
        return
    for name in columns.values():
        if name not in header:
            issues.append(dict(code="missing_field", field=name, line=1))
    for row in rows[1:]:
        if len(row["values"]) != len(header):
            issues.append(dict(code="wrong_width", line=row["line"]))
            continue
        cells = dict(zip(header, row["values"], strict=True))
        fields = {k: cells.get(v, "") for k, v in columns.items()}
        row["fields"] = fields
        for key, value in fields.items():
            if not value.strip() and columns[key] in header:
                issues.append(dict(code="missing_field", field=columns[key], line=row["line"]))
    if len(rows) == 1:
        issues.append(dict(code="no_records", line=1))


def parse(raw, columns):
    """Keep the physical span and original text of each logical CSV record."""
    rows = []
    issues = []
    result = dict(
        sha256=digest(raw) if raw is not None else None, rows=rows, issues=issues, unmapped_columns=[]
    )
    if raw is None:
        issues.append(dict(code="missing_file", line=None))
        return result
    try:
        lines = io.StringIO(raw.decode("utf-8-sig"), newline="").readlines()
    except UnicodeDecodeError:
        issues.append(dict(code="invalid_utf8", line=None))
        return result
    reader = csv.reader(lines, strict=True)
    start = 0
    try:
        for values in reader:
            end = reader.line_num
            if values or not start:
                rows.append(
                    dict(line=start + 1, end=end, raw="".join(lines[start:end]).rstrip("\r\n"), values=values)
                )
            start = end
    except csv.Error:
        issues.append(dict(code="invalid_csv", line=start + 1))
        rows.append(
            dict(line=start + 1, end=reader.line_num, raw="".join(lines[start : reader.line_num]), values=[])
        )
    result["unmapped_columns"] = [c for c in rows[0]["values"] if c not in columns.values()] if rows else []
    _mapped(rows, columns, issues)
    for row in rows:
        row.pop("values")
    return result


def fill(fields, profile, month, *, spot_quotes=("USD",)):
    try:
        stamp = datetime.strptime(fields["datetime"], profile["time_format"])
        if stamp.strftime(profile["time_format"]) != fields["datetime"]:
            raise ValueError
        utc = stamp.replace(tzinfo=timezone(timedelta(hours=profile["offset"]))).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("invalid_time") from exc
    if utc.strftime("%Y-%m") != month:
        raise ValueError("wrong_scope")
    side = profile["sides"].get(fields["side"])
    if not side:
        raise ValueError("invalid_side")
    qty, price, gross = (decimal(fields[k]) for k in ("quantity", "price", "amount"))
    if qty <= 0 or price <= 0 or qty * price != gross:
        raise ValueError("invalid_gross")
    symbol = fields["symbol"]
    currency = fields["currency"]
    if currency not in (spot_quotes if profile["asset_class"] == "spot" else ("USD",)):
        raise ValueError("invalid_currency")
    asset = fields.get("fee_asset", "USD")
    if profile["asset_class"] == "equity":
        if not _US_SYMBOL.fullmatch(symbol) or (not symbol.endswith(".US") and len(symbol) > 5):
            raise ValueError("invalid_symbol")
    else:
        base, _, quote = symbol.partition("/")
        if not ASSET.fullmatch(base) or quote != currency or base == quote:
            raise ValueError("invalid_symbol")
        if asset not in (base, quote):
            raise ValueError("invalid_currency")
    if profile["fee_rule"] == "total":
        fee = decimal(fields["fee"])
    elif profile["fee_rule"] == "sum":
        fee = decimal(fields["commission"]) + decimal(fields["venue_fee"])
    else:
        fee = -decimal(fields["fee_change"])
    return dict(
        execution_id=fields["execution_id"],
        datetime=utc.strftime("%Y-%m-%d %H:%M:%S"),
        symbol=symbol,
        side=side,
        quantity=exact(qty),
        price=exact(price),
        amount=exact(gross),
        fee=exact(fee),
        currency=currency,
        fee_asset=asset,
    )
