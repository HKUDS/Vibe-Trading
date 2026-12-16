"""Raw daily bars and instrument identity for paper execution."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from time import monotonic

from backtest.loaders.base import source_deadline
from backtest.loaders.registry import frame_caliber
from src.market_data import fetch_market_data, get_loader

from .calendar import READY_DELAY, local_day, session, utc
from .fees import decimal
from .ledger import Ledger, timestamp

_CURRENCIES = {"cn_a": "CNY", "hk": "HKD", "us": "USD"}
_MARKET_NAMES = {"cn_a": "a_share", "hk": "hk_equity", "us": "us_equity"}


class InstrumentError(ValueError):
    """Stable reason code for an unavailable or unsupported instrument."""


@dataclass(frozen=True)
class Instrument:
    """Tradeable security and its execution metadata."""

    symbol: str
    market: str
    currency: str
    listing_date: date | None
    is_etf: bool


@dataclass(frozen=True)
class Bar:
    """One unadjusted, market-local daily OHLCV bar."""

    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    source: str


def normalize(value: str) -> tuple[str, str]:
    """Normalize a supported stock/ETF code and return its market.

    Raises:
        InstrumentError: The spelling does not identify a supported market.
    """
    code = value.strip().upper()
    if match := re.fullmatch(r"(\d{6})\.(SH|SZ|SS)", code):
        digits, venue = match.groups()
        return f"{digits}.{venue.replace('SS', 'SH')}", "cn_a"
    if match := re.fullmatch(r"(\d{1,5})\.HK", code):
        return f"{match[1].zfill(5)}.HK", "hk"
    if re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?(?:\.US)?", code):
        return code.removesuffix(".US").replace(".", "-") + ".US", "us"
    raise InstrumentError("unsupported_market")


def instrument_from_row(row) -> Instrument:
    """Decode persisted symbol metadata."""
    listing = date.fromisoformat(row["listing_date"]) if row["listing_date"] else None
    return Instrument(row["symbol"], row["market"], row["currency"], listing, bool(row["is_etf"]))


def lookup(symbol: str, market: str, deadline: float | None = None) -> Instrument:
    """Resolve BaoStock or Yahoo spot instrument metadata.

    Args:
        symbol: Canonical instrument code.
        market: Paper market key.
        deadline: Optional absolute monotonic deadline for source operations.

    Returns:
        Security metadata. HK/US fall back to equity when type is unavailable.

    Raises:
        InstrumentError: The security is unsupported or BaoStock is unavailable.
    """
    if market == "cn_a":
        digits, venue = symbol.split(".")
        if (venue == "SH" and digits.startswith(("900", "508"))) or (
            venue == "SZ" and digits.startswith(("200", "16"))
        ):
            raise InstrumentError("unsupported_instrument")
        return _cn_metadata(symbol, deadline)

    from backtest.loaders import yahoo_client

    native = yahoo_client.map_symbol(symbol)
    kind = None
    if deadline is None or monotonic() < deadline:
        token = source_deadline.set(deadline)
        try:
            kind = next(
                (row.get("quoteType") for row in yahoo_client.search(native) if row.get("symbol") == native),
                None,
            )
        except (ValueError, OSError, RuntimeError):
            pass
        finally:
            source_deadline.reset(token)
    if kind and kind not in {"EQUITY", "ETF"}:
        raise InstrumentError("unsupported_instrument")
    return Instrument(symbol, market, _CURRENCIES[market], None, kind == "ETF")


def _cn_metadata(symbol, deadline):
    try:
        import baostock
        from backtest.loaders.baostock_loader import _baostock_socket_guard, _read_timeout

        remaining = _read_timeout() if deadline is None else min(_read_timeout(), deadline - monotonic())
        if remaining <= 0:
            raise TimeoutError
        token = source_deadline.set(deadline)
        code, venue = symbol.split(".")
        native = f"{venue.lower()}.{code}"
        try:
            with _baostock_socket_guard(remaining) as acquired:
                if not acquired or baostock.login().error_code != "0":
                    raise ConnectionError
                try:
                    result = baostock.query_stock_basic(code=native)
                    row = None
                    if result.error_code == "0" and result.next():
                        row = dict(zip(result.fields, result.get_row_data(), strict=True))
                    if result.error_code != "0":
                        raise ConnectionError
                finally:
                    baostock.logout()
        finally:
            source_deadline.reset(token)
    except (ImportError, OSError, ValueError) as exc:
        raise InstrumentError("data_unavailable") from exc
    if row is not None and "type" not in row:
        raise InstrumentError("data_unavailable")
    if not row or row["type"] not in {"1", "5"}:
        raise InstrumentError("unsupported_instrument")
    try:
        listing = date.fromisoformat(row["ipoDate"])
    except (KeyError, ValueError) as exc:
        raise InstrumentError("data_unavailable") from exc
    return Instrument(symbol, "cn_a", "CNY", listing, row["type"] == "5")


def last_completed_day(market: str, as_of: datetime) -> date:
    """Return the latest calendar date whose session can be read safely."""
    day = local_day(market, as_of)
    current = session(market, day)
    if current is not None and utc(as_of) < current.closes + READY_DELAY:
        day -= timedelta(days=1)
    return day


class Prices:
    """Injectable raw-price reader with a shared, append-only settled bar cache."""

    def __init__(self, ledger: Ledger, fetch=fetch_market_data):
        """Use the injected ledger and market-data-compatible fetch function."""
        self.ledger = ledger
        self.fetch = fetch
        self._retry_after = {}

    def refresh_fx(self, account, instant, deadline):
        """Refresh FX observations only for a market-connected reader.

        Args:
            account: Ledger account.
            instant: Server cutoff.
            deadline: Source budget.
        """
        from . import fx

        if self.fetch is fetch_market_data:
            fx.refresh(self.ledger, account, instant, deadline)

    def read(
        self,
        symbols: dict[str, str],
        start: date,
        end: date,
        as_of: datetime,
        *,
        deadline: float | None = None,
        required: dict[str, set[date]] | None = None,
    ) -> dict[str, dict[date, Bar]]:
        """Read cached and fresh raw prices bounded by publication time.

        Args:
            symbols: Canonical symbols mapped to paper markets.
            start: Inclusive lookback date.
            end: Inclusive last vendor date requested.
            as_of: Knowledge cutoff for completed bars.
            deadline: Optional absolute monotonic fetch deadline.
            required: Specific days the caller needs, when known.

        Returns:
            Valid raw bars indexed by instrument and market-local date.
        """
        output = {symbol: {} for symbol in symbols}
        for market in dict.fromkeys(symbols.values()):
            last = min(end, last_completed_day(market, as_of))
            group = [symbol for symbol in symbols if symbols[symbol] == market]
            for symbol in group:
                rows = self.ledger.connection.execute(
                    "SELECT * FROM bars WHERE symbol=? AND date BETWEEN ? AND ?",
                    (symbol, start.isoformat(), last.isoformat()),
                )
                output[symbol].update(
                    {
                        date.fromisoformat(row["date"]): Bar(
                            date.fromisoformat(row["date"]),
                            *(Decimal(row[key]) for key in ("open", "high", "low", "close", "volume")),
                            row["source"],
                        )
                        for row in rows
                    }
                )
            needed = []
            for symbol in group:
                dates = (required or {}).get(symbol, {last})
                if not dates or not dates <= output[symbol].keys():
                    needed.append(symbol)
            if start <= last and needed and (deadline is None or monotonic() < deadline):
                self._fetch(needed, market, start, last, as_of, deadline, output, required)
        return output

    def _fetch(self, symbols, market, start, last, as_of, deadline, output, required):
        def resolve(name):
            if self._retry_after.get(name, 0) > monotonic():
                raise LookupError(name)
            return get_loader(name)

        token = source_deadline.set(deadline)
        try:
            if market in ("us", "hk") and self.fetch is fetch_market_data:
                from .corporate import yahoo_history

                unresolved = []
                for symbol in symbols:
                    if deadline is not None and monotonic() >= deadline:
                        return
                    try:
                        pay_dates = {}
                        bars, events = yahoo_history(symbol, market, start, last, as_of, pay_dates)
                    except (OSError, ValueError, KeyError, TypeError, RuntimeError, InvalidOperation):
                        bars = {}
                    if not bars:
                        unresolved.append(symbol)
                        continue
                    with self.ledger.transaction() as db:
                        for day, (ratio, cash) in events.items():
                            if day in pay_dates:
                                db.execute("INSERT OR IGNORE INTO dividend_dates VALUES(?,?,?)",
                                           (symbol, day.isoformat(), pay_dates[day]))
                                if db.execute("SELECT pay_date FROM dividend_dates WHERE symbol=? AND ex_date=?",
                                              (symbol, day.isoformat())).fetchone()[0] != pay_dates[day]:
                                    raise ValueError("corporate_terms_changed_reconcile_required")
                            prior = db.execute(
                                "SELECT ratio,cash_per_share FROM corporate_events WHERE symbol=? AND ex_date=?",
                                (symbol, day.isoformat()),
                            ).fetchone()
                            if prior and (Decimal(prior[0]), Decimal(prior[1])) != (ratio, cash):
                                raise ValueError("corporate_terms_changed_reconcile_required")
                            db.execute(
                                "INSERT OR IGNORE INTO corporate_events VALUES(?,?,?,?,?,?)",
                                (symbol, day.isoformat(), str(ratio), str(cash), "yahoo", timestamp(as_of)),
                            )
                        for day, bar in bars.items():
                            if day in output[symbol] or not session(market, day):
                                continue
                            output[symbol][day] = bar
                            db.execute(
                                "INSERT OR IGNORE INTO bars VALUES(?,?,?,?,?,?,?,?,?)",
                                (
                                    symbol,
                                    day.isoformat(),
                                    *map(str, (bar.open, bar.high, bar.low, bar.close, bar.volume)),
                                    bar.source,
                                    timestamp(as_of),
                                ),
                            )
                    # A chart can omit individual sessions despite covering both endpoints.
                    # Preserve observed bars and source only missing raw HK quotes.
                    if market == "hk" and (required or {}).get(symbol, {last}) - output[symbol].keys():
                        unresolved.append(symbol)
                if not unresolved:
                    return
                symbols = unresolved
            if market == "cn_a" and self.fetch is fetch_market_data:
                from .corporate import china_events
                from .calendar import PROBES

                stocks = [s for s in symbols if s != PROBES[market]]
                if stocks:
                    try:
                        terms = china_events(stocks, start, last, deadline)
                    except (OSError, RuntimeError, ImportError):
                        terms = []
                    with self.ledger.transaction() as db:
                        for s, day, ratio, cash, release in terms:
                            db.execute(
                                "INSERT OR IGNORE INTO corporate_events VALUES(?,?,?,?,?,?)",
                                (s, day, ratio, cash, "baostock", timestamp(as_of)),
                            )
                            db.execute(
                                "INSERT OR IGNORE INTO stock_release VALUES(?,?,?)",
                                (s, day, release.isoformat()),
                            )
            arguments = dict(
                codes=symbols,
                start_date=start.isoformat(),
                end_date=last.isoformat(),
                adjustment="raw",
                as_frames=True,
                include_provenance=True,
            )
            if self.fetch is fetch_market_data:
                arguments["loader_resolver"] = resolve
                if market == "hk":
                    arguments["source"] = "tencent"
            result = self.fetch(**arguments)
        finally:
            source_deadline.reset(token)
        for diagnostic in result.get("_diagnostics", {}).values():
            for attempt in diagnostic.get("attempts", ()):
                if attempt.get("reason") == "fetch_failed":
                    self._retry_after[attempt["source"]] = monotonic() + 3600
        records = []
        for symbol in symbols:
            frame = result.get(symbol)
            stamp = result.get("_provenance", {}).get(symbol, {})
            source = stamp.get("source")
            if (
                frame is None
                or not source
                or frame_caliber(frame, source, _MARKET_NAMES[market], symbol) != "raw"
            ):
                continue
            if stamp.get("quote_currency", _CURRENCIES[market]) != _CURRENCIES[market]:
                continue
            for row in frame.reset_index().to_dict("records"):
                try:
                    label = row.get("trade_date", row.get("date", row.get("datetime", row.get("index"))))
                    day = date.fromisoformat(str(label)[:10])
                    parts = [decimal(row[key]) for key in ("open", "high", "low", "close", "volume")]
                    opened, high, low, close, volume = parts
                except (KeyError, ValueError, InvalidOperation):
                    continue
                if (
                    not start <= day <= last
                    or session(market, day) is None
                    or not 0 < low <= min(opened, close) <= max(opened, close) <= high
                    or volume < 0
                ):
                    continue
                if day not in output[symbol]:
                    output[symbol][day] = Bar(day, *parts, source)
                    records.append((symbol, day.isoformat(), *map(str, parts), source, timestamp(as_of)))
        if records:
            with self.ledger.transaction() as db:
                db.executemany("INSERT OR IGNORE INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", records)


def previous_close(bars: dict[date, Bar], day: date) -> Bar | None:
    """Return the latest raw bar strictly before the execution session."""
    prior = max((label for label in bars if label < day), default=None)
    return bars.get(prior)
