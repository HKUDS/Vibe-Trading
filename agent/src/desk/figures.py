"""Parse displayed measurements and compare them with structured evidence."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, DecimalException
from functools import lru_cache
from pathlib import Path

import yaml

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

from .contracts import EvidenceRecord

_CURRENCIES = {
    "$": "dollar", "US$": "usd", "HK$": "hkd", "C$": "cad", "A$": "aud", "S$": "sgd",
    "€": "eur", "£": "gbp", "¥": "yen_yuan", "￥": "yen_yuan", "₩": "krw", "₹": "inr",
    "元": "cny", "円": "jpy", "원": "krw", "美元": "usd", "港元": "hkd", "人民币": "cny",
}
_ISO = "USDT|USDC|USD|HKD|CAD|AUD|SGD|NZD|EUR|GBP|CNY|JPY|KRW|INR|CHF|BRL|TWD|CNH|MXN|ZAR|SEK|NOK|DKK|IDR|TRY"
_MARK = "|".join(
    re.escape(mark) for mark in sorted(_CURRENCIES, key=len, reverse=True) if not mark.endswith(("元", "円", "원", "币"))
)
_MONEY = rf"(?:{_MARK}|(?:{_ISO})(?![A-Za-z]))"
_MAGNITUDES = {
    "k": 3, "m": 6, "b": 9, "t": 12, "千": 3, "万": 4, "亿": 8,
    "thousand": 3, "million": 6, "billion": 9, "trillion": 12, "mn": 6, "bn": 9, "tn": 12,
    "百万": 6, "十亿": 9, "万亿": 12,
}
_RATE_SCALES = {
    "%": -2, "％": -2, "percent": -2, "percentage": -2, "pct": -2,
    "bp": -4, "bps": -4, "basis point": -4, "basis points": -4, "基点": -4,
    "pp": -2, "percentage points": -2, "percentage point": -2, "个百分点": -2,
    "ratio": 0, "fraction": 0, "decimal": 0,
}
_PRICE_FIELDS = frozenset({"open", "high", "low", "close"})
_SPACE = r"[^\S\n]"
_SCALE = "|".join(re.escape(key) for key in sorted(_MAGNITUDES, key=len, reverse=True))
_RATE_UNIT = "|".join(
    re.escape(key) + (r"(?![A-Za-z])" if key.isascii() and key[-1].isalpha() else "")
    for key in sorted(_RATE_SCALES, key=len, reverse=True)
)
_DISPLAY_UNIT = rf"{_RATE_UNIT}|美元|港元|人民币|[元円원]|{_MONEY}"
_REPORT_NUMBER = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<opening>[(（])?(?P<leading>[+−-])?"
    rf"(?:(?P<currency>{_MONEY}){_SPACE}*(?P<trailing>[+−-])?)?"
    r"(?P<number>(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)"
    rf"(?:{_SPACE}*(?P<scale>{_SCALE})(?![A-Za-z]))?"
    rf"(?:{_SPACE}*(?P<unit>{_DISPLAY_UNIT}))?"
    r"(?P<closing>[)）])?(?![\d])",
    re.IGNORECASE,
)
_RATIO_SUFFIX = re.compile(r":1(?![\d:.])")
_CALENDAR = re.compile(
    r"(?<![A-Za-z0-9_.$€£¥￥+−-])(?:"
    r"(?P<year>\d{4})(?P<sep>[-/.])(?P<month>\d{1,2})(?P=sep)(?P<day>\d{1,2})"
    r"(?:(?:T|[^\S\n])(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?(?!:|[+-]\d))?"
    r"|(?P<short_month>0[1-9]|1[0-2])-(?P<short_day>0[1-9]|[12]\d|3[01])"
    rf"(?!{_SPACE}*(?:{_DISPLAY_UNIT}|(?:{_SCALE})(?![A-Za-z]))))(?!\d|\.\d)",
    re.IGNORECASE,
)
_LOCAL_DATE = re.compile(r"(?<![\d$€£¥￥+−-])(\d{4})年(?:(\d{1,2})月(?:(\d{1,2})[日号])?)?")
_DATE_CONTEXT = re.compile(r"(?:\b(?:in|during|since|until|from|through|as of|year|date)|\ufffc)[^\S\n]+$", re.I)
_YEAR = re.compile(r"(?:19|20)\d{2}(?:\d{4})?")
_FILING_FORM = re.compile(r"(?<![A-Za-z0-9])Form[ -]+\d{1,3}(?:-[A-Z]{1,3})?(?![A-Za-z0-9]|\.\d)", re.I)
_MATURITY = re.compile(r"(?<![A-Za-z0-9.])\d+(?:[Yy](?![A-Za-z0-9])|年期)")
_ORDINAL = re.compile(r"(?m)^[^\S\n]*(?:#{1,6}[^\S\n]*)?\d{1,3}[.)、][^\S\n]+")
_HEADING_OUTLINE = re.compile(r"(?m)^ {0,3}#{1,6}[ \t]+\d+(?:\.\d+)+[.)]?[ \t]+")
_OBSERVATION_DATES = ("trade_date", "date", "timestamp", "observed_at", "as_of", "period_end")
_SYMBOL = re.compile(r"\^?[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*")
_ISO_DATE = re.compile(r"(?<![0-9])\d{4}-\d{2}-\d{2}(?![0-9])")
_DATED_FIELD_AFTER = re.compile(
    r"[, \t]*(?:(?:which is|actually is|is) (?:in fact )?)?(?:the )?(\d{4}-\d{2}-\d{2})"
    r" (?:open|close|high|low|volume)\b", re.I,
)
_ARITHMETIC_AFTER = re.compile(r"[ \t*]*[+−×÷*/-][ \t*]+[+−-]?(?:\d|\.)")
_EXCLUDED_METADATA = frozenset({
    "row_count", "rows", "total_rows", "returned", "returned_rows", "source_rows", "page", "pages",
    "limit", "offset", "sample_size", "requested_rows", "rank", "revision",
    "year", "fiscal_year", "calendaryear", "calendar_year", "fiscalyear", "fiscalquarter",
    "fiscal_quarter", "month", "quarter",
})
_COUNT_FIELDS = frozenset({
    "volume", "volume_sum", "open_interest", "openinterest", "trade_count", "shares", "shares_outstanding",
    "weightedaveragenumberofdilutedsharesoutstanding", "weightedaveragenumberofsharesoutstandingbasic",
})
_FIELD_REF = re.compile(r"(?m)^ref:[ \t]+([^\s]+?)::([^\r\n]+)\r?$")
_PATH_KEY = r"[^.\[\]\s]+"
_PATH_INDEX = r'\[(?:\d+|"(?:[^"\\\]]|\\.)*")\]'
_FIELD_PATH = re.compile(rf"(?:{_PATH_KEY}|{_PATH_INDEX})(?:{_PATH_INDEX})*(?:\.{_PATH_KEY}(?:{_PATH_INDEX})*)*")
_PATH_TOKEN = re.compile(rf"({_PATH_INDEX})|({_PATH_KEY})")
_MISSING = object()


@dataclass(frozen=True, slots=True)
class _Figure:
    number: Decimal
    tolerance: Decimal
    unit: str | None
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _EvidenceFigure:
    number: Decimal
    unit: str | None
    subject: str | None
    observed_on: date | None


def _valid_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def _mask(match: re.Match[str]) -> str:
    return "\ufffc" * len(match[0])


def _shape_text(text: str) -> str:
    text = _CANONICAL_SYMBOL_RE.sub(_mask, text)
    text = _ORDINAL.sub(_mask, text)
    text = _HEADING_OUTLINE.sub(_mask, text)
    text = _MATURITY.sub(_mask, text)
    text = _FILING_FORM.sub(_mask, text)
    text = _CALENDAR.sub(
        lambda m: _mask(m) if _valid_date(
            int(m["year"] or 2000), int(m["month"] or m["short_month"]), int(m["day"] or m["short_day"]),
        ) else m[0], text,
    )
    return _LOCAL_DATE.sub(
        lambda m: _mask(m) if _valid_date(int(m[1]), int(m[2] or 1), int(m[3] or 1)) else m[0], text,
    )


def _figure(match: re.Match[str]) -> _Figure:
    sign = match["leading"] or match["trailing"] or ""
    if match["opening"] and match["closing"] and not sign:
        sign = "-"
    number = Decimal(sign.replace("−", "-") + match["number"].replace(",", ""))
    scale = _MAGNITUDES.get((match["scale"] or "").casefold(), 0)
    tolerance = Decimal(5).scaleb(number.as_tuple().exponent - 1 + scale)
    return _Figure(
        number.scaleb(scale), tolerance, _unit(match["unit"] or match["currency"]), match.start(), match.end(),
    )


def _displayed_figures(text: str) -> Iterator[_Figure]:
    shaped = _shape_text(text)
    for match in _REPORT_NUMBER.finditer(shaped):
        raw = match["number"]
        if _YEAR.fullmatch(raw) and match[0] == raw and _DATE_CONTEXT.search(shaped[:match.start()]):
            if len(raw) == 4 or _valid_date(int(raw[:4]), int(raw[4:6]), int(raw[6:])):
                continue
        try:
            figure = _figure(match)
            if figure.unit is None and _RATIO_SUFFIX.match(shaped, figure.end):
                figure = replace(figure, unit="ratio")
            yield figure
        except DecimalException:
            continue


def _field_refs(text: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    return _FIELD_REF.sub("", text).rstrip(), tuple((m[1], m[2].strip()) for m in _FIELD_REF.finditer(text))


def _exact_path(path: str) -> tuple[str | int, ...]:
    if not _FIELD_PATH.fullmatch(path):
        return ()
    try:
        return tuple(json.loads(index[1:-1]) if index else key for index, key in _PATH_TOKEN.findall(path))
    except ValueError:
        return ()


def _visible_field(key: str, *, root: bool = False) -> bool:
    # Desk projects this one tool-authored metadata object as evidence only
    # for eligible market observations.
    return (root and key == "_summary") or not key.startswith("_")


def _path_candidates(value: object, parts: tuple, *, root: bool = True) -> Iterator[tuple]:
    if not parts:
        yield ()
        return
    first = parts[0]
    if isinstance(value, (list, tuple)) and isinstance(first, int) and 0 <= first < len(value):
        for tail in _path_candidates(value[first], parts[1:], root=False):
            yield first, *tail
    if not isinstance(value, Mapping):
        return
    keys = []
    for index, part in enumerate(parts, 1):
        if not isinstance(part, str) or not _visible_field(part, root=root and index == 1):
            break
        keys.append(part)
        key = ".".join(keys)
        if key in value:
            for tail in _path_candidates(value[key], parts[index:], root=False):
                yield key, *tail


def _record_path(value: object, text: str) -> tuple:
    """Resolve a field path, accepting dotted keys only when unambiguous."""
    path = _exact_path(text)
    if not path or _value_at(value, path, missing=_MISSING) is not _MISSING:
        return path
    alternatives = _path_candidates(value, path)
    first = next(alternatives, None)
    return first if first is not None and next(alternatives, None) is None else path


def _unit(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if per_share := re.fullmatch(rf"({_ISO})(?:\s*/\s*|\s+per\s+)shares?", value, re.I):
        value = per_share[1]
    return _CURRENCIES.get(value.upper(), value.casefold())


def _matches_display(displayed: _Figure, observed: Decimal, unit: str | None) -> bool:
    shown = displayed.unit
    unit = _unit(unit)
    try:
        number, tolerance = displayed.number, displayed.tolerance
        if shown in _RATE_SCALES:
            if unit is not None and unit not in _RATE_SCALES:
                return False
            number, tolerance = (term.scaleb(_RATE_SCALES[shown]) for term in (number, tolerance))
            observed = observed.scaleb(_RATE_SCALES.get(unit, 0))
        elif shown is not None and unit is not None:
            if unit != shown and not (
                shown == "dollar" and unit in {"usd", "hkd", "cad", "aud", "sgd", "nzd", "twd"}
                or shown == "yen_yuan" and unit in {"jpy", "cny", "cnh"}
            ):
                return False
        return number.is_signed() == observed.is_signed() and abs(observed - number) <= tolerance
    except DecimalException:
        return False


def _observed_figure(value: object, unit: str | None) -> tuple[Decimal, str | None] | None:
    if type(value) in (int, float):
        return Decimal(str(value)), unit
    if isinstance(value, str) and (match := _REPORT_NUMBER.fullmatch(value.strip())):
        try:
            figure = _figure(match)
            return figure.number, figure.unit or unit
        except DecimalException:
            pass
    return None


def _count_scope(text: str, value: object, path: tuple[str, ...] | None) -> tuple[int, bool] | None:
    if path is None or not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", text.strip()):
        return None
    pages = []
    for key in (*path, None):
        if isinstance(value, Mapping):
            pages.extend(value[name] for name in ("paging", "_paging", "pagination") if name in value)
        if key is not None:
            if not key or key.startswith("_") or not isinstance(value, Mapping):
                return None
            value = value.get(key)
    if not isinstance(value, (list, tuple)) or Decimal(text.strip().replace(",", "")) != len(value):
        return None
    # A paginated result is a total only when it certifies the first and last
    # record are on this page. Unknown or malformed paging stays page-local.
    complete = bool(pages) and all(
        isinstance(page, Mapping) and page.get("complete") is True
        and type(page.get("offset")) is int and page["offset"] == 0
        and type(page.get("returned")) is int and type(page.get("total")) is int
        and page["returned"] == page["total"] >= len(value)
        and page.get("next_offset") is None
        for page in pages
    )
    return len(value), complete


def _observed_date(value: object) -> date | None:
    if isinstance(value, date):
        return date(value.year, value.month, value.day)
    if isinstance(value, str) and _ISO_DATE.match(value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    return None


def _subject_name(value: object) -> str | None:
    if isinstance(value, str) and (_SYMBOL.fullmatch(value) or _CANONICAL_SYMBOL_RE.fullmatch(value)):
        return value.upper()
    return None


@lru_cache(maxsize=1)
def _market_price_units() -> Mapping[str, str]:
    return yaml.safe_load(Path(__file__).with_name("desk.yaml").read_text(encoding="utf-8"))["market_price_units"]


def _evidence_figure(
    value: object, unit: str | None, path: tuple[str | int, ...], *,
    subject: str | None = None, observed_on: date | None = None,
    price_units: Mapping[str, str] | None = None, field_units: Mapping[str, str] | None = None,
) -> _EvidenceFigure | None:
    provenance = None
    for index, key in enumerate(path):
        if isinstance(value, Mapping) and isinstance(key, str) and key in value and _visible_field(key, root=index == 0):
            unit = next((
                item for name in ("quote_currency", "currency", "unit")
                if isinstance((item := value.get(name)), str) and item.strip()
            ), unit)
            subject = next((
                named for name in ("symbol", "ticker", "code") if (named := _subject_name(value.get(name)))
            ), subject)
            observed_on = next((
                day for name in _OBSERVATION_DATES if (day := _observed_date(value.get(name)))
            ), observed_on)
            provenance = value.get("_provenance", provenance)
            item = value[key]
            if isinstance(item, (Mapping, list, tuple)):
                subject = _subject_name(key) or subject
            elif key.casefold() in _EXCLUDED_METADATA:
                return None
            elif key.casefold() in _COUNT_FIELDS:
                unit = "count"
            if path[0] == "_summary":
                if key in {"first_close", "last_close"}:
                    observed_on = _observed_date(value.get(key.replace("close", "time")))
                    if isinstance(details := value.get("provenance"), Mapping):
                        unit = details.get("quote_currency") or unit
                elif key == "first_to_last_close_change_pct":
                    unit = "percent"
            units = value.get("_units")
            if isinstance(units, Mapping) and isinstance(field_unit := units.get(key), str):
                unit = field_unit
            entry = provenance.get(key) if isinstance(provenance, Mapping) else None
            if isinstance(entry, Mapping):
                unit = entry.get("quote_currency") or unit
            value = item
        elif isinstance(value, (tuple, list)) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            return None
    field = path[-1]
    if price_units and field in _PRICE_FIELDS:
        unit = price_units.get(subject, unit)
    if field_units and isinstance(field, str):
        unit = field_units.get(field, unit)
    if (observed := _observed_figure(value, unit)) is not None:
        return _EvidenceFigure(*observed, subject, observed_on)
    return None


def _window(text: str, figure: _Figure) -> tuple[str, str]:
    # A clause is local enough for a field, symbol or date to qualify a figure.
    boundary = r"[;；,，、。\n]|\.(?=\s)"
    return re.split(boundary, text[:figure.start])[-1], re.split(boundary, text[figure.end:], maxsplit=1)[0]


def _matching_evidence(text: str, figure: _Figure, evidence: _EvidenceFigure) -> bool:
    preceding, following = _window(text, figure)
    symbols = list(_CANONICAL_SYMBOL_RE.finditer(preceding))
    before = list(_ISO_DATE.finditer(preceding))
    after = _ISO_DATE.search(following) if re.match(r"\s+(?:on|at|as of)\b", following, re.I) else None
    dated_field = _DATED_FIELD_AFTER.match(text, figure.end)
    opens_formula = text[figure.start] in "(（" and _ARITHMETIC_AFTER.match(text, figure.end)
    # A price described as the starting point of a move can precede the
    # date attached to the destination price earlier in the clause.
    prior_date = before[-1][0] if before and not (
        opens_formula or re.search(r"\bfrom\s+$", preceding, re.I)
    ) else None
    observed_on = _observed_date(after[0] if after else dated_field[1] if dated_field else prior_date)
    return (
        (not symbols or evidence.subject == symbols[-1][0].upper())
        and (observed_on is None or evidence.observed_on == observed_on)
        and (figure.unit not in _RATE_SCALES or _unit(evidence.unit) in _RATE_SCALES)
        and _matches_display(figure, evidence.number, evidence.unit)
    )


def _value_at(value: object, path: tuple[str | int, ...], *, missing: object = None) -> object:
    for index, key in enumerate(path):
        if isinstance(value, Mapping) and isinstance(key, str) and _visible_field(key, root=index == 0):
            value = value.get(key, missing)
        elif isinstance(value, (tuple, list)) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            return missing
    return value


def _paragraph_figure_matches(
    text: str, figure: _Figure, record: EvidenceRecord, value: object,
    path: tuple[str | int, ...], *, count: bool, claims_total: bool,
    field_units: Mapping[str, str] | None,
) -> bool:
    if count:
        items = _value_at(value, path)
        if not isinstance(items, (list, tuple)) or figure.unit is not None or figure.number != len(items):
            return False
        if claims_total:
            scope = value
            for key in (*path, None):
                if isinstance(scope, Mapping) and any(
                    not isinstance(page, Mapping) or page.get("complete") is not True
                    or type(page.get("offset")) is not int or page["offset"] != 0
                    or type(page.get("returned")) is not int or type(page.get("total")) is not int
                    or page["returned"] != page["total"] or page["returned"] < len(items)
                    or page.get("next_offset") is not None
                    for name in ("paging", "_paging", "pagination") if (page := scope.get(name)) is not None
                ):
                    return False
                if key is not None:
                    scope = _value_at(scope, (key,))
        return True
    if not path:
        return False
    observed = _evidence_figure(
        value, record.unit or record.currency, path,
        subject=_subject_name(record.subject), observed_on=_observed_date(record.observed_at),
        price_units=_market_price_units() if record.source == "get_market_data" else None,
        field_units=field_units,
    )
    return observed is not None and _matching_evidence(text, figure, observed)
