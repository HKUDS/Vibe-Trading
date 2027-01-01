"""Trade journal format adapters.

Each parser normalizes one broker export format into a list of TradeRecord.
Supported: Tonghuashun (同花顺), Eastmoney (东方财富), Futu (富途), generic CSV.

Encoding fallback order for CSV: utf-8 → utf-8-sig → gbk → gb2312.
Excel (.xlsx/.xls) always opens as utf-8 internally via openpyxl/xlrd.
"""

from __future__ import annotations

import re
import math
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from src.market_data import FIAT_CODES as _FIAT_CODES

# Broker CSV/Excel cells often include ISO codes or currency glyphs around the
# number (Schwab/IBKR "$1,234.56", JP/CN "¥1000"). Commas are already stripped;
# without stripping these tokens float() fails and we silently store 0.0.
_CURRENCY_TOKEN_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:USDT|USDC|USD|EUR|GBP|JPY|CNY|HKD)(?![A-Za-z])|[$€£¥￥]"
)


FormatName = str  # "tonghuashun" | "eastmoney" | "futu" | "generic" | "unknown"

_A_SHARE_EXCHANGE_MAP = {
    # prefix → suffix; Shanghai Main + STAR, Shenzhen Main + SME + ChiNext, BSE
    ("6",): ".SH",
    ("0", "3"): ".SZ",
    ("4", "8"): ".BJ",
}

_BUY_TOKENS = {
    "buy",
    "b",
    "purchase",
    "buy to cover",
    "buy-to-cover",
    "buy_to_cover",
    "买入",
    "证券买入",
    "融资买入",
    "做多",
    "long",
}
_SELL_TOKENS = {
    "sell",
    "s",
    "sell short",
    "sell-short",
    "sell_short",
    "卖出",
    "证券卖出",
    "融券卖出",
    "做空",
    "short",
}
# Cash dividend events (同花顺 红利入账, 富途 Side=Dividend, ...). They bring
# cash into the account without moving shares, so they parse as
# side="dividend" records whose `amount` carries the cash received.
_DIVIDEND_TOKENS = {
    "dividend",
    "cash dividend",
    "红利入账",
    "红利",
    "分红",
    "分红入账",
    "派息",
    "股息入账",
    "股息",
    "现金分红",
}
# Non-trade corporate-action rows are dropped outright instead of parsed:
# bonus-share / conversion credits and splits only move share counts (the
# frame-caliber adjustment from #1311 already restates split effects on
# covered symbols, and we do not model bonus shares), rights issues are a
# separate subscription flow, and 利息 entries are interest settlements, not
# trade PnL. The English tokens cover Futu/generic exports of the same events.
_SKIP_SIDE_TOKENS = {
    "红股入账",
    "转股入账",
    "配股缴款",
    "配股上市",
    "利息归本",
    "利息",
    "stock dividend",
    "bonus issue",
    "stock split",
    "reverse split",
    "rights issue",
    "interest",
}


@dataclass(frozen=True)
class TradeRecord:
    """Standardized trade record (immutable).

    Attributes:
        datetime: ISO8601 timestamp, e.g. "2026-01-15 09:35:00".
        symbol: Exchange-qualified symbol, e.g. "600519.SH" / "AAPL" / "BTC-USDT".
        name: Human-readable instrument name.
        side: "buy", "sell" or "dividend" (cash payout; amount is the cash).
        quantity: Filled quantity.
        price: Filled price.
        amount: Gross amount (quantity * price, pre-fee).
        fee: Total fees (commission + stamp + transfer).
        market: "china_a" / "us" / "hk" / "crypto" / "other".
    """

    datetime: str
    symbol: str
    name: str
    side: str
    quantity: float
    price: float
    amount: float
    fee: float
    market: str


# ---------------- File loading ----------------

def load_dataframe(path: str | Path) -> pd.DataFrame:
    """Load a CSV/Excel file into a DataFrame with encoding fallback.

    Args:
        path: Path to the file (.csv/.xlsx/.xls).

    Returns:
        Parsed DataFrame with raw column names (no normalization).

    Raises:
        FileNotFoundError: File does not exist.
        ValueError: Unsupported extension or all encodings failed.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")

    ext = p.suffix.lower()
    if ext in {".xlsx", ".xls"}:
        return pd.read_excel(p, dtype=str)
    if ext != ".csv":
        raise ValueError(f"Unsupported extension: {ext}")

    last_err: Exception | None = None
    # utf-16 covers Excel "CSV UTF-16" / Unicode exports (BOM required).
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gbk", "gb2312"):
        try:
            return pd.read_csv(p, dtype=str, encoding=enc)
        except UnicodeDecodeError as exc:
            last_err = exc
    raise ValueError(f"Failed to decode CSV with utf-8/utf-16/gbk/gb2312: {last_err}")


# ---------------- Format detection ----------------

# parse_futu reads its value columns by exact spelling, so a frame carrying
# none of them cannot be parsed as a Futu export however its headers are
# capitalised. `Date,Symbol,Side` on its own is an ordinary English journal
# header and belongs to the case-insensitive generic parser.
_FUTU_SIDE_COLUMNS = ("Side", "Direction")
_FUTU_VALUE_COLUMNS = ("Quantity", "Amount")


def detect_format(df: pd.DataFrame) -> FormatName:
    """Detect broker format by column-name signature.

    Args:
        df: Raw DataFrame from load_dataframe.

    Returns:
        Format identifier; "unknown" when nothing matches (caller may still
        try GenericCSVParser).
    """
    cols = set(df.columns.astype(str))

    if {"成交时间", "证券代码", "操作"}.issubset(cols):
        return "tonghuashun"
    if {"买卖标志", "股票代码"}.issubset(cols) or {"买卖标志", "成交均价"}.issubset(cols):
        return "eastmoney"
    if (
        {"Date", "Symbol"}.issubset(cols)
        and cols.intersection(_FUTU_SIDE_COLUMNS)
        and cols.intersection(_FUTU_VALUE_COLUMNS)
    ):
        return "futu"

    # Generic: any subset containing time/symbol/side hints
    lowered = {c.lower() for c in cols}
    if any(c in lowered for c in ("datetime", "time", "date")) and any(
        c in lowered for c in ("symbol", "ticker", "code")
    ):
        return "generic"
    return "unknown"


# ---------------- Parsers ----------------

def _normalize_side(raw: Any) -> str:
    """Return ``buy``/``sell``/``dividend`` for an exact supported direction alias.

    Raises:
        ValueError: Direction is missing or unsupported.
    """
    if raw is None or pd.isna(raw):
        raise ValueError("Trade side is required")
    s = str(raw).strip().lower()
    if not s:
        raise ValueError("Trade side is required")
    if s in _BUY_TOKENS:
        return "buy"
    if s in _SELL_TOKENS:
        return "sell"
    if s in _DIVIDEND_TOKENS:
        return "dividend"
    raise ValueError(f"Unsupported trade side: {raw!r}")


# A cash-dividend row carries no quantity and no price, so the usual
# ``amount or qty * price`` fallback collapses to 0.0 when the export names the
# cash column differently from a fill's. Brokers do exactly that: 同花顺 and
# 东财 book the payout under a cash-movement heading (发生金额 / 资金发生额 /
# 红利金额 / 实发金额) rather than under 成交金额, and Futu uses a net-amount
# column. Reading only the fill column would book the dividend as 0 SILENTLY —
# the "successful run recorded as zero" shape this parser exists to avoid — so
# a dividend row tries the cash headings too, and anything still zero is
# surfaced by ``_compute_profile`` rather than averaged in as a real zero.
_DIVIDEND_AMOUNT_KEYS: tuple[str, ...] = (
    "成交金额",
    "发生金额",
    "资金发生额",
    "红利金额",
    "实发金额",
    "税后金额",
    "Amount",
    "Net Amount",
    "NetAmount",
)


_FEE_FIELDS = {
    "fee": "total", "fees": "total", "commission": "commission", "佣金": "commission",
    "手续费": "commission", "platform fee": "platform", "印花税": "stamp", "过户费": "transfer",
}


def _fee_columns(columns, strict):
    """Resolve one total or distinct components, independent of the trade parser."""
    components = {}
    for header in columns:
        name = str(header).strip().lower()
        # pandas preserves duplicate CSV columns by suffixing the later names.
        name = re.sub(r"\.\d+$", "", name)
        key = _FEE_FIELDS.get(name)
        if key:
            if key in components:
                raise ValueError("ambiguous_fees: supply one fee total or separate components")
            components[key] = header
    if strict and not components:
        raise ValueError("explicit_fees_required")
    if "total" in components and len(components) > 1:
        raise ValueError("ambiguous_fees: supply one fee total or separate components")
    return list(components.values())


def _journal_fee(row, columns, strict):
    fees = [_to_float(row[col], float("nan") if strict else 0.0) for col in columns]
    if any(pd.isna(v) for v in fees):
        raise ValueError("explicit_fees_required")
    if strict and any(v < 0 for v in fees):
        raise ValueError("invalid_trade_fee")
    total = float(sum(Decimal(str(v)) for v in fees))
    if not math.isfinite(total):
        raise ValueError("invalid_trade_fee")
    return total


def _dividend_amount(row, fee, strict):
    """Only a recorded cash amount establishes a dividend, never quantity times price."""
    fields = {str(k).strip().lower(): v for k, v in row.items()}
    for key in ("amount", "value", "notional", *_DIVIDEND_AMOUNT_KEYS):
        value = fields.get(key.lower())
        if pd.isna(value) or not str(value).strip():
            continue
        credit = _to_float(value, float("nan") if strict else 0.0)
        if not math.isfinite(credit):
            raise ValueError("dividend_amount_required: check the cash credit")
        if not credit:
            continue
        if (strict and credit < 0) or (fee and key.lower() in {"net amount", "netamount", "实发金额", "税后金额"}):
            raise ValueError("dividend_gross_amount_required: supply the credit before separately recorded fees")
        return credit
    if strict:
        raise ValueError("dividend_amount_required: supply a positive cash credit")
    return 0.0


def _is_skippable_side(raw: Any) -> bool:
    """True for known non-trade corporate-action rows; callers drop the row."""
    if raw is None:
        return False
    try:
        if pd.isna(raw):
            return False
    except (TypeError, ValueError):
        pass
    return str(raw).strip().lower() in _SKIP_SIDE_TOKENS


def _is_empty_code(raw: Any) -> bool:
    """True for None/NaN/blank securities codes from CSV/Excel cells."""
    if raw is None:
        return True
    try:
        if pd.isna(raw):
            return True
    except (TypeError, ValueError):
        pass
    return not str(raw).strip()


def _qualify_a_share(code: str) -> str:
    """Append .SH/.SZ/.BJ suffix to a bare A-share ticker."""
    if _is_empty_code(code):
        raise ValueError("empty securities code")
    code = str(code).strip()
    # Excel/CSV numeric cells stringify as "600519.0"/sci — not exchange suffixes.
    try:
        as_float = float(code)
        if as_float.is_integer() and abs(as_float) < 10_000_000:
            code = str(int(as_float))
    except (ValueError, OverflowError):
        pass
    code = code.zfill(6)
    if "." in code:
        return code.upper()
    # BSE moved every listing to 920xxx in October 2025; 900xxx stays Shanghai B.
    if code.startswith("920"):
        return code + ".BJ"
    first = code[0]
    for prefixes, suffix in _A_SHARE_EXCHANGE_MAP.items():
        if first in prefixes:
            return code + suffix
    return code


def _to_float(val: Any, default: float = 0.0) -> float:
    """Safely cast to float; return default on failure."""
    if val is None:
        return default
    try:
        s = str(val).strip().replace("\u2212", "-")
        s = _CURRENCY_TOKEN_RE.sub("", s)
        s = s.strip()
        # Accounting exports write a negative as "(1,234.50)" (optionally
        # "$(1,234.50)"); unwrap it before choosing the decimal separator.
        negate = s.startswith("(") and s.endswith(")")
        if negate:
            s = s[1:-1].strip()
            if not s or s[0] in "+-":
                return default
        if "," in s and "." in s and s.rfind(",") > s.rfind("."):
            # "1.234,56": the rightmost separator is the decimal one, so dots
            # group thousands. Stripping only commas read it as 1.23456.
            s = s.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[+-]?\d+,\d{1,2}", s):
            # A lone comma followed by one or two digits is a decimal mark;
            # three digits still means grouping, as in "1,234".
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
        s = s.strip()
        if not s:
            return default
        parsed = float(s)
        if negate:
            parsed = -parsed
        return parsed if math.isfinite(parsed) else default
    except (ValueError, TypeError):
        return default


def parse_tonghuashun(df: pd.DataFrame, *, strict_cash: bool = False) -> list[TradeRecord]:
    """Parse 同花顺 exports.

    Expected columns: 成交时间, 证券代码, 证券名称, 操作, 成交数量, 成交价格,
    成交金额, 手续费, 印花税, 过户费.

    Args:
        df: Export rows with their original column headers.
        strict_cash: Require explicit costs and recorded dividend amounts.

    Returns:
        Trade records in file order.

    Raises:
        ValueError: An activity or its cash fields cannot be reconciled.
    """
    fee_columns = _fee_columns(df.columns, strict_cash)
    records: list[TradeRecord] = []
    for _, row in df.iterrows():
        raw_code = row.get("证券代码", "")
        if _is_empty_code(raw_code):
            continue
        if _is_skippable_side(row.get("操作")):
            continue
        qty = _to_float(row.get("成交数量"))
        price = _to_float(row.get("成交价格"))
        amount = _to_float(row.get("成交金额")) or qty * price
        side = _normalize_side(row.get("操作"))
        fee = _journal_fee(row, fee_columns, strict_cash)
        if side == "dividend":
            amount = _dividend_amount(row, fee, strict_cash)
        records.append(TradeRecord(
            datetime=_datetime_cell(row.get("成交时间", ""), ths=True),
            symbol=_qualify_a_share(raw_code),
            name=str(row.get("证券名称", "")).strip(),
            side=side,
            quantity=qty,
            price=price,
            amount=amount,
            fee=fee,
            market="china_a",
        ))
    return records


def parse_eastmoney(df: pd.DataFrame, *, strict_cash: bool = False) -> list[TradeRecord]:
    """Parse 东方财富 exports.

    Expected columns: 成交日期 (YYYYMMDD), 成交时间 (HH:MM:SS), 股票代码,
    股票名称, 买卖标志 (B/S), 成交数量, 成交均价, 成交金额, 佣金, 印花税.

    Args:
        df: Export rows with their original column headers.
        strict_cash: Require explicit costs and recorded dividend amounts.

    Returns:
        Trade records in file order.

    Raises:
        ValueError: An activity or its cash fields cannot be reconciled.
    """
    fee_columns = _fee_columns(df.columns, strict_cash)
    records: list[TradeRecord] = []
    for _, row in df.iterrows():
        raw_code = row.get("股票代码", "")
        if _is_empty_code(raw_code):
            continue
        if _is_skippable_side(row.get("买卖标志")):
            continue
        raw_date = str(row.get("成交日期", "")).strip()
        # Excel numeric YYYYMMDD cells stringify as "20260115.0".
        # Day-count serials (dtype=str load) arrive as "44941" / "44941.0".
        try:
            as_float = float(raw_date)
            if as_float.is_integer() and 19_000_001 <= int(as_float) <= 21_001_231:
                raw_date = f"{int(as_float):08d}"
            elif 1.0 <= as_float < 100_000.0:
                ts = pd.to_datetime(as_float, unit="D", origin="1899-12-30", errors="coerce")
                if pd.notna(ts):
                    raw_date = ts.strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            pass
        if len(raw_date) == 8 and raw_date.isdigit():
            iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        else:
            iso_date = raw_date
        # A blank clock reads as NaN; the helper then keeps the date alone.
        dt = _generic_split_datetime(iso_date, row.get("成交时间"))
        qty = _to_float(row.get("成交数量"))
        price = _to_float(row.get("成交均价"))
        amount = _to_float(row.get("成交金额")) or qty * price
        side = _normalize_side(row.get("买卖标志"))
        fee = _journal_fee(row, fee_columns, strict_cash)
        if side == "dividend":
            amount = _dividend_amount(row, fee, strict_cash)
        records.append(TradeRecord(
            datetime=dt,
            symbol=_qualify_a_share(raw_code),
            name=str(row.get("股票名称", "")).strip(),
            side=side,
            quantity=qty,
            price=price,
            amount=amount,
            fee=fee,
            market="china_a",
        ))
    return records


def _futu_market(symbol: str, market_hint: str) -> str:
    """Infer market from symbol/market column."""
    hint = market_hint.strip().lower()
    if hint in {"hk", "us", "cn"}:
        return {"hk": "hk", "us": "us", "cn": "china_a"}[hint]
    if symbol.endswith(".HK"):
        return "hk"
    if symbol.endswith((".SH", ".SZ", ".BJ", ".SS")):
        return "china_a"
    if symbol.endswith(".US"):
        return "us"
    if symbol.isalpha() or "." not in symbol:
        return "us"
    return "other"


def _futu_datetime(date_val: Any, time_val: Any) -> str:
    """Combine Futu Date+Time cells; Excel serial floats become ISO datetime."""
    # iterrows yields numpy integer/float scalars; bare pd.to_datetime(int) is ns-epoch.
    if pd.api.types.is_number(date_val) and not isinstance(date_val, (bool,)):
        if not (isinstance(date_val, float) and pd.isna(date_val)):
            serial = float(date_val)
            frac = 0.0
            time_is_frac = False
            if pd.api.types.is_number(time_val) and not isinstance(time_val, (bool,)):
                if not (isinstance(time_val, float) and pd.isna(time_val)):
                    candidate = float(time_val)
                    if 0.0 <= candidate < 1.0:
                        frac = candidate
                        time_is_frac = True
            ts = pd.to_datetime(serial + frac, unit="D", origin="1899-12-30", errors="coerce")
            if pd.notna(ts):
                if time_is_frac or time_val is None or (
                    isinstance(time_val, float) and pd.isna(time_val)
                ):
                    return ts.strftime("%Y-%m-%d %H:%M:%S")
                # Numeric Excel date + string/clock Time column.
                return f"{ts.strftime('%Y-%m-%d')} {str(time_val).strip()}".strip()
    # load_dataframe uses dtype=str; Excel serial dates arrive as "45321" / "45321.0".
    date_text = (
        ""
        if date_val is None or (isinstance(date_val, float) and pd.isna(date_val))
        else str(date_val).strip()
    )
    if date_text and not any(ch in date_text for ch in "/-:"):
        try:
            serial = float(date_text)
        except ValueError:
            serial = None
        else:
            if 1.0 <= serial < 100_000.0:
                frac = 0.0
                time_is_frac = False
                time_text = (
                    ""
                    if time_val is None or (isinstance(time_val, float) and pd.isna(time_val))
                    else str(time_val).strip()
                )
                if time_text and not any(ch in time_text for ch in "/-:"):
                    try:
                        candidate = float(time_text)
                    except ValueError:
                        candidate = None
                    else:
                        if 0.0 <= candidate < 1.0:
                            frac = candidate
                            time_is_frac = True
                ts = pd.to_datetime(serial + frac, unit="D", origin="1899-12-30", errors="coerce")
                if pd.notna(ts):
                    if time_is_frac or not time_text:
                        return ts.strftime("%Y-%m-%d %H:%M:%S")
                    return f"{ts.strftime('%Y-%m-%d')} {time_text}".strip()
    date = date_text
    time = "" if time_val is None or (isinstance(time_val, float) and pd.isna(time_val)) else str(time_val).strip()
    if time:
        try:
            fraction = float(time)
        except ValueError:
            pass
        else:
            if 0.0 <= fraction < 1.0:
                return _generic_split_datetime(date, time)
    if date:
        # records_to_dataframe infers one format for the whole column, so a
        # blank or HH:MM clock must be spelled like the other rows.
        time = time or "00:00:00"
        if re.fullmatch(r"\d{1,2}:\d{2}", time):
            time = f"{time}:00"
    return f"{date} {time}".strip()


def parse_futu(df: pd.DataFrame, *, strict_cash: bool = False) -> list[TradeRecord]:
    """Parse 富途 exports (English headers, HK+US mix).

    Expected columns: Date, Time, Symbol, Name, Side, Quantity, Price,
    Amount, Commission, Platform Fee, Market (optional).

    Args:
        df: Export rows with their original column headers.
        strict_cash: Require explicit costs and recorded dividend amounts.

    Returns:
        Trade records in file order.

    Raises:
        ValueError: An activity or its cash fields cannot be reconciled.
    """
    fee_columns = _fee_columns(df.columns, strict_cash)
    records: list[TradeRecord] = []
    for _, row in df.iterrows():
        raw_symbol = row.get("Symbol", "")
        if _is_empty_code(raw_symbol):
            continue
        side_raw = row.get("Side") if "Side" in df.columns else row.get("Direction")
        if _is_skippable_side(side_raw):
            continue
        dt = _futu_datetime(row.get("Date", ""), row.get("Time", ""))
        symbol = str(raw_symbol).strip().upper()
        qty = _to_float(row.get("Quantity"))
        price = _to_float(row.get("Price"))
        amount = _to_float(row.get("Amount")) or qty * price
        futu_side = _normalize_side(side_raw)
        fee = _journal_fee(row, fee_columns, strict_cash)
        if futu_side == "dividend":
            amount = _dividend_amount(row, fee, strict_cash)
        records.append(TradeRecord(
            datetime=dt,
            symbol=symbol,
            name=str(row.get("Name", "")).strip(),
            side=futu_side,
            quantity=qty,
            price=price,
            amount=amount,
            fee=fee,
            market=_futu_market(symbol, str(row.get("Market", ""))),
        ))
    return records


def parse_generic(df: pd.DataFrame, *, strict_cash: bool = False) -> list[TradeRecord]:
    """Parse a generic CSV with lowercase English headers.

    Matches columns case-insensitively. Expected (any alias in parens):
        datetime (time/date+time), symbol (ticker/code), name, side (direction),
        quantity (qty/size), price, amount (value/notional), fee (commission).

    Args:
        df: Export rows with their original column headers.
        strict_cash: Require explicit costs and recorded dividend amounts.

    Returns:
        Trade records in file order.

    Raises:
        ValueError: An activity or its cash fields cannot be reconciled.
    """
    colmap: dict[str, str] = {}
    for col in df.columns:
        key = str(col).strip().lower()
        colmap[key] = col

    def pick(*names: str) -> str | None:
        for n in names:
            if n in colmap:
                return colmap[n]
        return None

    dt_col = pick("datetime")
    date_col = pick("date")
    time_col = pick("time")
    sym_col = pick("symbol", "ticker", "code")
    name_col = pick("name", "instrument")
    side_col = pick("side", "direction", "action")
    qty_col = pick("quantity", "qty", "size", "volume")
    price_col = pick("price")
    amount_col = pick("amount", "value", "notional")

    if side_col is None:
        raise ValueError(
            "Generic trade journal requires a side, direction, or action column"
        )

    stamp_col = dt_col or date_col
    if stamp_col:
        df = df.copy()
        df[stamp_col] = _day_first_to_iso(df[stamp_col])

    fee_columns = _fee_columns(df.columns, strict_cash)
    records: list[TradeRecord] = []
    for _, row in df.iterrows():
        if sym_col and _is_empty_code(row.get(sym_col)):
            continue
        if _is_skippable_side(row.get(side_col)):
            continue
        if dt_col:
            raw_dt = row.get(dt_col, "")
            dt = _datetime_cell(raw_dt)
        elif date_col and time_col:
            dt = _generic_split_datetime(row.get(date_col), row.get(time_col))
        elif date_col:
            raw_dt = row.get(date_col, "")
            dt = _datetime_cell(raw_dt)
        elif time_col:
            dt = _datetime_cell(row.get(time_col))
        else:
            dt = ""
        symbol = str(row.get(sym_col, "")).strip() if sym_col else ""
        qty = _to_float(row.get(qty_col)) if qty_col else 0.0
        price = _to_float(row.get(price_col)) if price_col else 0.0
        amount = _to_float(row.get(amount_col)) if amount_col else qty * price
        generic_side = _normalize_side(row.get(side_col))
        generic_amount = amount or qty * price
        fee = _journal_fee(row, fee_columns, strict_cash)
        if generic_side == "dividend":
            generic_amount = _dividend_amount(row, fee, strict_cash)
        market = _infer_market_from_symbol(symbol)
        records.append(TradeRecord(
            datetime=dt,
            symbol=symbol.upper(),
            name=str(row.get(name_col, "")).strip() if name_col else "",
            side=generic_side,
            quantity=qty,
            price=price,
            amount=generic_amount,
            fee=fee,
            market=market,
        ))
    return records


def _day_first_to_iso(column: pd.Series) -> pd.Series:
    """Rewrite DD/MM/YYYY cells as ISO when the column proves the day leads.

    Cells are parsed one at a time and pandas reads an ambiguous one as
    MM/DD, so 05/01 and 20/01 in one file would land in May and January.
    A first field above 12 settles the order for the whole column. Columns
    without that evidence, or with contradicting rows, are returned unchanged.
    """
    parts = column.astype(str).str.extract(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)(.*)$")
    first, second = parts[0].astype(float), parts[1].astype(float)
    if not (first > 12).any() or (second > 12).any():
        return column
    iso = parts[2] + "-" + parts[1].str.zfill(2) + "-" + parts[0].str.zfill(2) + parts[3]
    return column.where(iso.isna(), iso)


def _generic_split_datetime(date_val: Any, time_val: Any) -> str:
    """Combine a generic date with a clock string or Excel day fraction."""
    date = _datetime_cell(date_val)
    day = pd.to_datetime(date, errors="coerce")
    # Never let a clock alone replace a missing/invalid date with today.
    if pd.isna(day) or time_val is None or pd.isna(time_val):
        return date
    time = str(time_val).strip()
    if not time:
        return date
    try:
        fraction = float(time)
    except ValueError:
        fraction = None
    if fraction is not None and 0 <= fraction < 1:
        combined = day.normalize() + pd.to_timedelta(fraction, unit="D")
        return combined.strftime("%Y-%m-%d %H:%M:%S")
    return _datetime_cell(f"{day:%Y-%m-%d} {time}")


def _datetime_cell(val: Any, *, ths: bool = False) -> str:
    """THS accepts unrestricted numeric Excel dates. Text serials stay bounded."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    if pd.api.types.is_number(val) and not isinstance(val, (bool,)):
        serial = float(val)
        if ths or 1.0 <= serial < 100_000.0:
            ts = pd.to_datetime(serial, unit="D", origin="1899-12-30", errors="coerce")
            if pd.notna(ts):
                return ts.strftime("%Y-%m-%d %H:%M:%S")
    text = str(val).strip()
    if text and not any(ch in text for ch in "/-:"):
        try:
            serial = float(text)
        except ValueError:
            serial = None
        else:
            if 1.0 <= serial < 100_000.0:
                ts = pd.to_datetime(serial, unit="D", origin="1899-12-30", errors="coerce")
                if pd.notna(ts):
                    return ts.strftime("%Y-%m-%d %H:%M:%S")
    ts = pd.to_datetime(val, errors="coerce")
    if pd.notna(ts):
        return ts.strftime("%Y-%m-%d %H:%M:%S")
    return text


def _infer_market_from_symbol(symbol: str) -> str:
    """Best-effort market inference from a symbol string."""
    s = symbol.upper()
    if s.endswith(".HK"):
        return "hk"
    if s.endswith(".L"):
        # LSE names (#1206); without this they landed in "other"
        # and shadow analysis silently degraded to NaN.
        return "uk"
    if s.endswith((".SH", ".SZ", ".BJ", ".SS")):
        # .SS is Yahoo's alias for Shanghai.
        return "china_a"
    if s.endswith(".US"):
        # The project's canonical US form (AAPL.US, BF-B.US); checked before
        # the pair split so a share-class hyphen is not read as a pair.
        return "us"
    if "-" in s or "/" in s:
        legs = [leg for leg in re.split(r"[-/]", s) if leg]
        if len(legs) == 2 and all(leg in _FIAT_CODES for leg in legs):
            # EUR/USD, USD-JPY ...: a currency cross, not a crypto pair. The
            # shadow-account markets have no forex bucket, so it stays "other".
            return "other"
        if any(quote in s for quote in ("USDT", "USDC", "BTC", "USD")):
            return "crypto"
    # Binance-style concatenated pairs (BTCUSDT) are purely alphabetic, so the
    # isalpha() US-equity branch below would mis-label them without this check.
    for quote in ("USDT", "USDC", "BUSD"):
        if len(s) > len(quote) and s.endswith(quote):
            base = s[: -len(quote)]
            if base.isalpha() and len(base) >= 2:
                return "crypto"
    if s.isalpha():
        return "us"
    return "other"


_PARSERS = {
    "tonghuashun": parse_tonghuashun,
    "eastmoney": parse_eastmoney,
    "futu": parse_futu,
    "generic": parse_generic,
}


def parse_file(path: str | Path) -> tuple[FormatName, list[TradeRecord]]:
    """End-to-end: load file, detect format, parse.

    Args:
        path: File path.

    Returns:
        (format_name, records). Falls back to generic if detection is unknown
        but columns look parsable; otherwise raises ValueError.

    Raises:
        ValueError: Unknown format with no usable columns.
    """
    return parse_dataframe(load_dataframe(path))


def parse_dataframe(df: pd.DataFrame, *, strict_cash: bool = False) -> tuple[FormatName, list[TradeRecord]]:
    """Parse the same in-memory rows used for source-field reconciliation.

    Args:
        df: Trade export with original headers and row order.
        strict_cash: Require explicit costs and dividend receipts for personal strategies.

    Returns:
        Detected format and records in input order.

    Raises:
        ValueError: No supported format can parse the supplied columns.
    """
    fmt = detect_format(df)
    if fmt == "unknown":
        try:
            records = parse_generic(df, strict_cash=strict_cash)
            if records and records[0].symbol:
                return "generic", records
        except Exception:
            pass
        raise ValueError(f"Unrecognized trade journal format. Columns: {list(df.columns)}")
    return fmt, _PARSERS[fmt](df, strict_cash=strict_cash)


def records_to_dataframe(records: list[TradeRecord]) -> pd.DataFrame:
    """Parse and sort datetimes, retaining source order for equal timestamps."""
    if not records:
        return pd.DataFrame(columns=[f.name for f in TradeRecord.__dataclass_fields__.values()])
    df = pd.DataFrame([asdict(r) for r in records])
    df["datetime"] = pd.to_datetime(df["datetime"], errors="coerce")
    # Pandas 3 can retain year 9999 at a coarser resolution. Preserve the
    # journal's nanosecond timestamp range across pandas versions.
    stamps = df["datetime"]
    if isinstance(stamps.dtype, pd.DatetimeTZDtype):
        stamps = stamps.dt.tz_convert("UTC").dt.tz_localize(None)
    df.loc[~stamps.between(pd.Timestamp.min, pd.Timestamp.max), "datetime"] = pd.NaT
    return df.sort_values("datetime", kind="stable").reset_index(drop=True)
