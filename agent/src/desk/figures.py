"""Parse displayed measurements and compare them with structured evidence."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException
from functools import lru_cache
from pathlib import Path

import yaml

from src.product.identity.normalize import _CANONICAL_SYMBOL_RE

_CURRENCIES = {
    "$": "dollar", "US$": "usd", "HK$": "hkd", "C$": "cad", "A$": "aud", "S$": "sgd",
    "€": "eur", "£": "gbp", "¥": "yen_yuan", "￥": "yen_yuan", "₩": "krw", "₹": "inr",
    "元": "cny", "円": "jpy", "원": "krw", "美元": "usd", "港元": "hkd", "人民币": "cny",
}
_ISO = "USD|HKD|CAD|AUD|SGD|NZD|EUR|GBP|CNY|JPY|KRW|INR|CHF|BRL|TWD|CNH|MXN|ZAR|SEK|NOK|DKK|IDR|TRY"
_MARK = "|".join(
    re.escape(mark) for mark in sorted(_CURRENCIES, key=len, reverse=True) if not mark.endswith(("元", "円", "원", "币"))
)
_MONEY = rf"(?:{_MARK}|(?:{_ISO})(?![A-Za-z]))"
_MAGNITUDES = {
    "k": 3, "m": 6, "b": 9, "t": 12, "千": 3, "万": 4, "亿": 8,
    "thousand": 3, "million": 6, "billion": 9, "trillion": 12,
}
_RATE_SCALES = {
    "%": -2, "％": -2, "percent": -2, "percentage": -2, "pct": -2,
    "bp": -4, "bps": -4, "basis point": -4, "basis points": -4, "基点": -4,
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
_CALENDAR = re.compile(
    r"(?<![A-Za-z0-9_.$€£¥￥+−-])(?:"
    r"(?P<year>\d{4})(?P<sep>[-/.])(?P<month>\d{1,2})(?P=sep)(?P<day>\d{1,2})"
    r"(?:(?:T|[^\S\n])(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?(?!:|[+-]\d))?"
    r"|(?P<short_month>0[1-9]|1[0-2])-(?P<short_day>0[1-9]|[12]\d|3[01])"
    rf")(?!\d|\.\d|{_SPACE}*(?:{_DISPLAY_UNIT}|(?:{_SCALE})(?![A-Za-z])))",
    re.IGNORECASE,
)
_LOCAL_DATE = re.compile(r"(?<![\d$€£¥￥+−-])(\d{4})年(?:(\d{1,2})月(?:(\d{1,2})[日号])?)?")
_DATE_CONTEXT = re.compile(r"(?:\b(?:in|during|since|until|from|through|as of|year|date)|\ufffc)[^\S\n]+$", re.I)
_YEAR = re.compile(r"(?:19|20)\d{2}(?:\d{4})?")
_FILING_FORM = re.compile(r"(?<![A-Za-z0-9])Form[ -]+\d{1,3}(?:-[A-Z]{1,3})?(?![A-Za-z0-9]|\.\d)", re.I)
_MATURITY = re.compile(r"(?<![A-Za-z0-9.])\d+(?:[Yy](?![A-Za-z0-9])|年期)")
_ORDINAL = re.compile(r"(?m)^[^\S\n]*(?:#{1,6}[^\S\n]*)?\d{1,3}[.)、][^\S\n]+")
_OBSERVATION_DATES = ("trade_date", "date", "timestamp", "observed_at", "as_of", "period_end")
_SYMBOL = re.compile(r"\^?[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*")
_ISO_DATE = re.compile(r"(?<![0-9])\d{4}-\d{2}-\d{2}(?![0-9])")
_EXCLUDED_METADATA = frozenset({
    "row_count", "rows", "total_rows", "returned", "returned_rows", "page", "pages",
    "limit", "offset", "sample_size", "requested_rows", "rank", "revision",
})


@dataclass(frozen=True, slots=True)
class _Figure:
    number: Decimal
    tolerance: Decimal
    unit: str | None
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _EvidenceFigure:
    path: tuple[str, ...]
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
            yield _figure(match)
        except DecimalException:
            continue


def _unit(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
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
        return number.is_signed() == observed.is_signed() and abs(observed - number) < tolerance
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


@lru_cache(maxsize=512)
def _field_label(field: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9])" + r"[ _-]+".join(map(re.escape, re.split(r"[ _-]+", field))) + r"(?![A-Za-z0-9])", re.I)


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


def _evidence_figures(
    value: object, unit: str | None, path: tuple[str, ...] = (),
    *, subject: str | None = None, observed_on: date | None = None,
    provenance: Mapping | None = None, price_units: Mapping[str, str] | None = None,
    field_units: Mapping[str, str] | None = None,
) -> Iterator[_EvidenceFigure]:
    if isinstance(value, Mapping):
        unit = next((
            item for key in ("quote_currency", "currency", "unit")
            if isinstance((item := value.get(key)), str) and item.strip()
        ), unit)
        subject = next((
            named for key in ("symbol", "ticker", "code") if (named := _subject_name(value.get(key)))
        ), subject)
        observed_on = next((
            day for key in _OBSERVATION_DATES if (day := _observed_date(value.get(key)))
        ), observed_on)
        instruments = value.get("_provenance", provenance)
        for key, item in value.items():
            if key.startswith("_") or (key in _EXCLUDED_METADATA and not isinstance(item, (Mapping, tuple, list))):
                continue
            entry = instruments.get(key) if isinstance(instruments, Mapping) else None
            currency = entry.get("quote_currency") if isinstance(entry, Mapping) else None
            named = _subject_name(key) if isinstance(item, (Mapping, list, tuple)) else None
            yield from _evidence_figures(
                item, currency or unit, (*path, key), subject=named or subject, observed_on=observed_on,
                provenance=instruments, price_units=price_units, field_units=field_units,
            )
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _evidence_figures(
                item, unit, path, subject=subject, observed_on=observed_on,
                price_units=price_units, field_units=field_units,
            )
    else:
        if price_units and path and path[-1] in _PRICE_FIELDS:
            unit = price_units.get(subject, unit)
        if field_units and path:
            unit = field_units.get(path[-1], unit)
        if (observed := _observed_figure(value, unit)) is not None:
            yield _EvidenceFigure(path, *observed, subject, observed_on)


def _window(text: str, figure: _Figure) -> tuple[str, str]:
    # A clause is local enough for a field, symbol or date to qualify a figure.
    boundary = r"[;；,，、。\n]|\.(?=\s)"
    return re.split(boundary, text[:figure.start])[-1], re.split(boundary, text[figure.end:], maxsplit=1)[0]


def _matching_evidence(text: str, figure: _Figure, candidates: list[_EvidenceFigure]) -> bool:
    preceding, following = _window(text, figure)
    fields = {item.path[-1] for item in candidates if item.path}
    named = {
        field for field in fields
        if any(re.fullmatch(r"[\s:=：]*(?:(?:is|was|were)\s+)?", preceding[label.end():], re.I)
               for label in _field_label(field).finditer(preceding))
    }
    scoped_subjects = set()
    if symbols := list(_CANONICAL_SYMBOL_RE.finditer(preceding)):
        scoped_subjects.add(symbols[-1][0].upper())
    else:
        scopes = []
        for subject in {item.subject for item in candidates if item.subject}:
            alias = subject.removeprefix("^").partition(".")[0]
            scopes.extend((match.end(), subject) for match in re.finditer(
                rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", preceding,
            ))
        if scopes:
            nearest = max(position for position, _subject in scopes)
            scoped_subjects = {subject for position, subject in scopes if position == nearest}
    before = list(_ISO_DATE.finditer(preceding))
    after = _ISO_DATE.search(following) if re.match(r"\s+(?:on|at|as of)\b", following, re.I) else None
    observed_on = _observed_date(after[0] if after else before[-1][0] if before else None)
    return any(
        (not named or item.path and item.path[-1] in named)
        and (not scoped_subjects or item.subject in scoped_subjects)
        and (observed_on is None or item.observed_on == observed_on)
        and (figure.unit not in _RATE_SCALES or _unit(item.unit) in _RATE_SCALES)
        and _matches_display(figure, item.number, item.unit)
        for item in candidates
    )
