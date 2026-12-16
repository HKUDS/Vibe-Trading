"""Exchange sessions, commitment cutoffs, and completed probe evidence."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars
from pandas.tseries.holiday import Holiday, USColumbusDay, sunday_to_monday
import yaml

_CONFIG = yaml.safe_load(Path(__file__).with_name("calendars_extra.yaml").read_text(encoding="utf-8"))
MARKETS = tuple(_CONFIG["markets"])
PROBES = {market: config["probe"] for market, config in _CONFIG["markets"].items()}
READY_DELAY = timedelta(minutes=_CONFIG["ready_delay_minutes"])
MANUAL_WAIT_SESSIONS = _CONFIG["manual_wait_sessions"]
SETTLE_SESSION_LIMIT = _CONFIG["settle_session_limit"]
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Session:
    """Trading session with market-local date and UTC execution times."""

    day: date
    opens: datetime
    closes: datetime
    commitment: datetime
    close_cutoff: datetime
    scheduled: bool


@dataclass(frozen=True)
class FillTime:
    """Logical execution time and the last instant at which it can be withdrawn."""

    session: Session
    phase: str
    commitment: datetime

    @property
    def instant(self) -> datetime:
        """Return the UTC execution instant for this phase."""
        return self.session.opens if self.phase == "open" else self.session.closes


def utc(instant: datetime) -> datetime:
    """Normalize an aware instant, rejecting naive clock values.

    Args:
        instant: Timezone-aware instant.

    Returns:
        The same instant in UTC.

    Raises:
        ValueError: The instant has no UTC offset.
    """
    if instant.utcoffset() is None:
        raise ValueError("Paper times require a timezone")
    return instant.astimezone(UTC)


@cache
def _exchange(market):
    name = _CONFIG["markets"][market]["exchange"]
    cls = exchange_calendars.get_calendar
    if market == "cn_a":
        return cls(name, start="1991-01-01")
    if market == "hk":
        return cls(name, start="1980-01-01")
    return cls(name, start="1980-01-01")


def local_day(market: str, instant: datetime) -> date:
    """Return the exchange-local calendar date for an aware instant."""
    return utc(instant).astimezone(ZoneInfo(_CONFIG["markets"][market]["timezone"])).date()


def close_date_bound(market: str, cursor: datetime) -> date:
    """Bound dated ledger closes by the settlement clock, including early closes.

    Args:
        market: Strategy exchange.
        cursor: Aware ledger settlement instant.

    Returns:
        Inclusive upper date bound. The bound itself may be a non-trading day.
    """
    day = local_day(market, cursor)
    current = session(market, day)
    return day - _DAY if current and cursor < current.closes else day


@cache
def session(market: str, day: date) -> Session | None:
    """Return a known or tentative session on the exchange date.

    Args:
        market: Paper market key.
        day: Exchange-local date.

    Returns:
        A session, marked tentative outside published coverage, or None for a closure.
    """
    config = _CONFIG["markets"][market]
    zone = ZoneInfo(config["timezone"])
    exchange = _exchange(market)
    label = day.isoformat()

    def stamp(hhmm):
        return datetime.combine(day, time.fromisoformat(hhmm), zone).astimezone(UTC)

    covered = exchange.first_session.date() <= day <= exchange.last_session.date()
    extra = "coverage_start" in config and config["coverage_start"] <= day <= config["coverage_end"]
    if covered:
        if not exchange.is_session(label):
            return None
        opens = exchange.session_open(label).to_pydatetime()
        closes = exchange.session_close(label).to_pydatetime()
    else:
        if day.weekday() >= 5 or any(begin <= day <= end for begin, end in config.get("holidays", ())):
            return None
        opens, closes = stamp(config["template"][0]), stamp(config["template"][-1])
    return Session(day, opens, closes, stamp(_CONFIG["commitment"]),
                   closes - timedelta(minutes=config["close_cutoff_minutes"]), covered or extra)


def warn_coverage(as_of: datetime) -> None:
    """Log a warning when a market's verified coverage is about to expire.

    Args:
        as_of: Injected current time.
    """
    for market, config in _CONFIG["markets"].items():
        last = _exchange(market).last_session.date()
        last = max(last, config.get("coverage_end", last))
        if (last - local_day(market, as_of)).days < _CONFIG["coverage_warning_days"]:
            logging.getLogger(__name__).warning("Paper calendar %s expires on %s", market, last)


def next_session(market: str, day: date) -> Session:
    """Return the first scheduled or tentative session on or after the date."""
    while (candidate := session(market, day)) is None:
        day += _DAY
    return candidate


# These are trading days but not regular USD settlement days. A Saturday
# Veterans Day does not close the Federal Reserve on the preceding Friday.
_US_BANK_ONLY = (USColumbusDay, Holiday("Veterans Day", month=11, day=11, observance=sunday_to_monday))
US_SETTLEMENT_VERSION = "us-bank-days-v1"
_HK_HALF_DAY_FROM = _CONFIG["markets"]["hk"]["half_day_settlement_from"]
HK_SETTLEMENT_VERSION = f"hk-half-day-settlement-from-{_HK_HALF_DAY_FROM}"


@cache
def _bank_closures(year):
    return frozenset(
        stamp.date()
        for rule in _US_BANK_ONLY
        for stamp in rule.dates(date(year, 1, 1), date(year, 12, 31))
    )


def sale_release(market: str, trade: Session, lag: int) -> Session:
    """Find the local opening at which reserved sale proceeds become available.

    Args:
        market: Market of the sold instrument.
        trade: Execution session.
        lag: Number of eligible sessions after the sale.

    Returns:
        The release session, or the trade session for immediate reuse.

    Raises:
        ValueError: A required settlement session is outside known coverage.
    """
    current = trade
    while lag > 0:
        current = next_session(market, current.day + _DAY)
        if not current.scheduled:
            raise ValueError("Unconfirmed sale settlement session")
        if market == "us" and current.day in _bank_closures(current.day.year):
            continue
        # Test the settlement candidate, not the date the security was sold.
        if (market == "hk" and current.day < _HK_HALF_DAY_FROM
                and current.day.isoformat() in _exchange(market).early_closes):
            continue
        lag -= 1
    return current


def execution_time(market: str, submitted_at: datetime, *, strategy: bool = False) -> FillTime:
    """Pick one daily execution opportunity based on local submission time.

    Args:
        market: Paper market key.
        submitted_at: Aware submission instant.
        strategy: Use the session's morning commitment for closing execution.

    Returns:
        The open or close opportunity and its withdrawal cutoff.
    """
    submitted_at = utc(submitted_at)
    day = local_day(market, submitted_at)
    current = session(market, day)
    if current is None or submitted_at >= current.close_cutoff:
        following = next_session(market, day + _DAY)
        return FillTime(following, "open", following.commitment)
    if submitted_at < current.commitment:
        return FillTime(current, "open", current.commitment)
    return FillTime(current, "close", current.commitment if strategy else submitted_at)


def probe_status(market: str, current: Session, probe_days: set[date], as_of: datetime) -> str:
    """Resolve a scheduled date using only completed daily probe bars.

    Args:
        market: Paper market key.
        current: Candidate session.
        probe_days: Dates for which a raw probe bar was obtained.
        as_of: Knowledge cutoff.

    Returns:
        open, closed, or not_ready.
    """
    as_of = utc(as_of)
    if as_of < current.closes + READY_DELAY:
        return "not_ready"
    if current.day in probe_days:
        return "open"
    for following in sorted(probe_days):
        if following > current.day:
            candidate = session(market, following)
            if candidate is not None and candidate.closes + READY_DELAY <= as_of:
                return "closed"
    return "not_ready"


def elapsed_sessions(market: str, day: date, as_of: datetime, limit: int) -> int:
    """Count completed later sessions, stopping once the requested count is reached."""
    end = local_day(market, as_of)
    count = 0
    while day < end and count < limit:
        day += _DAY
        current = session(market, day)
        if current is not None and current.closes + READY_DELAY <= as_of:
            count += 1
    return count


def require_sessions(market, start, end, observed):
    """Check a native daily window against published exchange sessions.

    Args:
        market: Paper market identifier.
        start: First requested date, including warmup.
        end: Last completed date to require.
        observed: Session dates actually supplied by the data source.

    Raises:
        ValueError: A confirmed session has no prices in the entire universe.
    """
    day = start
    while day <= end:
        current = session(market, day)
        if current is not None and current.scheduled and day not in observed:
            raise ValueError(f"Missing market session for {market} on {day}. Reload complete daily histories.")
        day += _DAY
